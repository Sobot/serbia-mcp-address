"""Download the RGZ address register CSVs from data.gov.rs into a cached raw snapshot.

Ported from datagouv-mcp/scripts/download_adresni_registar.py: the resource list comes from the
data.gov.rs API, every resource is a ZIP served by download.geosrbija.rs, downloads go to a
`.part` file first, and extraction refuses paths that escape the target directory.
"""

from __future__ import annotations

import shutil
import urllib.parse
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx

from . import __version__
from .cache import (
    MANIFEST,
    ExportFile,
    Manifest,
    Snapshot,
    fresh_snapshot,
    prune_snapshots,
    sha256_file,
    snapshot_name,
    source_sha256,
    utcnow,
)
from .config import DATASET_API_URL, REQUIRED_EXPORTS, USER_AGENT, Settings

Progress = Callable[[str, int], None]
"""progress(export_name, bytes_so_far)."""

_CHUNK = 1024 * 1024


class FetchError(RuntimeError):
    pass


@dataclass(frozen=True)
class FetchResult:
    snapshot: Snapshot
    reused: bool
    """True when a fresh snapshot was reused and nothing was downloaded."""


def make_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": USER_AGENT},
        timeout=httpx.Timeout(60.0, read=600.0),
        follow_redirects=True,
        transport=transport,
    )


# --------------------------------------------------------------------------- API


def export_name(resource: dict) -> str:
    """The export's file name from the `fileName` query param, e.g. 'kucni_br_csv'."""
    query = urllib.parse.parse_qs(urllib.parse.urlparse(resource["url"]).query)
    return Path(query.get("fileName", [resource["id"]])[0]).name


def list_resources(client: httpx.Client) -> tuple[dict, dict[str, dict]]:
    """(dataset metadata, {export name: resource}) for the CSV resources."""
    response = client.get(DATASET_API_URL)
    response.raise_for_status()
    dataset = response.json()
    resources = {
        export_name(r): r
        for r in dataset.get("resources", [])
        if (r.get("format") or "").lower() == "csv"
    }
    missing = [name for name in REQUIRED_EXPORTS if name not in resources]
    if missing:
        raise FetchError(f"data.gov.rs dataset has no CSV export(s): {', '.join(missing)}")
    return dataset, resources


# --------------------------------------------------------------------------- files


def download(
    client: httpx.Client, url: str, target: Path, progress: Callable[[int], None] | None = None
) -> None:
    """Stream url to target via target.part; target appears only when complete."""
    partial = target.with_name(target.name + ".part")
    done = 0
    try:
        with client.stream("GET", url) as response, partial.open("wb") as out:
            response.raise_for_status()
            for chunk in response.iter_bytes(_CHUNK):
                out.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done)
        if done == 0:
            raise FetchError(f"empty download: {url}")
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


def extract(archive: Path, target_dir: Path) -> list[Path]:
    """Extract archive into target_dir, refusing members that would land outside it."""
    target_dir.mkdir(parents=True, exist_ok=True)
    root = target_dir.resolve()
    with zipfile.ZipFile(archive) as zf:
        for member in zf.infolist():
            dest = (target_dir / member.filename).resolve()
            if not dest.is_relative_to(root):
                raise FetchError(f"unsafe path in archive {archive.name}: {member.filename}")
        zf.extractall(target_dir)
        return [target_dir / name for name in zf.namelist() if not name.endswith("/")]


def _record_export(snapshot_dir: Path, name: str, url: str | None) -> ExportFile:
    archive = snapshot_dir / f"{name}.zip"
    files = extract(archive, snapshot_dir / name)
    csvs = {
        p.relative_to(snapshot_dir).as_posix(): sha256_file(p)
        for p in files
        if p.suffix.lower() == ".csv"
    }
    if not csvs:
        raise FetchError(f"{archive.name} contains no CSV file")
    return ExportFile(
        url=url,
        zip=archive.name,
        zip_sha256=sha256_file(archive),
        zip_size=archive.stat().st_size,
        csv=csvs,
    )


