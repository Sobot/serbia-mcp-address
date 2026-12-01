"""The FastMCP server: tools, resources, prompt, completions and the map view (MCP App)."""

from __future__ import annotations

import asyncio
import json
import threading
from importlib import resources
from pathlib import Path
from typing import Annotated, Any

from fastmcp import Context, FastMCP
from fastmcp.apps import AppConfig, ResourceCSP
from fastmcp.tools import ToolResult
from fastmcp_tasks import TasksExtension
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import __version__
from .cache import resolve_db
from .config import Settings
from .db import AddressDB
from .normalize import norm_name
from .schemas import ABOUT, BATCH, ENVELOPE
from .search import AddressSearch

CONTRACT_VERSION = "0.2"
MAP_URI = "ui://srbija/map.html"
TILE_HOSTS = ["https://tile.openstreetmap.org", "https://unpkg.com"]

INSTRUCTIONS = (
    "Serbian address lookup over the RGZ address register (Адресни регистар, data.gov.rs). "
    "Put the address in `query` exactly as the user wrote it, in Cyrillic or Latin, with or "
    "without diacritics ('Кнез Михаилова 5, Београд', 'knez mihailova 5 bg'). Add the town "
    "when you know it: street names repeat across Serbia. Results carry an `address_id`, WGS84 "
    "coordinates, Google Maps and OpenStreetMap links, and the cadastral municipality (KO) and "
    "parcel for parcel lookups. Cite the result's `citation`. `match: street_only` means the "
    "house number was not found. Call `about` for data freshness."
)

_META = {
    "rs.mcpsrbija/domain": "address",
    "rs.mcpsrbija/tier": "free",
    "rs.mcpsrbija/status": "live",
}
_READ_ONLY = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
)
_MAP_APP = AppConfig(resource_uri=MAP_URI, visibility=["model", "app"])


class _State:
    """Opens the database lazily, once."""

    def __init__(self, db_path: Path | None = None) -> None:
        self._db_path = db_path
        self._search: AddressSearch | None = None
        self._lock = threading.Lock()

    @property
    def search(self) -> AddressSearch:
        if self._search is None:
            with self._lock:
                if self._search is None:
                    path = self._db_path or resolve_db(Settings.from_env())
                    if path is None:
                        raise RuntimeError(
                            "No address database. Run `serbia-address-mcp data pull` "
                            "(prebuilt) or `data fetch` + `data build`."
                        )
                    self._search = AddressSearch(AddressDB(path))
        return self._search


def _result(envelope: dict) -> ToolResult:
    return ToolResult(content=envelope["summary"], structured_content=envelope)


