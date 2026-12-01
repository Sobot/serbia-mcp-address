"""Command line: serve the MCP server, look up addresses, and manage the data."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated

import typer

from . import fetch as fetch_mod
from . import release as release_mod
from .cache import latest_snapshot, list_snapshots, resolve_db, utcnow
from .config import NORMALIZER_VERSION, SCHEMA_VERSION, Settings

app = typer.Typer(help="Serbian address lookup MCP server (RGZ address register).")
data_app = typer.Typer(help="Download, cache and build the address data.")
app.add_typer(data_app, name="data")


def _progress(name: str, done: int) -> None:
    typer.echo(f"\r  {name}: {done / 1024 / 1024:8.1f} MB", nl=False, err=True)


@data_app.command("fetch")
def data_fetch(
    force: Annotated[bool, typer.Option(help="Download even if a fresh snapshot exists.")] = False,
) -> None:
    """Download the CSV exports, or reuse a snapshot younger than SERBIA_ADDRESS_MAX_AGE days."""
    settings = Settings.from_env()
    result = fetch_mod.fetch(settings, force=force, progress=_progress)
    snap = result.snapshot
    if not result.reused:
        typer.echo("", err=True)
    verb = "reused" if result.reused else "downloaded"
    typer.echo(
        f"{verb} {snap.path} (age {snap.age().days} d, "
        f"source sha {snap.manifest.source_sha256[:12]})"
    )


@data_app.command("build")
def data_build(
    force: Annotated[bool, typer.Option(help="Rebuild even if the database exists.")] = False,
) -> None:
    """Build the SQLite database from the newest raw snapshot (skipped if already built)."""
    from .build import build

    settings = Settings.from_env()
    snap = latest_snapshot(settings)
    if snap is None:
        typer.echo("No raw snapshot: run `data fetch` (or `data seed <dir>`) first.", err=True)
        raise typer.Exit(1)
    result = build(settings, snap, force=force, progress=lambda m: typer.echo(f"  {m}", err=True))
    verb = "built" if result.built else "already built"
    typer.echo(f"{verb} {result.path}")
    typer.echo(json.dumps(result.counts))


@data_app.command("key")
def data_key() -> None:
    """Print the database key of the newest snapshot (used by CI to name releases)."""
    from .cache import db_key

    snap = latest_snapshot(Settings.from_env())
    if snap is None:
        raise typer.Exit(1)
    typer.echo(db_key(snap.manifest.source_sha256))


@data_app.command("seed")
def data_seed(
    source: Annotated[
        Path, typer.Argument(help="Directory holding kucni_br_csv.zip, ulica_csv.zip.")
    ],
) -> None:
    """Create a snapshot from zips already on disk, without downloading."""
    snap = fetch_mod.seed(Settings.from_env(), source)
    typer.echo(f"seeded {snap.path} (source sha {snap.manifest.source_sha256[:12]})")


@data_app.command("pull")
def data_pull(
    repo: Annotated[str | None, typer.Option(help="owner/repo with data-* releases.")] = None,
) -> None:
    """Download the newest prebuilt database from GitHub Releases."""
    settings = Settings.from_env()
    with fetch_mod.make_client() as client:
        path = release_mod.pull(settings, client, repo=repo)
    typer.echo(f"current database: {path}")


@data_app.command("status")
def data_status(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Show cached snapshots and the database the server would use."""
    settings = Settings.from_env()
    now = utcnow()
    snapshots = [
        {
            "path": str(s.path),
            "downloaded_at": s.manifest.downloaded_at,
            "age_days": round(s.age(now).total_seconds() / 86400, 1),
            "origin": s.manifest.origin,
            "source_sha256": s.manifest.source_sha256,
            "fresh": s.age(now).days < settings.max_age_days,
        }
        for s in list_snapshots(settings.raw_dir)
    ]
    try:
        db = resolve_db(settings)
    except FileNotFoundError as exc:
        db = None
        typer.echo(str(exc), err=True)
    status = {
        "cache_dir": str(settings.cache_dir),
        "data_dir": str(settings.data_dir),
        "max_age_days": settings.max_age_days,
        "schema_version": SCHEMA_VERSION,
        "normalizer_version": NORMALIZER_VERSION,
        "snapshots": snapshots,
        "database": str(db) if db else None,
    }
    if as_json:
        typer.echo(json.dumps(status, indent=2))
        return
    typer.echo(f"cache: {status['cache_dir']}\ndata:  {status['data_dir']}")
    typer.echo(f"versions: schema {SCHEMA_VERSION}, normaliser {NORMALIZER_VERSION}")
    if not snapshots:
        typer.echo("snapshots: none")
    for s in snapshots:
        flag = "fresh" if s["fresh"] else "stale"
        typer.echo(
            f"snapshot {Path(s['path']).name}: {s['age_days']} d old ({flag}), "
            f"sha {s['source_sha256'][:12]}, {s['origin']}"
        )
    typer.echo(f"database: {status['database'] or 'none'}")


