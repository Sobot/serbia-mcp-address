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

# Workload Identity Federation: GitHub Actions of this repo only, no JSON keys
gcloud iam workload-identity-pools create github --location=global --project $PROJECT
gcloud iam workload-identity-pools providers create-oidc github \
  --location=global --workload-identity-pool=github --project $PROJECT \
  --issuer-uri=https://token.actions.githubusercontent.com \
  --attribute-mapping=google.subject=assertion.sub,attribute.repository=assertion.repository \
  --attribute-condition="assertion.repository=='$GH_REPO'"
gcloud iam service-accounts add-iam-policy-binding $SA@$PROJECT.iam.gserviceaccount.com \
  --project $PROJECT --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/github/attribute.repository/$GH_REPO"
```

## GitHub repository variables

```bash
gh variable set GCP_PROJECT --body "$PROJECT"
gh variable set GCP_REGION --body "$REGION"
gh variable set AR_REPO --body "$REPO"
gh variable set GCP_SA --body "$SA@$PROJECT.iam.gserviceaccount.com"
gh variable set GCP_WIF_PROVIDER \
  --body "projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/github/providers/github"
gh variable set CLOUD_RUN_SERVICE --body "serbia-address-mcp"   # optional
```

These are variables, not secrets: the setup uses no long-lived credentials. The deploy job
runs in the `production` environment, where you can add required reviewers.

## First run

1. Push to `main`. `ci.yml` should pass.
2. Run **Data** manually (Actions → Data → Run workflow). The first run downloads about 200 MB,
   builds and tests the database, publishes `data-<key>` and calls **Deploy**.
3. Run **Data** again. It restores this month's cache, finds that `data-<key>` exists and stops
   within about a minute. This confirms the caching.
4. Code-only changes deploy with a `v*` tag or a manual **Deploy** run. They reuse the newest
   data release.

## Operations

- **Rollback:** `gcloud run services update-traffic serbia-address-mcp --to-revisions=<rev>=100`.
  Older images stay in Artifact Registry, and older `data-*` releases stay on GitHub.
- **Data health:** `GET /healthz` shows the import date. The `about` tool reports
  `stale: true` after 45 days.
- **Rebuild with new rules:** bump `NORMALIZER_VERSION` or `SCHEMA_VERSION`, merge, and run
  **Data**. The key changes, so a new release is built from the cached download.
- **Several instances with batch tasks:** set `FASTMCP_DOCKET_URL` to a Redis URL
  (Memorystore) with `--set-env-vars`.
