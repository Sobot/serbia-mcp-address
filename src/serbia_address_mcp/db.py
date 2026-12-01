"""Read-only access to a built address database."""

from __future__ import annotations

import json
import math
import sqlite3
import threading
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path


@dataclass(frozen=True)
class StreetRow:
    rowid: int
    id: int
    name_cyr: str
    name_lat: str
    norm: str
    type_lat: str | None
    settlement_id: int
    settlement_cyr: str
    settlement_lat: str
    settlement_norm: str
    municipality_id: int
    municipality_cyr: str
    municipality_lat: str
    municipality_norm: str
    lat: float | None
    lon: float | None
    n_addresses: int
    settlement_size: int


@dataclass(frozen=True)
class AddressRow:
    id: int
    number_cyr: str
    number_lat: str
    number_norm: str
    parcel: str | None
    parcel_part: str | None
    ko_id: int | None
    ko_cyr: str | None
    ko_lat: str | None
    lat: float
    lon: float
    street: StreetRow


_STREET_SQL = """
SELECT s.rowid, s.id, s.name_cyr, s.name_lat, s.norm, s.type_lat,
       se.id, se.name_cyr, se.name_lat, se.norm,
       m.id, m.name_cyr, m.name_lat, m.norm,
       s.lat, s.lon, s.n_addresses, se.n_addresses
FROM street s
JOIN settlement se ON se.id = s.settlement_id
JOIN municipality m ON m.id = s.municipality_id
"""

_ADDRESS_SQL = """
SELECT a.id, a.number_cyr, a.number_lat, a.number_norm, a.parcel, a.parcel_part,
       a.ko_id, k.name_cyr, k.name_lat, a.lat, a.lon, a.street_rowid
FROM address a
LEFT JOIN cadastral_municipality k ON k.id = a.ko_id
"""


class AddressDB:
    """Thread-safe: each thread gets its own read-only connection."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        if not self.path.is_file():
            raise FileNotFoundError(self.path)
        self._local = threading.local()

    @property
    def con(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(
                f"file:{self.path}?mode=ro&immutable=1", uri=True, check_same_thread=False
            )
            con.execute("PRAGMA query_only=ON")
            con.execute("PRAGMA mmap_size=536870912")
            con.execute("PRAGMA cache_size=-65536")
            self._local.con = con
        return con

    @cached_property
    def meta(self) -> dict[str, str]:
        return dict(self.con.execute("SELECT key, value FROM meta"))

    @property
    def counts(self) -> dict[str, int]:
        return json.loads(self.meta.get("counts", "{}"))

    # ------------------------------------------------------------------ streets

    def street_candidates(self, fts_query: str, limit: int = 50) -> list[tuple[StreetRow, float]]:
        sql = (
            _STREET_SQL
            + " JOIN street_fts ON street_fts.rowid = s.rowid"
            + " WHERE street_fts MATCH ?"
            + " ORDER BY bm25(street_fts, 10.0, 2.0, 2.0), se.n_addresses DESC LIMIT ?"
        )
        sql = sql.replace("SELECT s.rowid", "SELECT bm25(street_fts, 10.0, 2.0, 2.0), s.rowid", 1)
        try:
            rows = self.con.execute(sql, (fts_query, limit)).fetchall()
        except sqlite3.OperationalError:
            return []  # malformed FTS query from odd input: no candidates
        return [(StreetRow(*r[1:]), r[0]) for r in rows]

    def street_by_rowid(self, rowid: int) -> StreetRow | None:
        row = self.con.execute(_STREET_SQL + " WHERE s.rowid = ?", (rowid,)).fetchone()
        return StreetRow(*row) if row else None

    def street_by_id(self, street_id: int) -> StreetRow | None:
        row = self.con.execute(_STREET_SQL + " WHERE s.id = ?", (street_id,)).fetchone()
        return StreetRow(*row) if row else None

    # ------------------------------------------------------------------ addresses

    def _address(self, row: tuple, street: StreetRow | None = None) -> AddressRow:
        street = street or self.street_by_rowid(row[11])
        assert street is not None
        return AddressRow(*row[:11], street=street)

    def address_by_id(self, address_id: int) -> AddressRow | None:
        row = self.con.execute(_ADDRESS_SQL + " WHERE a.id = ?", (address_id,)).fetchone()
        return self._address(row) if row else None

    def address_on_street(self, street: StreetRow, number_norm: str) -> AddressRow | None:
        row = self.con.execute(
            _ADDRESS_SQL + " WHERE a.street_rowid = ? AND a.number_norm = ? LIMIT 1",
            (street.rowid, number_norm),
        ).fetchone()
        return self._address(row, street) if row else None

    def nearest(self, lat: float, lon: float, limit: int = 5) -> list[tuple[AddressRow, float]]:
        """Addresses nearest to a point, with distance in metres."""
        span = 0.002  # degrees latitude, about 220 m
        rows: list[tuple] = []
        while span <= 0.2:
            dlon = span / max(math.cos(math.radians(lat)), 0.1)
            rows = self.con.execute(
                _ADDRESS_SQL + " WHERE a.lat BETWEEN ? AND ? AND a.lon BETWEEN ? AND ?",
                (lat - span, lat + span, lon - dlon, lon + dlon),
            ).fetchall()
            if len(rows) >= limit:
                break
            span *= 2
        scored = sorted(((haversine_m(lat, lon, r[9], r[10]), r) for r in rows), key=lambda x: x[0])
        return [(self._address(r), d) for d, r in scored[:limit]]

    # ------------------------------------------------------------------ places

    def municipalities(self, prefix_norm: str = "", limit: int = 100) -> list[str]:
        rows = self.con.execute(
            "SELECT name_lat FROM municipality WHERE norm LIKE ? ORDER BY norm LIMIT ?",
            (prefix_norm + "%", limit),
        )
        return [r[0] for r in rows]


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))
