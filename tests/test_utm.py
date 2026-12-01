from __future__ import annotations

import math
import random

import pytest

from serbia_address_mcp.utm import mean_vertex, parse_point, utm_to_latlon


def test_known_point():
    # RGZ point of Kosmajski put 171, Koraćica (first row of kucni_broj.csv)
    lat, lon = utm_to_latlon(468669.43, 4921492.84)
    assert lat == pytest.approx(44.446058, abs=1e-6)
    assert lon == pytest.approx(20.606257, abs=1e-6)


def test_matches_pyproj_to_the_millimetre():
    pyproj = pytest.importorskip("pyproj")
    to_wgs84 = pyproj.Transformer.from_crs(32634, 4326, always_xy=True)
    rnd = random.Random(7)
    for _ in range(2000):
        e, n = rnd.uniform(333_000, 660_000), rnd.uniform(4_680_000, 5_110_000)
        lon_ref, lat_ref = to_wgs84.transform(e, n)
        lat, lon = utm_to_latlon(e, n)
        dy = (lat - lat_ref) * 111_320
        dx = (lon - lon_ref) * 111_320 * math.cos(math.radians(lat_ref))
        assert math.hypot(dx, dy) < 0.005


def test_parse_point():
    assert parse_point("POINT(468669.43 4921492.84)") == (468669.43, 4921492.84)
    assert parse_point("POINT EMPTY") is None
    assert parse_point("") is None


def test_mean_vertex():
    assert mean_vertex("LINESTRING(0 0,2 2)") == (1.0, 1.0)
    assert mean_vertex("MULTILINESTRING((0 0,2 0),(4 0,6 0))") == (3.0, 0.0)
    assert mean_vertex("") is None
