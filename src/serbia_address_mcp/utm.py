"""UTM (WGS84 / ETRS89, northern hemisphere) to latitude/longitude, without pyproj.

The RGZ address register gives projected metres that match UTM zone 34N (EPSG:32634;
Serbia's SRB_ETRS89 / UTM 34N differs from it by well under a metre). This is the Krüger
series to third order in n, accurate to a few millimetres inside the zone.
"""

from __future__ import annotations

import math

_A = 6378137.0
_F = 1 / 298.257223563
_K0 = 0.9996
_E0 = 500000.0

_N = _F / (2 - _F)
_AA = _A / (1 + _N) * (1 + _N**2 / 4 + _N**4 / 64)
_BETA = (
    _N / 2 - 2 * _N**2 / 3 + 37 * _N**3 / 96,
    _N**2 / 48 + _N**3 / 15,
    17 * _N**3 / 480,
)
_DELTA = (
    2 * _N - 2 * _N**2 / 3 - 2 * _N**3,
    7 * _N**2 / 3 - 8 * _N**3 / 5,
    56 * _N**3 / 15,
)

SERBIA_ZONE = 34


def utm_to_latlon(easting: float, northing: float, zone: int = SERBIA_ZONE) -> tuple[float, float]:
    """(lat, lon) in decimal degrees for a northern-hemisphere UTM coordinate."""
    xi = northing / (_K0 * _AA)
    eta = (easting - _E0) / (_K0 * _AA)
    xi_p, eta_p = xi, eta
    for j, beta in enumerate(_BETA, start=1):
        xi_p -= beta * math.sin(2 * j * xi) * math.cosh(2 * j * eta)
        eta_p -= beta * math.cos(2 * j * xi) * math.sinh(2 * j * eta)
    chi = math.asin(math.sin(xi_p) / math.cosh(eta_p))
    lat = chi + sum(d * math.sin(2 * j * chi) for j, d in enumerate(_DELTA, start=1))
    lon0 = math.radians(zone * 6 - 183)
    lon = lon0 + math.atan2(math.sinh(eta_p), math.cos(xi_p))
    return math.degrees(lat), math.degrees(lon)


def parse_point(wkt: str) -> tuple[float, float] | None:
    """'POINT(468669.43 4921492.84)' -> (468669.43, 4921492.84)."""
    start, end = wkt.find("("), wkt.rfind(")")
    if start < 0 or end < start:
        return None
    parts = wkt[start + 1 : end].split()
    if len(parts) < 2:
        return None
    try:
        return float(parts[0]), float(parts[1])
    except ValueError:
        return None


def mean_vertex(wkt: str) -> tuple[float, float] | None:
    """Mean of all vertices of a (MULTI)LINESTRING: a cheap point to show a street."""
    start = wkt.find("(")
    if start < 0:
        return None
    sx = sy = 0.0
    n = 0
    for pair in wkt[start:].replace("(", " ").replace(")", " ").split(","):
        parts = pair.split()
        if len(parts) >= 2:
            try:
                sx += float(parts[0])
                sy += float(parts[1])
                n += 1
            except ValueError:
                continue
    return (sx / n, sy / n) if n else None