def _finish(
    settings: Settings,
    snapshot_dir: Path,
    exports: dict[str, ExportFile],
    *,
    now: datetime,
    origin: str,
    dataset_last_update: str | None,
) -> Snapshot:
    all_csv = {path: sha for e in exports.values() for path, sha in e.csv.items()}
    manifest = Manifest(
        downloaded_at=now.astimezone(UTC).isoformat(),
        origin=origin,
        dataset_last_update=dataset_last_update,
        exports=exports,
        source_sha256=source_sha256(all_csv),
        tool_version=__version__,
    )
    # The manifest is written last and atomically: it is what marks the snapshot complete.
    tmp = snapshot_dir / (MANIFEST + ".tmp")
    tmp.write_text(manifest.to_json(), "utf-8")
    tmp.replace(snapshot_dir / MANIFEST)
    snapshot = Snapshot(snapshot_dir, manifest)
    prune_snapshots(settings.raw_dir, settings.keep_raw, protect=[snapshot_dir])
    return snapshot


def _new_snapshot_dir(settings: Settings, now: datetime) -> Path:
    path = settings.raw_dir / snapshot_name(now)
    if path.exists():  # leftover from a failed run in the same second
        shutil.rmtree(path)
    path.mkdir(parents=True)
    return path


# --------------------------------------------------------------------------- entry points


def fetch(
    settings: Settings,
    *,
    force: bool = False,
    client: httpx.Client | None = None,
    now: datetime | None = None,
    progress: Progress | None = None,
) -> FetchResult:
    """Return a raw snapshot, downloading only if none is fresh enough (or force=True)."""
    now = now or utcnow()
    if not force and (fresh := fresh_snapshot(settings, now)):
        return FetchResult(fresh, reused=True)

    own_client = client is None
    client = client or make_client()
    snapshot_dir = _new_snapshot_dir(settings, now)
    try:
        dataset, resources = list_resources(client)
        exports = {}
        for name in REQUIRED_EXPORTS:
            url = resources[name]["url"]
            cb = (lambda n, _name=name: progress(_name, n)) if progress else None
            download(client, url, snapshot_dir / f"{name}.zip", cb)
            exports[name] = _record_export(snapshot_dir, name, url)
        snapshot = _finish(
            settings,
            snapshot_dir,
            exports,
            now=now,
            origin="data.gov.rs",
            dataset_last_update=dataset.get("last_update"),
        )
    except BaseException:
        shutil.rmtree(snapshot_dir, ignore_errors=True)
        raise
    finally:
        if own_client:
            client.close()
    return FetchResult(snapshot, reused=False)


def seed(settings: Settings, source_dir: Path, *, now: datetime | None = None) -> Snapshot:
    """Create a snapshot from zips already on disk (e.g. a previous manual download).

    The snapshot's time is the newest zip's modification time, so the usual age rules apply.
    """
    zips = {name: source_dir / f"{name}.zip" for name in REQUIRED_EXPORTS}
    missing = [str(p) for p in zips.values() if not p.is_file()]
    if missing:
        raise FetchError(f"missing: {', '.join(missing)}")
    if now is None:
        newest = max(p.stat().st_mtime for p in zips.values())
        now = datetime.fromtimestamp(newest).astimezone()
    snapshot_dir = _new_snapshot_dir(settings, now)
    try:
        exports = {}
        for name, src in zips.items():
            shutil.copy2(src, snapshot_dir / src.name)
            exports[name] = _record_export(snapshot_dir, name, url=None)
        return _finish(
            settings,
            snapshot_dir,
            exports,
            now=now,
            origin=f"local:{source_dir.resolve()}",
            dataset_last_update=None,
        )
    except BaseException:
        shutil.rmtree(snapshot_dir, ignore_errors=True)
        raise