def _ensure_db(settings: Settings) -> Path:
    try:
        db = resolve_db(settings)
    except FileNotFoundError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    if db is not None:
        return db
    if settings.release_repo:
        typer.echo(
            f"No local database; pulling the prebuilt one from {settings.release_repo}...", err=True
        )
        try:
            with fetch_mod.make_client() as client:
                return release_mod.pull(settings, client)
        except Exception as exc:  # fall through to the instructions below
            typer.echo(f"  pull failed: {exc}", err=True)
    typer.echo(
        "No address database. Run `serbia-address-mcp data pull`, or build one locally with "
        "`serbia-address-mcp data fetch && serbia-address-mcp data build`.",
        err=True,
    )
    raise typer.Exit(1)


@app.command()
def serve(
    transport: Annotated[str, typer.Option(help="stdio or http.")] = "stdio",
    host: Annotated[str, typer.Option(help="HTTP bind address.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(envvar="PORT", help="HTTP port.")] = 8000,
) -> None:
    """Run the MCP server (stdio for desktop clients, http for hosting)."""
    from .server import create_server

    db = _ensure_db(Settings.from_env())
    print(f"serbia-address-mcp: using {db}", file=sys.stderr)
    server = create_server(db)
    if transport == "stdio":
        server.run(transport="stdio", show_banner=False)
    elif transport == "http":
        server.run(transport="http", host=host, port=port, path="/mcp", show_banner=False)
    else:
        raise typer.BadParameter("transport must be stdio or http")


@app.command()
def lookup(
    query: Annotated[str, typer.Argument(help="Address as free text, any script.")],
    municipality: Annotated[str | None, typer.Option(help="Narrow to a municipality.")] = None,
    limit: Annotated[int, typer.Option(min=1, max=10)] = 5,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Look up an address directly, without MCP."""
    from .db import AddressDB
    from .search import AddressSearch

    search = AddressSearch(AddressDB(_ensure_db(Settings.from_env())))
    result = search.lookup(query=query, municipality=municipality, limit=limit)
    if as_json:
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
        return
    typer.echo(result["summary"])
    for i, r in enumerate(result["results"], 1):
        ko = r["cadastral_municipality"]
        typer.echo(f"{i}. {r['label']['text']}  [{r['municipality']}]  match={r['match']}")
        typer.echo(
            f"   id {r['address_id']}  {r['lat']:.6f}, {r['lon']:.6f}"
            + (f"  KO {ko['name']} ({ko['code']})" if ko else "")
            + (f"  parcela {r['parcel']}" if r.get("parcel") else "")
        )
        typer.echo(f"   {r['osm_url']}")
    for caveat in result["caveats"][1:]:
        typer.echo(f"note: {caveat}")


if __name__ == "__main__":
    app()
