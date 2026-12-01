from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from serbia_address_mcp.cache import (
    db_key,
    db_path_for,
    resolve_db,
    set_current,
    source_sha256,
)
from serbia_address_mcp.config import NORMALIZER_VERSION, SCHEMA_VERSION, Settings

SHA = "ab" * 32


def test_source_sha_is_order_independent():
    a = source_sha256({"x/a.csv": "1", "y/b.csv": "2"})
    b = source_sha256({"y/b.csv": "2", "x/a.csv": "1"})
    assert a == b
    assert a != source_sha256({"x/a.csv": "1", "y/b.csv": "3"})


def test_db_key_carries_data_schema_and_normaliser():
    assert db_key(SHA, 3, 7) == f"addresses-{SHA[:12]}-s3-n7"
    assert db_key(SHA) == f"addresses-{SHA[:12]}-s{SCHEMA_VERSION}-n{NORMALIZER_VERSION}"


def test_resolve_db_none_when_nothing_built(settings: Settings):
    assert resolve_db(settings) is None


def test_resolve_db_follows_current_link(settings: Settings):
    db = db_path_for(settings, SHA)
    db.parent.mkdir(parents=True)
    db.write_bytes(b"sqlite")
    set_current(settings, db)
    assert settings.current_link.is_symlink()
    assert resolve_db(settings) == db.resolve()


def test_set_current_replaces_previous_link(settings: Settings):
    settings.db_dir.mkdir(parents=True)
    old = db_path_for(settings, "11" * 32)
    new = db_path_for(settings, "22" * 32)
    old.write_bytes(b"a")
    new.write_bytes(b"b")
    set_current(settings, old)
    set_current(settings, new)
    assert resolve_db(settings) == new.resolve()


def test_resolve_db_ignores_incompatible_versions(settings: Settings):
    settings.db_dir.mkdir(parents=True)
    other = settings.db_dir / f"{db_key(SHA, SCHEMA_VERSION + 1, NORMALIZER_VERSION)}.sqlite"
    other.write_bytes(b"x")
    set_current(settings, other)
    assert resolve_db(settings) is None


def test_env_override_wins(settings: Settings, tmp_path: Path):
    db = db_path_for(settings, SHA)
    db.parent.mkdir(parents=True)
    db.write_bytes(b"x")
    set_current(settings, db)
    override = tmp_path / "baked.sqlite"
    override.write_bytes(b"y")
    s = dataclasses.replace(settings, db_override=override)
    assert resolve_db(s) == override


def test_env_override_must_exist(settings: Settings, tmp_path: Path):
    s = dataclasses.replace(settings, db_override=tmp_path / "missing.sqlite")
    with pytest.raises(FileNotFoundError):
        resolve_db(s)


def test_settings_from_env(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("SERBIA_ADDRESS_CACHE_DIR", str(tmp_path / "c"))
    monkeypatch.setenv("SERBIA_ADDRESS_DATA_DIR", str(tmp_path / "d"))
    monkeypatch.setenv("SERBIA_ADDRESS_MAX_AGE", "7")
    monkeypatch.setenv("SERBIA_ADDRESS_RELEASE_REPO", "me/serbia-address-mcp")
    monkeypatch.delenv("SERBIA_ADDRESS_DB", raising=False)
    s = Settings.from_env()
    assert s.raw_dir == tmp_path / "c" / "raw"
    assert s.current_link == tmp_path / "d" / "current.sqlite"
    assert s.max_age_days == 7
    assert s.release_repo == "me/serbia-address-mcp"
    assert s.db_override is None
