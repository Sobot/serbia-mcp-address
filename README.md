# serbia-address-mcp

An MCP server for Serbian addresses. Give it an address the way a person writes it, in
Cyrillic or Latin, with or without diacritics, and it returns the registered address. Each
result includes:

- WGS84 coordinates, with Google Maps and OpenStreetMap links;
- the settlement and municipality;
- the cadastral municipality (KO) and parcel.

It also includes a map view as an [MCP App](https://modelcontextprotocol.io).

```
$ serbia-address-mcp lookup "Кнез Михаилова 5, Београд"
2 matches: Kneza Mihaila 5, Beograd (Stari Grad) (Stari Grad), match normalised. Coordinates 44.81545, 20.45939.
1. Кнеза Михаила 5, Београд (Стари Град)  [Stari Grad]  match=normalised
   id 3211677  44.815452, 20.459390  KO Stari Grad (704059)  parcela 2208 (deo 1)
   https://www.openstreetmap.org/?mlat=44.815452&mlon=20.45939#map=18/44.815452/20.45939
```

The data is the RGZ address register (Адресни регистар) from
[data.gov.rs](https://data.gov.rs/datasets/adresni-registar): 2.49 million house numbers on
96,000 streets. It is loaded into a read-only SQLite file, about 240 MB, with FTS5 full-text
search over normalised Serbian names. A lookup takes a few milliseconds.

The project is part of the [Serbia MCP](https://claude.ai/artifact/P3x7TL5ccoDRCrY8UsEzWt)
plan. mcp-srbija mounts this server for its `address_*` tools. The design is in
[Serbia MCP — Address Server](https://claude.ai/artifact/UTDb6C994esEsahcBTtgnt).

## Try the demo

A public demo runs on Cloud Run at **https://serbia-address-mcp-rwjgwrev6q-ey.a.run.app/mcp**
(streamable HTTP, no auth). It scales to zero, so the first request can take a few seconds.

```bash
claude mcp add --transport http serbia-address https://serbia-address-mcp-rwjgwrev6q-ey.a.run.app/mcp
```

## Quick start

The package is not on PyPI. Install it from this repository with
[uv](https://docs.astral.sh/uv/):

```bash
uv tool install git+https://github.com/Sobot/serbia-mcp-address
serbia-address-mcp data pull        # prebuilt database from GitHub Releases (75 MB download)
serbia-address-mcp lookup "knez mihailova 5 bg"
serbia-address-mcp serve            # MCP over stdio
```

Add it to an MCP client.

**Claude Code:**

```bash
claude mcp add serbia-address -- serbia-address-mcp serve
```

**Claude Desktop** (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "serbia-address": { "command": "serbia-address-mcp", "args": ["serve"] }
  }
}
```

**Over HTTP:** run `serbia-address-mcp serve --transport http --port 8000`. The MCP endpoint
is `http://localhost:8000/mcp` and the health check is `/health` (also `/healthz`, except on Cloud Run, which reserves paths ending in `z`).

If no database is present, `serve` and `lookup` pull the newest one from this repository's
releases. To build from the source data yourself instead, see [Data](#data).

## Tools and other MCP features

| Feature | What it does |
| --- | --- |
| `address_lookup` | Takes free text (or an `address_id`) and returns up to 10 candidates. Each has its RGZ id, coordinates, map links, settlement, municipality, KO and parcel, a match level, and a citation. Optional `municipality` filter. |
| `address_lookup_batch` | Up to 1,000 addresses, best match each. Runs as an MCP background task with progress notifications. |
| `address_reverse` | lat/lon → nearest addresses, with distance in metres |
| `about` | Data freshness, row counts and known gaps |
| Map view (MCP App) | `ui://srbija/map.html`: a Leaflet map of the results. Each result has map links, and "Use this address" sends the chosen record back to the model. |
| Resources | `address://{address_id}`, `street://{street_id}`, `about://address` |
| Prompt | `address_to_parcel`: address → KO + parcel, with municipality completion |

Results follow the `address_lookup` schema in the Serbia MCP Contract, plus `google_maps_url`,
`osm_url`, `street_id`, `parcel` and (reverse only) `distance_m`. The `match` field says how
the street was found:

| `match` | Meaning |
| --- | --- |
| `exact` | Street name as registered, house number found |
| `normalised` | Same street after script, diacritics or alias folding (`knez mihailova` → `KNEZA MIHAILA`) |
| `fuzzy` | Prefix, stem or one-word-missing match (`kralja petra prvog` → `KRALjA PETRA`) |
| `street_only` | Street found, house number not. The point is the street's centre and `address_id` is `street:<id>`. |

Coordinates are WGS84 (EPSG:4326). They are converted at build time from the register's UTM
34N metres, and work directly in Google Maps, OpenStreetMap and Leaflet. Postal codes are not
in the register.

More detail: [docs/mcp.md](docs/mcp.md) and [docs/search.md](docs/search.md).

## Data

```bash
serbia-address-mcp data fetch     # download the CSVs, or reuse a download younger than 30 days
serbia-address-mcp data build     # build the SQLite DB, or skip it if this data+version is built
serbia-address-mcp data status    # snapshots, ages, the database in use
serbia-address-mcp data seed DIR  # make a snapshot from kucni_br_csv.zip + ulica_csv.zip on disk
serbia-address-mcp data pull      # download the newest prebuilt DB instead of building
```

Caching avoids downloading or building more than needed. The download server sends no ETag,
Last-Modified or size, so the rules are:

- A raw download is reused for 30 days (`SERBIA_ADDRESS_MAX_AGE`). Only the 2 newest are kept.
- A database is named after the sha256 of the CSVs plus the schema and normaliser versions.
  It is rebuilt only when one of those changes. A full build takes about 70 s.
- The server picks a database in this order: `SERBIA_ADDRESS_DB`, then the local `current`
  database, then the newest compatible GitHub release, then a local build.

| Variable | Default |
| --- | --- |
| `SERBIA_ADDRESS_DB` | use exactly this database file |
| `SERBIA_ADDRESS_CACHE_DIR` | `~/.cache/serbia-address-mcp` (raw downloads) |
| `SERBIA_ADDRESS_DATA_DIR` | `~/.local/share/serbia-address-mcp` (databases) |
| `SERBIA_ADDRESS_MAX_AGE` | `30` days |
| `SERBIA_ADDRESS_RELEASE_REPO` | `Sobot/serbia-mcp-address`. Leave it empty to never pull. |
| `FASTMCP_DOCKET_URL` | in-memory task backend. Set a Redis URL when running several instances. |

More detail: [docs/data.md](docs/data.md).

## Deployment

GitHub Actions builds, publishes and deploys everything:

- `ci.yml` runs lint and tests on a fixture database made of 19 real streets. It also builds
  the Docker image and smoke-tests it.
- `data.yml` runs monthly. It fetches the data, building and releasing a `data-<key>` database
  only when the key is new. It then tests the full database and deploys.
- `deploy.yml` bakes the newest data release into the image, pushes it to GHCR and Artifact
  Registry, deploys to Cloud Run and smoke-tests the new revision.

Setup and the required variables are in [docs/deployment.md](docs/deployment.md).

## Development

```bash
uv sync
uv run pytest                 # unit + golden tests on tests/fixtures (real RGZ rows)
uv run pytest -m full -s      # against the full database: goldens, CRS, latency
uv run ruff check . && uv run ruff format --check .
uv run python scripts/fixture_db.py build/addresses.sqlite   # small DB for demos and Docker
uv run python scripts/make_fixtures.py                       # regenerate the fixtures
```

Change the normaliser (`normalize.py`) only together with `NORMALIZER_VERSION`, and the
schema only together with `SCHEMA_VERSION` (both in `config.py`). Either bump makes the next
data run publish a new database.

## Data licence

The address data © Republički geodetski zavod (RGZ), published on data.gov.rs under the
[Open Data License of the Republic of Serbia](https://data.gov.rs/sr/pages/licenses/). It is
not an official extract: for legal purposes, use RGZ's own services.
