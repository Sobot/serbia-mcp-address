"""Checks against the complete database. Run with:  uv run pytest -m full

Uses SERBIA_ADDRESS_DB, else the local `current` database. The data workflow runs this before
publishing a release.
"""

from __future__ import annotations

import random
import statistics
import time

import pytest

from serbia_address_mcp.cache import resolve_db
from serbia_address_mcp.config import Settings
from serbia_address_mcp.db import AddressDB
from serbia_address_mcp.search import AddressSearch

pytestmark = pytest.mark.full


@pytest.fixture(scope="module")
def search() -> AddressSearch:
    path = resolve_db(Settings.from_env())
    if path is None:
        pytest.skip("no full database")
    return AddressSearch(AddressDB(path))


def test_row_counts_look_like_serbia(search):
    counts = search.db.counts
    assert counts["address"] > 2_000_000
    assert counts["street"] > 80_000
    assert counts["municipality"] >= 160
    assert counts["skipped_rows"] < 1000


@pytest.mark.parametrize(
    ("query", "street", "settlement"),
    [
        ("knez mihailova 5 bg", "Kneza Mihaila", "Stari Grad"),
        ("Кнез Михаилова 5, Београд", "Kneza Mihaila", "Stari Grad"),
        ("Terazije 3", "Terazije", "Beograd"),
        ("Bulevar oslobodjenja 1, Novi Sad", "Bulevar Oslobođenja", "Novi Sad"),
        ("Obrenovićeva 1, Niš", "Obrenovićeva", "Niš"),
        ("kralja petra prvog 1 beograd", "Kralja Petra", "Stari Grad"),
        ("nemanjina 4", "Nemanjina", "Beograd"),
    ],
)
def test_golden_full(search, query, street, settlement):
    best = search.lookup(query)["results"][0]
    assert best["street"] == street
    assert settlement in best["settlement"]


def test_crs_knez_mihailova(search):
    best = search.lookup("Kneza Mihaila 5, Beograd")["results"][0]
    assert 44.8130 < best["lat"] < 44.8200
    assert 20.4530 < best["lon"] < 20.4610


def test_latency_p95_under_300ms(search):
    """1,000 queries built from random registered addresses, in mixed forms."""
    rows = search.db.con.execute(
        "SELECT s.name_lat, s.name_cyr, a.number_lat, se.name_lat FROM address a"
        " JOIN street s ON s.rowid = a.street_rowid JOIN settlement se ON se.id = a.settlement_id"
        " ORDER BY random() LIMIT 1000"
    ).fetchall()
    rnd = random.Random(1)
    timings, found = [], 0
    for name_lat, name_cyr, number, place in rows:
        town = place.split(" (")[0]
        q = rnd.choice(
            [f"{name_lat} {number}, {town}", f"{name_cyr} {number}", f"{name_lat.lower()} {number}"]
        )
        t = time.perf_counter()
        env = search.lookup(q, limit=5)
        timings.append((time.perf_counter() - t) * 1000)
        found += bool(env["results"])
    p95 = statistics.quantiles(timings, n=20)[18]
    print(f"p50 {statistics.median(timings):.1f} ms, p95 {p95:.1f} ms, found {found}/{len(rows)}")
    assert p95 < 300
    assert found / len(rows) > 0.95
