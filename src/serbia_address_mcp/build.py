"""Build the read-only SQLite database from a raw snapshot.

    municipality, settlement, cadastral_municipality   dimension tables (Cyrillic, Latin, norm)
    street        one row per ulica_maticni_broj, with a display point
    address       one row per kucni_broj_id, joined to its street
    street_fts    FTS5 over the folded street / settlement / municipality names
    meta          provenance and versions

Full-text search covers only the ~96k streets; the house number is then an exact lookup on
address(street_rowid, number_norm). The database is written to a temp file and renamed, so a
crash never leaves a half-built database behind the `current` link.
"""

from __future__ import annotations

import csv
import json
import sqlite3
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from . import __version__
from .cache import Snapshot, db_path_for, set_current
from .config import NORMALIZER_VERSION, SCHEMA_VERSION, Settings
from .normalize import norm_house_number, norm_name, to_latin
from .utm import mean_vertex, parse_point, utm_to_latlon

Progress = Callable[[str], None]

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE municipality (
    id INTEGER PRIMARY KEY,           -- opstina_maticni_broj
    name_cyr TEXT NOT NULL,
    name_lat TEXT NOT NULL,
    norm TEXT NOT NULL
);
CREATE TABLE settlement (
    id INTEGER PRIMARY KEY,           -- naselje_maticni_broj
    municipality_id INTEGER NOT NULL,
    name_cyr TEXT NOT NULL,
    name_lat TEXT NOT NULL,
    norm TEXT NOT NULL,
    n_addresses INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE cadastral_municipality (
    id INTEGER PRIMARY KEY,           -- ko_maticni_broj
    name_cyr TEXT NOT NULL,
    name_lat TEXT NOT NULL,
    norm TEXT NOT NULL
);
CREATE TABLE street (
    rowid INTEGER PRIMARY KEY,
    id INTEGER NOT NULL UNIQUE,       -- ulica_maticni_broj (12 digits)
    settlement_id INTEGER NOT NULL,
    municipality_id INTEGER NOT NULL,
    type_lat TEXT,                    -- ULICA, ZASEOK, NASELJENO MESTO, TRG
    name_cyr TEXT NOT NULL,
    name_lat TEXT NOT NULL,
    norm TEXT NOT NULL,
    lat REAL,
    lon REAL,
    n_addresses INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE address (
    id INTEGER PRIMARY KEY,           -- kucni_broj_id
    street_rowid INTEGER NOT NULL,
    number_cyr TEXT NOT NULL,
    number_lat TEXT NOT NULL,
    number_norm TEXT NOT NULL,
    settlement_id INTEGER NOT NULL,
    ko_id INTEGER,
    parcel TEXT,
    parcel_part TEXT,
    lat REAL NOT NULL,
    lon REAL NOT NULL
);
CREATE VIRTUAL TABLE street_fts USING fts5(
    street, settlement, municipality,
    tokenize = 'unicode61 remove_diacritics 2',
    prefix = '1 2 3'
);
"""

INDEXES = """
CREATE INDEX address_street_number ON address (street_rowid, number_norm);
CREATE INDEX address_lat ON address (lat);
CREATE INDEX street_settlement ON street (settlement_id);
CREATE INDEX settlement_norm ON settlement (norm);
CREATE INDEX municipality_norm ON municipality (norm);
"""

_BATCH = 20_000


@dataclass(frozen=True)
class BuildResult:
    path: Path
    built: bool
    """False when a database with the same key already existed."""
    counts: dict[str, int]


def _rows(path: Path) -> Iterator[dict[str, str]]:
    csv.field_size_limit(sys.maxsize)  # street geometries reach hundreds of KB
    with path.open(encoding="utf-8-sig", newline="") as fh:
        yield from csv.DictReader(fh)


def _int(value: str) -> int | None:
    value = (value or "").strip()
    return int(value) if value.isdigit() else None


def _latlon(easting: float, northing: float) -> tuple[float, float]:
    lat, lon = utm_to_latlon(easting, northing)
    return round(lat, 6), round(lon, 6)


class _Dims:
    """Collects dimension rows once per id."""

    def __init__(self) -> None:
        self.municipality: dict[int, tuple] = {}
        self.settlement: dict[int, tuple] = {}
        self.ko: dict[int, tuple] = {}

    def add_place(self, row: dict[str, str]) -> tuple[int, int] | None:
        mid, sid = _int(row["opstina_maticni_broj"]), _int(row["naselje_maticni_broj"])
        if mid is None or sid is None:
            return None
        if mid not in self.municipality:
            name = row["opstina_ime"]
            self.municipality[mid] = (mid, name, row["opstina_ime_lat"], norm_name(name))
        if sid not in self.settlement:
            name = row["naselje_ime"]
            self.settlement[sid] = (sid, mid, name, row["naselje_ime_lat"], norm_name(name))
        return mid, sid

    def add_ko(self, row: dict[str, str]) -> int | None:
        kid = _int(row.get("ko_maticni_broj", ""))
        if kid is not None and kid not in self.ko:
            name = row["kat_opstina_ime"]
            self.ko[kid] = (kid, name, row["kat_opstina_ime_lat"], norm_name(name))
        return kid


def build_database(snapshot: Snapshot, target: Path, progress: Progress | None = None) -> dict:
    """Write a complete database to `target` (overwritten). Returns row counts."""
    say = progress or (lambda _msg: None)
    target.unlink(missing_ok=True)
    con = sqlite3.connect(target)
    try:
        con.executescript(
            "PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA temp_store=MEMORY;"
            "PRAGMA cache_size=-262144; PRAGMA page_size=4096;"
        )
        con.executescript(SCHEMA)
        dims = _Dims()

        # ---- streets
        say("streets")
        street_rowid: dict[int, int] = {}
        fallback_point: dict[int, tuple[float, float]] = {}
        batch: list[tuple] = []
        for row in _rows(snapshot.csv_path("ulica_csv")):
            sid = _int(row["ulica_maticni_broj"])
            place = dims.add_place(row)
            if sid is None or place is None or sid in street_rowid:
                continue
            rowid = len(street_rowid) + 1
            street_rowid[sid] = rowid
            name = row["ulica_ime"]
            batch.append(
                (rowid, sid, place[1], place[0], to_latin(row.get("tip_lat", "")).upper(),
                 name, row["ulica_ime_lat"], norm_name(name))
            )  # fmt: skip
            if point := mean_vertex(row.get("wkt", "")):
                fallback_point[rowid] = point
            if len(batch) >= _BATCH:
                _insert_streets(con, batch)
        _insert_streets(con, batch)

        # ---- addresses
        say("addresses")
        sums: dict[int, list[float]] = {}
        skipped = loaded = 0
        batch = []
        for row in _rows(snapshot.csv_path("kucni_br_csv")):
            aid = _int(row["kucni_broj_id"])
            point = parse_point(row.get("wkt", ""))
            place = dims.add_place(row)
            sid = _int(row["ulica_maticni_broj"])
            if aid is None or point is None or place is None or sid is None:
                skipped += 1
                continue
            rowid = street_rowid.get(sid)
            if rowid is None:  # street missing from ulica.csv: derive it from the address
                rowid = street_rowid[sid] = len(street_rowid) + 1
                name = row["ulica_ime"]
                _insert_streets(
                    con,
                    [(rowid, sid, place[1], place[0], None, name, row["ulica_ime_lat"],
                      norm_name(name))],
                )  # fmt: skip
            lat, lon = _latlon(*point)
            acc = sums.setdefault(rowid, [0.0, 0.0, 0])
            acc[0] += lat
            acc[1] += lon
            acc[2] += 1
            number = row["kucni_broj"]
            batch.append(
                (aid, rowid, number, row["kucni_broj_lat"], norm_house_number(number), place[1],
                 dims.add_ko(row), row.get("broj_parcele") or None,
                 row.get("broj_dela_parcele") or None, lat, lon)
            )  # fmt: skip
            if len(batch) >= _BATCH:
                con.executemany(
                    "INSERT OR IGNORE INTO address VALUES (?,?,?,?,?,?,?,?,?,?,?)", batch
                )
                batch.clear()
                loaded += _BATCH
                if loaded % 500_000 == 0:
                    say(f"addresses: {loaded:,}")
        con.executemany("INSERT OR IGNORE INTO address VALUES (?,?,?,?,?,?,?,?,?,?,?)", batch)

        # ---- street points: mean of its addresses, else mean of its line's vertices
        say("street points")
        updates = [
            (round(a[0] / a[2], 6), round(a[1] / a[2], 6), int(a[2]), rowid)
            for rowid, a in sums.items()
        ]
        updates += [
            (*_latlon(*xy), 0, rowid) for rowid, xy in fallback_point.items() if rowid not in sums
        ]
        con.executemany("UPDATE street SET lat=?, lon=?, n_addresses=? WHERE rowid=?", updates)

        # ---- dimensions
        con.executemany("INSERT INTO municipality VALUES (?,?,?,?)", dims.municipality.values())
        con.executemany("INSERT INTO settlement VALUES (?,?,?,?,?,0)", dims.settlement.values())
        # Ranking size: addresses in all settlements sharing the base name, so the
        # per-municipality parts of a city ("BEOGRAD (STARI GRAD)", "BEOGRAD (VRAČAR)") count
        # as one city when a query gives no place.
        per_settlement = dict(
            con.execute("SELECT settlement_id, count(*) FROM address GROUP BY settlement_id")
        )
        base_of = {sid: norm_name(row[2].split("(")[0]) for sid, row in dims.settlement.items()}
        base_size: dict[str, int] = {}
        for sid, base in base_of.items():
            base_size[base] = base_size.get(base, 0) + per_settlement.get(sid, 0)
        con.executemany(
            "UPDATE settlement SET n_addresses = ? WHERE id = ?",
            [(base_size[base], sid) for sid, base in base_of.items()],
        )
        con.executemany("INSERT INTO cadastral_municipality VALUES (?,?,?,?)", dims.ko.values())

        # ---- full-text index over folded names
        say("full-text index")
        con.execute(
            """
            INSERT INTO street_fts (rowid, street, settlement, municipality)
            SELECT s.rowid, s.norm, se.norm, m.norm
            FROM street s
            JOIN settlement se ON se.id = s.settlement_id
            JOIN municipality m ON m.id = s.municipality_id
            """
        )
        con.execute("INSERT INTO street_fts (street_fts) VALUES ('optimize')")

        say("indexes")
        con.executescript(INDEXES)
        counts = {
            table: con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("address", "street", "settlement", "municipality",
                          "cadastral_municipality")
        }  # fmt: skip
        counts["skipped_rows"] = skipped
        m = snapshot.manifest
        meta = {
            "source_sha256": m.source_sha256,
            "downloaded_at": m.downloaded_at,
            "import_date": m.downloaded.date().isoformat(),
            "dataset_last_update": m.dataset_last_update or "",
            "origin": m.origin,
            "schema_version": str(SCHEMA_VERSION),
            "normalizer_version": str(NORMALIZER_VERSION),
            "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "built_by": f"serbia-address-mcp {__version__}",
            "counts": json.dumps(counts),
            "crs_source": "EPSG:32634 (UTM 34N), converted to WGS84",
        }  # fmt: skip
        con.executemany("INSERT INTO meta VALUES (?, ?)", meta.items())
        con.commit()
        say("analyze + vacuum")
        con.execute("ANALYZE")
        con.commit()
        con.execute("VACUUM")
    finally:
        con.close()
    return counts


def _insert_streets(con: sqlite3.Connection, batch: list[tuple]) -> None:
    con.executemany(
        "INSERT INTO street (rowid, id, settlement_id, municipality_id, type_lat, name_cyr,"
        " name_lat, norm) VALUES (?,?,?,?,?,?,?,?)",
        batch,
    )
    batch.clear()


def build(
    settings: Settings,
    snapshot: Snapshot,
    *,
    force: bool = False,
    progress: Progress | None = None,
) -> BuildResult:
    """Build the database for this snapshot unless one with the same key exists."""
    final = db_path_for(settings, snapshot.manifest.source_sha256)
    if final.is_file() and not force:
        set_current(settings, final)
        return BuildResult(final, built=False, counts=read_counts(final))
    final.parent.mkdir(parents=True, exist_ok=True)
    tmp = final.with_name(final.name + ".tmp")
    try:
        counts = build_database(snapshot, tmp, progress)
        tmp.replace(final)
    finally:
        tmp.unlink(missing_ok=True)
    set_current(settings, final)
    return BuildResult(final, built=True, counts=counts)


def read_counts(path: Path) -> dict[str, int]:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT value FROM meta WHERE key='counts'").fetchone()
        return json.loads(row[0]) if row else {}
    finally:
        con.close()
