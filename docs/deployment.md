# Deployment: GitHub Actions → Cloud Run

```
data.yml (monthly)  fetch ─▶ key ─▶ [release exists? stop] ─▶ build ─▶ pytest -m full ─▶ release data-<key>
                                                                                      │
deploy.yml          data pull ─▶ docker build (DB baked in) ─▶ GHCR + Artifact Registry ─▶ Cloud Run ─▶ smoke test
                    (also on v* tags and manual dispatch)
ci.yml              lint ─▶ tests (fixture DB) ─▶ docker build + smoke test (every push and PR)
```

- **The image tag pins both code and data:** `<version>-<data sha12>`, e.g. `0.1.0-1a8de7320ad6`.
  The revision also carries the label `data-key`.
- **The database is inside the image** at `/data/addresses.sqlite`, opened read-only. No
  volume or bucket is needed, and every instance starts with the same file.
- **Image size:** about 480 MB, of which 244 MB is the database.
- **Cloud Run settings:** gen2, 2 GiB, 1 CPU with startup boost, 0–4 instances, concurrency
  40, unauthenticated, port 8080.

## One-time Google Cloud setup

```bash
PROJECT=my-project
REGION=europe-west3
REPO=mcp
SA=gh-deployer
GH_REPO=Sobot/serbia-mcp-address
PROJECT_NUMBER=$(gcloud projects describe $PROJECT --format='value(projectNumber)')

gcloud services enable run.googleapis.com artifactregistry.googleapis.com \
  iamcredentials.googleapis.com --project $PROJECT

gcloud artifacts repositories create $REPO --repository-format=docker \
  --location=$REGION --project $PROJECT

gcloud iam service-accounts create $SA --project $PROJECT
for role in roles/run.admin roles/artifactregistry.writer roles/iam.serviceAccountUser; do
  gcloud projects add-iam-policy-binding $PROJECT \
    --member="serviceAccount:$SA@$PROJECT.iam.gserviceaccount.com" --role=$role
done

# Workload Identity Federation, with no JSON keys. Only jobs in this repo's `production`
# environment can get credentials, so pull request and CI jobs (including fork PRs) cannot.
# The condition uses numeric IDs, so a renamed or re-created repo of the same name can't use it.
OWNER_ID=$(gh api "repos/$GH_REPO" --jq .owner.id)
REPO_ID=$(gh api "repos/$GH_REPO" --jq .id)
# The OIDC `sub` claim. With GitHub's immutable subjects (`use_immutable_subject` in
# `gh api repos/$GH_REPO/actions/oidc/customization/sub`) it carries the IDs:
SUBJECT="repo:${GH_REPO%/*}@$OWNER_ID/${GH_REPO#*/}@$REPO_ID:environment:production"
# Without immutable subjects it is: SUBJECT="repo:$GH_REPO:environment:production"
gcloud iam workload-identity-pools create github --location=global --project $PROJECT
gcloud iam workload-identity-pools providers create-oidc github \
  --location=global --workload-identity-pool=github --project $PROJECT \
  --issuer-uri=https://token.actions.githubusercontent.com \
  --attribute-mapping=google.subject=assertion.sub,attribute.repository_id=assertion.repository_id,attribute.environment=assertion.environment \
  --attribute-condition="assertion.repository_id=='$REPO_ID' && assertion.repository_owner_id=='$OWNER_ID' && assertion.environment=='production'"
gcloud iam service-accounts add-iam-policy-binding $SA@$PROJECT.iam.gserviceaccount.com \
  --project $PROJECT --role=roles/iam.workloadIdentityUser \
  --member="principal://iam.googleapis.com/projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/github/subject/$SUBJECT"
```

## GitHub repository secrets and variables

```bash
gh secret set GCP_PROJECT --body "$PROJECT"
gh secret set GCP_REGION --body "$REGION"
gh secret set GCP_SA --body "$SA@$PROJECT.iam.gserviceaccount.com"
gh secret set GCP_WIF_PROVIDER \
  --body "projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/github/providers/github"
gh variable set AR_REPO --body "$REPO"
gh variable set CLOUD_RUN_SERVICE --body "serbia-address-mcp"   # optional
```

