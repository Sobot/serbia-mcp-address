# MCP surface

The server is built on FastMCP 4 and follows the address domain of the Serbia MCP Contract
(spec 2026-07-28). Every tool is read-only (`readOnlyHint`, `idempotentHint`) and carries the
`rs.mcpsrbija/*` `_meta` keys. It returns `structuredContent` that matches its `outputSchema`
(see `schemas.py`), plus a one-line text summary.

## Tools

### `address_lookup`

| Argument | |
| --- | --- |
| `query` | the address as the user wrote it, any script |
| `address_id` | an id from an earlier result: an RGZ id, or `street:<id>` |
| `municipality` | optional filter, e.g. `Novi Sad`, `Stari grad` |
| `limit` | 1–10, default 5 |

It returns an envelope `{summary, results[], caveats[], coverage_gaps[]}`. Each result has:

- `address_id`, `label` (`text`, `script`, `text_latin`), `street`, `street_id`,
  `house_number`, `settlement`, `municipality`;
- `cadastral_municipality` (`code`, `name`), `parcel`, `postal_code` (always null);
- `lat`, `lon` (WGS84), `google_maps_url`, `osm_url`;
- `match`, and a `citation` with `register: rgz_address` and `source: rgz-address@<import date>`.

The label follows the query's script: a Cyrillic query gets a Cyrillic label, and
`text_latin` is always filled.

### `address_lookup_batch`

Takes `queries` (1–1,000) and an optional `municipality`. It returns
`{summary, items[{index, query, result|null, caveats}], matched, unmatched}`. It is declared
with `task=True`: clients that support MCP tasks get a task handle and progress
notifications, and other clients get the result inline.

The task backend is in memory unless `FASTMCP_DOCKET_URL` points at Redis. With more than one
Cloud Run instance, set Redis, or polls may land on another instance.

### `address_reverse`

Takes `lat` and `lon` (within Serbia's bounding box) and `limit`. It returns the nearest
addresses, each with `distance_m`.

### `about`

Returns the profile, contract version and the `address` domain: source `rgz-address` (mode
`indexed`), `record_date` (import date), `stale` (true after 45 days), counts and gaps.

## Map view (MCP App)

`ui://srbija/map.html` is served as `text/html;profile=mcp-app`. Each address tool links to it
through `_meta.ui = {resourceUri, visibility: ["model", "app"]}`.

- It talks to the host over `postMessage` JSON-RPC: `ui/initialize`,
  `ui/notifications/initialized`, `ui/notifications/tool-result`,
  `ui/notifications/host-context-changed` (theme), `ui/notifications/size-changed`.
- It draws OpenStreetMap tiles with Leaflet 1.9.4, loaded from unpkg with SRI hashes. Each
  result gets a numbered marker, and the best match is highlighted.
- Popups show the label in both scripts, the match, the KO and parcel, the coordinates and the
  map links (opened with `ui/open-link`).
- "Use this address" calls `tools/call address_lookup {address_id}` and sends a `ui/message`.
- Batch results show all points, with failed queries listed.
- The CSP declares `tile.openstreetmap.org` and `unpkg.com`.

The OSM tile usage policy does not allow heavy production traffic, so switch the tile URL to a
provider (MapTiler, Stadia, self-hosted) before launch, and update the CSP to match.

## Resources, prompt, completion, health

- `address://{address_id}` and `street://{street_id}` return the lookup envelope as JSON.
  `about://address` returns the coverage info.
- Prompt `address_to_parcel(address, municipality?)`: steps from an address to its KO and
  parcel, then to `parcel_get` when that tool is available.
- Completion for the prompt's `municipality` argument comes from the municipality table
  (`nov` → Nova Crnja … Novi Sad).
- `GET /health` (also `/healthz`; HTTP only) returns the status, version, import date, source sha, versions
  and counts. It returns 503 when no database is loaded.

## Mounting in mcp-srbija

The tool names already carry the `address_` prefix, so mount without a prefix:

```python
from fastmcp import FastMCP
from fastmcp.server import create_proxy
from fastmcp_tasks import TasksExtension

srbija = FastMCP("mcp-srbija")
srbija.add_extension(TasksExtension())  # required: address_lookup_batch is task-enabled

# over HTTP, to the Cloud Run service
srbija.mount(create_proxy("https://<service>.run.app/mcp"))

# or in the same process
from serbia_address_mcp.server import create_server

srbija.mount(create_server(db_path))
```

Without the tasks extension on the hub, the hub refuses to start: FastMCP checks that
task-enabled tools have a task backend. The in-process form is tested: all four tools appear
on the hub unchanged.
