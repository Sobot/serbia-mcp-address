"""Raw-download snapshots, database keys and database resolution.

Layout:
    <cache_dir>/raw/<YYYYMMDDTHHMMSSZ>/
        manifest.json              written last: a snapshot without it is incomplete
        kucni_br_csv.zip, kucni_br_csv/kucni_broj.csv
        ulica_csv.zip,    ulica_csv/ulica.csv
    <data_dir>/addresses-<sha12>-s<schema>-n<norm>.sqlite
    <data_dir>/current.sqlite -> addresses-....sqlite

The download server sends no ETag, Last-Modified or size, so freshness is a time limit on the
newest snapshot, and "did the data change" is the sha256 of the extracted CSVs.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .config import NORMALIZER_VERSION, SCHEMA_VERSION, Settings

MANIFEST = "manifest.json"
_CHUNK = 1024 * 1024


def utcnow() -> datetime:
    return datetime.now(UTC)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def source_sha256(csv_hashes: dict[str, str]) -> str:
    """One hash for the whole source: order-independent over (relative path, file hash)."""
    digest = hashlib.sha256()
    for name in sorted(csv_hashes):
        digest.update(f"{name}\t{csv_hashes[name]}\n".encode())
    return digest.hexdigest()


# --------------------------------------------------------------------------- snapshots


@dataclass
class ExportFile:
    """One downloaded export (a zip) and the CSV files extracted from it."""

    url: str | None
    zip: str
    zip_sha256: str
    zip_size: int
    csv: dict[str, str] = field(default_factory=dict)
    """CSV path relative to the snapshot dir -> sha256."""


@dataclass
class Manifest:
    downloaded_at: str
    """ISO 8601 UTC."""
    origin: str
    """'data.gov.rs' or 'local:<path>' for a seeded snapshot."""
    dataset_last_update: str | None
    exports: dict[str, ExportFile]
    source_sha256: str
    tool_version: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)

    @classmethod
    def from_json(cls, text: str) -> Manifest:
        raw = json.loads(text)
        raw["exports"] = {k: ExportFile(**v) for k, v in raw["exports"].items()}
        return cls(**raw)

    @property
    def downloaded(self) -> datetime:
        return datetime.fromisoformat(self.downloaded_at)


@dataclass(frozen=True)
class Snapshot:
    path: Path
    manifest: Manifest

    def csv_path(self, export: str) -> Path:
        """The (single) CSV extracted from an export, e.g. 'kucni_br_csv'."""
        files = list(self.manifest.exports[export].csv)
        if len(files) != 1:
            raise ValueError(f"{export}: expected one CSV, found {files}")
        return self.path / files[0]

    def age(self, now: datetime | None = None) -> timedelta:
        return (now or utcnow()) - self.manifest.downloaded


def snapshot_name(now: datetime) -> str:
    return now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def list_snapshots(raw_dir: Path) -> list[Snapshot]:
    """Complete snapshots (those with a readable manifest), newest first."""
    if not raw_dir.is_dir():
        return []
    snapshots = []
    for child in raw_dir.iterdir():
        manifest = child / MANIFEST
        if not manifest.is_file():
            continue
        try:
            snapshots.append(Snapshot(child, Manifest.from_json(manifest.read_text("utf-8"))))
        except (ValueError, KeyError, TypeError):
            continue  # corrupt manifest: treat as incomplete
    snapshots.sort(key=lambda s: s.manifest.downloaded, reverse=True)
    return snapshots


def latest_snapshot(settings: Settings) -> Snapshot | None:
    snapshots = list_snapshots(settings.raw_dir)
    return snapshots[0] if snapshots else None


def fresh_snapshot(settings: Settings, now: datetime | None = None) -> Snapshot | None:
    """The newest snapshot if it is younger than settings.max_age_days, else None."""
    newest = latest_snapshot(settings)
    if newest and newest.age(now) < timedelta(days=settings.max_age_days):
        return newest
    return None


def prune_snapshots(raw_dir: Path, keep: int, protect: Iterable[Path] = ()) -> list[Path]:
    """Keep the `keep` newest complete snapshots; drop older ones and incomplete leftovers."""
    protected = {p.resolve() for p in protect}
    complete = list_snapshots(raw_dir)
    keep_paths = {s.path.resolve() for s in complete[: max(keep, 1)]} | protected
    removed = []
    for child in raw_dir.iterdir() if raw_dir.is_dir() else []:
        if child.is_dir() and child.resolve() not in keep_paths:
            shutil.rmtree(child)
            removed.append(child)
    return removed


# --------------------------------------------------------------------------- databases


def db_key(source_sha: str, schema: int = SCHEMA_VERSION, norm: int = NORMALIZER_VERSION) -> str:
    return f"addresses-{source_sha[:12]}-s{schema}-n{norm}"


def db_path_for(settings: Settings, source_sha: str) -> Path:
    return settings.db_dir / f"{db_key(source_sha)}.sqlite"


def compatible_suffix() -> str:
    """Databases built by other schema or normaliser versions can't be read by this code."""
    return f"-s{SCHEMA_VERSION}-n{NORMALIZER_VERSION}"


def set_current(settings: Settings, db_file: Path) -> None:
    """Point the `current` link at db_file, atomically."""
    link = settings.current_link
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp = link.with_name(link.name + ".tmp")
    tmp.unlink(missing_ok=True)
    target = db_file.name if db_file.parent.resolve() == link.parent.resolve() else db_file
    tmp.symlink_to(target)
    os.replace(tmp, link)


def resolve_db(settings: Settings) -> Path | None:
    """The database the server should open, without downloading or building anything.

    1. SERBIA_ADDRESS_DB (must exist), 2. the local `current` link, if it points at a database
    this code can read. Steps 3-4 (release pull, local build) are the caller's decision.
    """
    if settings.db_override is not None:
        if not settings.db_override.is_file():
            raise FileNotFoundError(f"SERBIA_ADDRESS_DB not found: {settings.db_override}")
        return settings.db_override
    link = settings.current_link
    if link.exists():
        target = link.resolve()
        if target.is_file() and target.stem.endswith(compatible_suffix()):
            return target
    return None