def create_server(db_path: Path | None = None) -> FastMCP:
    state = _State(db_path)
    mcp = FastMCP(
        name="serbia-address-mcp",
        instructions=INSTRUCTIONS,
        version=__version__,
    )
    # Background tasks (address_lookup_batch). The backend is in-memory unless
    # FASTMCP_DOCKET_URL points at Redis, which multi-instance deployments need.
    mcp.add_extension(TasksExtension())

    # ------------------------------------------------------------------ tools

    @mcp.tool(
        name="address_lookup",
        title="Pretraga adresa",
        description=(
            "Free-text Serbian address in any script -> candidate addresses with RGZ address ID, "
            "WGS84 coordinates, Google Maps / OpenStreetMap links, settlement, municipality and "
            "cadastral municipality (katastarska opština) with parcel. Use it to place an "
            "address on the map or to get the KO and parcel before parcel_get. Example query: "
            "'Кнез Михаилова 5, Београд' or 'knez mihailova 5 bg'."
        ),
        output_schema=ENVELOPE,
        annotations=_READ_ONLY,
        meta={**_META, "rs.mcpsrbija/p95Ms": 300},
        app=_MAP_APP,
    )
    def address_lookup(
        query: Annotated[
            str | None,
            Field(description="The address as the user wrote it.", max_length=300),
        ] = None,
        address_id: Annotated[
            str | None,
            Field(description="RGZ address ID (or 'street:<id>') from a previous result."),
        ] = None,
        municipality: Annotated[
            str | None,
            Field(description="Optional municipality or town (opština) to narrow the match."),
        ] = None,
        limit: Annotated[int, Field(ge=1, le=10)] = 5,
    ) -> ToolResult:
        if not query and not address_id:
            raise ValueError("Give either `query` or `address_id`.")
        return _result(
            state.search.lookup(
                query=query, address_id=address_id, municipality=municipality, limit=limit
            )
        )

    @mcp.tool(
        name="address_lookup_batch",
        title="Pretraga više adresa",
        description=(
            "Up to 1,000 free-text addresses at once (e.g. a column from a spreadsheet). "
            "Returns the best match per query, or null. Runs as a background task when the "
            "client supports tasks, with progress notifications."
        ),
        output_schema=BATCH,
        annotations=_READ_ONLY,
        meta={**_META, "rs.mcpsrbija/p95Ms": 1000},
        app=_MAP_APP,
        task=True,
    )
    async def address_lookup_batch(
        queries: Annotated[list[str], Field(min_length=1, max_length=1000)],
        ctx: Context,
        municipality: Annotated[
            str | None, Field(description="Optional municipality applied to every query.")
        ] = None,
    ) -> ToolResult:
        search = state.search
        items: list[dict[str, Any]] = []
        total = len(queries)
        chunk = 50
        for start in range(0, total, chunk):
            part = queries[start : start + chunk]

            def run(part: list[str] = part, offset: int = start) -> list[dict[str, Any]]:
                out = []
                for i, q in enumerate(part):
                    env = search.lookup(query=q, municipality=municipality, limit=1)
                    best = env["results"][0] if env["results"] else None
                    out.append(
                        {
                            "index": offset + i,
                            "query": q,
                            "result": best,
                            "caveats": env["caveats"][1:],
                        }
                    )
                return out

            items += await asyncio.to_thread(run)
            await ctx.report_progress(min(start + chunk, total), total)
        matched = sum(1 for it in items if it["result"])
        summary = f"{matched} of {total} addresses matched."
        return ToolResult(
            content=summary,
            structured_content={
                "summary": summary,
                "items": items,
                "matched": matched,
                "unmatched": total - matched,
            },
        )

    @mcp.tool(
        name="address_reverse",
        title="Adresa na lokaciji",
        description=(
            "WGS84 latitude/longitude -> the nearest registered addresses in Serbia, with "
            "distance in metres. Use it when the user gives coordinates or a map point."
        ),
        output_schema=ENVELOPE,
        annotations=_READ_ONLY,
        meta={**_META, "rs.mcpsrbija/p95Ms": 300},
        app=_MAP_APP,
    )
    def address_reverse(
        lat: Annotated[float, Field(ge=41.8, le=46.2)],
        lon: Annotated[float, Field(ge=18.8, le=23.1)],
        limit: Annotated[int, Field(ge=1, le=10)] = 5,
    ) -> ToolResult:
        return _result(state.search.reverse(lat, lon, limit))

    @mcp.tool(
        name="about",
        title="O MCP Srbija",
        description=(
            "What this server covers: sources, how fresh the address data is, row counts and "
            "known gaps. Call it when unsure whether a question can be answered here, or when "
            "a result looks stale."
        ),
        output_schema=ABOUT,
        annotations=_READ_ONLY,
        meta={**_META, "rs.mcpsrbija/domain": "all", "rs.mcpsrbija/p95Ms": 100},
    )
    def about(
        domain: Annotated[str | None, Field(description="Domain slug, e.g. 'address'.")] = None,
    ) -> ToolResult:
        info = state.search.about()
        domains = [info] if domain in (None, "address") else []
        record = info["sources"][0]["record_date"]
        summary = (
            f"Address register imported on {record}: {info['counts'].get('address', 0):,} "
            f"addresses on {info['counts'].get('street', 0):,} streets."
            if domains
            else f"No domain '{domain}' on this server; it serves 'address'."
        )
        return ToolResult(
            content=summary,
            structured_content={
                "summary": summary,
                "profile": "address",
                "contract_version": CONTRACT_VERSION,
                "domains": domains,
            },
        )

    # ------------------------------------------------------------------ resources

    @mcp.resource(
        MAP_URI,
        name="map",
        title="Mapa adresa",
        description="Map view for address results (MCP App).",
        app=AppConfig(
            csp=ResourceCSP(resource_domains=TILE_HOSTS, connect_domains=TILE_HOSTS),
            prefers_border=True,
        ),
    )
    def map_view() -> str:
        return resources.files("serbia_address_mcp").joinpath("ui/map.html").read_text("utf-8")

    @mcp.resource(
        "address://{address_id}",
        name="address",
        description="One address record by RGZ address ID, as JSON.",
        mime_type="application/json",
    )
    def address_resource(address_id: str) -> str:
        return json.dumps(state.search.by_id(address_id), ensure_ascii=False)

    @mcp.resource(
        "street://{street_id}",
        name="street",
        description="One street (ulica_maticni_broj) with its display point, as JSON.",
        mime_type="application/json",
    )
    def street_resource(street_id: str) -> str:
        return json.dumps(state.search.by_id(f"street:{street_id}"), ensure_ascii=False)

    @mcp.resource(
        "about://address",
        name="about-address",
        description="Freshness and coverage of the address data, as JSON.",
        mime_type="application/json",
    )
    def about_resource() -> str:
        return json.dumps(state.search.about(), ensure_ascii=False)

    # ------------------------------------------------------------------ prompt + completion

    @mcp.prompt(
        name="address_to_parcel",
        title="Od adrese do parcele",
        description="Find the cadastral municipality and parcel behind a street address.",
    )
    def address_to_parcel(address: str, municipality: str | None = None) -> str:
        where = f" in {municipality}" if municipality else ""
        return (
            f"Find the cadastral parcel for the address '{address}'{where}.\n"
            "1. Call address_lookup with the address as `query`"
            + (f" and municipality '{municipality}'" if municipality else "")
            + ".\n2. If the best result's match is street_only, ask the user to confirm the "
            "house number.\n3. Report the cadastral municipality (KO name and code) and the "
            "parcel number from the result, with its citation and map links.\n4. If a "
            "parcel_get tool is available, call it with that KO code and parcel number."
        )

    @mcp.completion
    def complete(ref, argument, context):
        if argument.name != "municipality":
            return None
        prefix = norm_name(argument.value or "")
        return state.search.db.municipalities(prefix, limit=100)

    # ------------------------------------------------------------------ health

    # Cloud Run's front end answers paths ending in "z" itself (404), so /healthz never reaches
    # the container there: /health is the one to probe. /healthz stays for other hosts.
    async def health(_request: Request) -> JSONResponse:
        try:
            meta = state.search.db.meta
        except Exception as exc:  # report, don't crash the probe
            return JSONResponse({"status": "error", "error": str(exc)}, status_code=503)
        return JSONResponse(
            {
                "status": "ok",
                "version": __version__,
                "import_date": meta.get("import_date"),
                "source_sha256": meta.get("source_sha256"),
                "schema_version": meta.get("schema_version"),
                "normalizer_version": meta.get("normalizer_version"),
                "counts": json.loads(meta.get("counts", "{}")),
            }
        )

    mcp.custom_route("/health", methods=["GET"])(health)
    mcp.custom_route("/healthz", methods=["GET"])(health)

    mcp._address_state = state  # type: ignore[attr-defined]  # for tests
    return mcp
