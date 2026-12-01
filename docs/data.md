# Data: source, caching, database

## Source

The source is the data.gov.rs dataset **Адресни регистар** (id `5fcf5ca67de272573b9c2722`,
licence `sodl`), published by RGZ. The server reads the resource list from
`https://data.gov.rs/api/1/datasets/<id>/` and downloads two CSV zips, which
download.geosrbija.rs generates on request:

| Export | CSV | Rows | Size (zip → CSV) |
| --- | --- | --- | --- |
| `kucni_br_csv` | `kucni_broj.csv`: house numbers | 2,492,784 | 147 MB → 778 MB |
| `ulica_csv` | `ulica.csv`: streets with line geometry | 96,050 | 51 MB → 205 MB |

Figures are from the 2026-11-28 download. Quirks the build handles:

- Every name comes twice, in Cyrillic and in Latin (`*_lat`). The Latin forms use mixed-case
  digraphs (`KRALjA`), so everything is lowercased.
- House numbers are text, and about 411k carry a letter suffix: `5А` (Cyrillic А), `2Ђ`, `1Ж`.
- Coordinates are projected metres in UTM zone 34N. `utm.py` converts them to WGS84 with the
  Krüger series, which matches pyproj to under 1 mm across Serbia (tested). The runtime does
  not need pyproj.
- The city of Belgrade is split into one settlement per municipality ("БЕОГРАД (СТАРИ
  ГРАД)").
- There are no postal codes and no history: only active addresses.

## Caching

The export server sends `cache-control: no-store` and no ETag, Last-Modified or
Content-Length. The data.gov.rs `last_update` also lags the content. So "is there new data"
is decided by a time limit plus a content hash:

```
~/.cache/serbia-address-mcp/raw/<YYYYMMDDTHHMMSSZ>/
    manifest.json          written last; a folder without it is incomplete and gets removed
    kucni_br_csv.zip  kucni_br_csv/kucni_broj.csv
    ulica_csv.zip     ulica_csv/ulica.csv
~/.local/share/serbia-address-mcp/
    addresses-<sha12>-s<schema>-n<norm>.sqlite
    current.sqlite -> addresses-....sqlite
```

| Step | Reused when | Redone when |
| --- | --- | --- |
| `data fetch` | the newest snapshot is younger than `SERBIA_ADDRESS_MAX_AGE` (30 days) | older, or `--force`. A failed download leaves the previous snapshot in place. |
| `data build` | a database with the same key exists | data sha, `SCHEMA_VERSION` or `NORMALIZER_VERSION` changed, or `--force` |
| CI raw cache | same month (`actions/cache` key `raw-YYYY-MM`) | new month, or a manual run with `force` |
| CI release | release `data-<key>` exists: the workflow stops | new key |

The **key** is `addresses-<first 12 hex of the source sha>-s<schema>-n<normaliser>`. The
source sha is a sha256 over the sha256 of each extracted CSV, so the same content
downloaded twice gives the same key.

## Database schema

| Table | Holds |
| --- | --- |
| `municipality`, `settlement`, `cadastral_municipality` | id, Cyrillic, Latin, `norm` (folded). `settlement.n_addresses` is the ranking size of the whole city (all "Beograd (…)" parts together). |
| `street` | id (`ulica_maticni_broj`), settlement, municipality, type, names, `norm`, a display point (mean of its addresses, else of its line), address count |
| `address` | id (`kucni_broj_id`), street, number (Cyrillic, Latin, `number_norm`), settlement, KO, parcel, lat/lon |
| `street_fts` | FTS5 over the folded street, settlement and municipality names; `unicode61 remove_diacritics 2`, prefix indexes 1–3 |
| `meta` | source sha, download time, import date, versions, counts, builder |

Indexes: `address(street_rowid, number_norm)` for the house-number lookup and `address(lat)`
for reverse lookup. The build ends with `ANALYZE`, an FTS `optimize` and `VACUUM`. The server
opens the file with `mode=ro&immutable=1`, a 512 MB mmap and `query_only`.

A full build takes about 70 s and gives a 244 MB file (75 MB as `.sqlite.zst`).

## Releases

`data.yml` publishes `data-<key>` releases with three assets: `<key>.sqlite.zst`,
`<key>.sqlite.zst.sha256` and `<key>.manifest.json`. `data pull` (and `serve` on first run)
takes the newest release built for the running code's schema and normaliser versions, checks
the sha256, unpacks it and points `current` at it.