None of these is a credential: the setup uses no long-lived keys. The project ID, project number,
region and service account are stored as secrets only so that GitHub masks them in the logs,
which anyone can read on a public repo. `AR_REPO` stays a variable because masking a short value
like `mcp` would mask it everywhere in the logs. A side effect of masking the project ID is that
logs show this repo's name as `***-address`. The deploy job
runs in the `production` environment, which the credentials above are tied to. Limit that environment
to `main` and `v*` tags, and add required reviewers there if you want them:

```bash
gh api -X PUT repos/$GH_REPO/environments/production --input - <<'JSON'
{"deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
JSON
gh api -X POST repos/$GH_REPO/environments/production/deployment-branch-policies -f name=main -f type=branch
gh api -X POST repos/$GH_REPO/environments/production/deployment-branch-policies -f name='v*' -f type=tag
```

## First run

1. Push to `main`. `ci.yml` should pass.
2. Run **Data** manually (Actions → Data → Run workflow). The first run downloads about 200 MB,
   builds and tests the database, publishes `data-<key>` and calls **Deploy**.
3. Run **Data** again. It restores this month's cache, finds that `data-<key>` exists and stops
   within about a minute. This confirms the caching.
4. Code-only changes deploy with a `v*` tag or a manual **Deploy** run. They reuse the newest
   data release.

### When the runner can't download the data

`download.geosrbija.rs` (where the RGZ exports come from) refuses connections from GitHub's
runners. The **Fetch** step then fails with `ConnectTimeout`, though `data.gov.rs` itself answers.
Until that changes, build the database where the download works and publish it by hand, using the
same names **Data** uses:

```bash
uv run serbia-address-mcp data fetch && uv run serbia-address-mcp data build
KEY=$(uv run serbia-address-mcp data key)
uv run pytest -m full            # against the new database
# A database built from `data seed <dir>` records that local path in meta.origin and the
# manifest: set both to https://data.gov.rs/datasets/adresni-registar before publishing.
mkdir -p dist && cp -L ~/.local/share/serbia-address-mcp/current.sqlite "dist/$KEY.sqlite"
cp "$(ls -d ~/.cache/serbia-address-mcp/raw/*/ | sort | tail -1)manifest.json" "dist/$KEY.manifest.json"
zstd -19 -T0 --rm -q "dist/$KEY.sqlite"
(cd dist && sha256sum "$KEY.sqlite.zst" > "$KEY.sqlite.zst.sha256")
gh release create "data-$KEY" dist/* --title "Address data ($KEY)" --latest=false --notes "..."
gh workflow run deploy.yml
```

## Operations

- **Rollback:** `gcloud run services update-traffic serbia-address-mcp --to-revisions=<rev>=100`.
  Older images stay in Artifact Registry, and older `data-*` releases stay on GitHub.
- **Data health:** `GET /health` shows the import date (not `/healthz`: Cloud Run reserves paths ending in `z`). The `about` tool reports
  `stale: true` after 45 days.
- **Rebuild with new rules:** bump `NORMALIZER_VERSION` or `SCHEMA_VERSION`, merge, and run
  **Data**. The key changes, so a new release is built from the cached download.
- **Several instances with batch tasks:** set `FASTMCP_DOCKET_URL` to a Redis URL
  (Memorystore) with `--set-env-vars`.

## Cloudflare Containers (for na-snazi)

`cloudflare/` deploys the same image as a Cloudflare Container, `serbia-address-production`, on na-snazi's
account next to Konza. It has no public URL: `nasnazi-api-production` reaches it through its `ADDRESS` service
binding. It runs stateless with JSON responses (`FASTMCP_STATELESS_HTTP`, `FASTMCP_JSON_RESPONSE`, set in
`cloudflare/src/index.ts`), so each call is one POST with no MCP session. That also means `address_lookup_batch`
can't run as a background task there; na-snazi uses only `address_lookup` and `address_reverse`.

```bash
cd cloudflare
npm ci
npm run prepare-release   # newest data release -> ../build/addresses.sqlite (needs uv)
npx wrangler login        # na-snazi's Cloudflare account
npm run deploy:prod       # builds ../Dockerfile with Docker, pushes it, deploys the Worker
```

Deploy this before the na-snazi API: its deploy fails while the bound Worker doesn't exist. A new data release
reaches Cloudflare only on the next `prepare-release` + `deploy:prod` (the monthly Data workflow deploys Cloud
Run only).
