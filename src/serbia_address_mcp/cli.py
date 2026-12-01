"""Command line: `serbia-address-mcp data ...` (serve and lookup arrive in later steps)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from . import fetch as fetch_mod
from . import release as release_mod
from .cache import list_snapshots, resolve_db, utcnow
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


if __name__ == "__main__":
    app()
