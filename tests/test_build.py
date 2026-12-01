from __future__ import annotations

import csv
import dataclasses
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from serbia_address_mcp.build import build
from serbia_address_mcp.cache import resolve_db
from serbia_address_mcp.config import Settings
from serbia_address_mcp.fetch import seed

from .conftest import FIXTURES


def _q(db: Path, sql: str, *args):
    con = sqlite3.connect(db)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def test_every_fixture_row_is_loaded(fixture_db: Path):
    with (FIXTURES / "kucni_broj.csv").open(encoding="utf-8") as fh:
        n_addresses = sum(1 for _ in csv.DictReader(fh))
    with (FIXTURES / "ulica.csv").open(encoding="utf-8") as fh:
        n_streets = sum(1 for _ in csv.DictReader(fh))
    counts = json.loads(_q(fixture_db, "SELECT value FROM meta WHERE key='counts'")[0][0])
    assert counts["address"] == n_addresses
    assert counts["street"] == n_streets
    assert counts["skipped_rows"] == 0


def test_meta_records_provenance(fixture_db: Path):
    meta = dict(_q(fixture_db, "SELECT key, value FROM meta"))
    assert meta["import_date"] == "2026-11-28"
    assert meta["schema_version"] == "1"
    assert meta["origin"].startswith("local:")
    assert len(meta["source_sha256"]) == 64


def test_names_are_normalised(fixture_db: Path):
    rows = _q(fixture_db, "SELECT name_lat, norm FROM street WHERE norm = 'kralja petra'")
    assert rows and rows[0][0] == "KRALjA PETRA"
    assert _q(fixture_db, "SELECT count(*) FROM street WHERE norm = 'djurdjevdanska'")[0][0] == 1


def test_house_numbers_are_normalised(fixture_db: Path):
    rows = _q(fixture_db, "SELECT number_cyr, number_norm FROM address WHERE number_cyr = '1Ђ'")
    assert set(rows) == {("1Ђ", "1dj")}
    rows = _q(fixture_db, "SELECT number_norm FROM address WHERE number_cyr = '5А'")
    assert ("5a",) in rows


def test_coordinates_are_wgs84_and_on_the_street(fixture_db: Path):
    """CRS check: Kneza Mihaila 5 in Stari grad lies on Knez Mihailova street in Belgrade."""
    rows = _q(
        fixture_db,
        "SELECT a.lat, a.lon FROM address a JOIN street s ON s.rowid = a.street_rowid "
        "JOIN settlement se ON se.id = a.settlement_id "
        "WHERE s.norm = 'kneza mihaila' AND se.norm = 'beograd stari grad' AND a.number_norm='5'",
    )
    lat, lon = rows[0]
    # Knez Mihailova runs from Terazije (44.8137, 20.4605) to Kalemegdan (44.8195, 20.4535)
    assert 44.8130 < lat < 44.8200
    assert 20.4530 < lon < 20.4610


def test_all_points_are_in_serbia(fixture_db: Path):
    lo_lat, hi_lat, lo_lon, hi_lon = _q(
        fixture_db, "SELECT min(lat), max(lat), min(lon), max(lon) FROM address"
    )[0]
    assert 41.8 < lo_lat <= hi_lat < 46.2
    assert 18.8 < lo_lon <= hi_lon < 23.1


def test_streets_have_a_display_point(fixture_db: Path):
    assert _q(fixture_db, "SELECT count(*) FROM street WHERE lat IS NULL")[0][0] == 0


def test_fts_index_holds_folded_names(fixture_db: Path):
    rows = _q(
        fixture_db,
        "SELECT street, settlement FROM street_fts WHERE street_fts MATCH 'street : djurdjev*'",
    )
    assert rows == [("djurdjevdanska", "sopot")]


def test_city_parts_share_a_ranking_size(fixture_db: Path):
    sizes = _q(
        fixture_db, "SELECT DISTINCT n_addresses FROM settlement WHERE norm LIKE 'beograd %'"
    )
    assert len(sizes) == 1  # Beograd (Stari grad), (Zemun), ... all rank as Beograd


def test_build_is_skipped_for_a_known_key(tmp_path: Path, fixture_snapshot_dir: Path):
    s = Settings(cache_dir=tmp_path / "c", data_dir=tmp_path / "d")
    snap = seed(s, fixture_snapshot_dir, now=datetime(2026, 11, 28, tzinfo=UTC))
    first = build(s, snap)
    again = build(s, snap)
    assert first.built and not again.built
    assert again.path == first.path
    assert again.counts == first.counts
    assert resolve_db(s) == first.path.resolve()
    forced = build(s, snap, force=True)
    assert forced.built
    assert not list(s.db_dir.glob("*.tmp"))


def test_version_bump_changes_the_key(tmp_path: Path, fixture_snapshot_dir: Path, monkeypatch):
    from serbia_address_mcp import cache

    s = Settings(cache_dir=tmp_path / "c", data_dir=tmp_path / "d")
    snap = seed(s, fixture_snapshot_dir, now=datetime(2026, 11, 28, tzinfo=UTC))
    first = build(s, snap)
    monkeypatch.setattr(cache, "NORMALIZER_VERSION", 99)
    monkeypatch.setattr(
        cache, "db_path_for", lambda st, sha: st.db_dir / f"{cache.db_key(sha, 1, 99)}.sqlite"
    )
    from serbia_address_mcp import build as build_mod

    monkeypatch.setattr(build_mod, "db_path_for", cache.db_path_for)
    second = build_mod.build(dataclasses.replace(s), snap)
    assert second.built
    assert second.path != first.path
    assert second.path.name.endswith("-n99.sqlite")
