"""Extract a small, real subset of the address register into tests/fixtures/.

    uv run python scripts/make_fixtures.py [SNAPSHOT_DIR]

Picks the streets the golden tests need (Belgrade, Novi Sad, Niš, villages, letter suffixes,
look-alike names in other towns), keeps up to 40 addresses per street plus every house number
the tests ask for, and shortens street geometry to a few vertices.
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

from serbia_address_mcp.cache import latest_snapshot
from serbia_address_mcp.config import Settings
from serbia_address_mcp.normalize import norm_house_number, norm_name

OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures"

# (street norm, settlement norm prefix)
WANTED = [
    ("kneza mihaila", "beograd stari grad"),
    ("kneza mihaila", "slanci"),
    ("kneza mihaila", "kragujevac"),
    ("knez mihailova", "subotica"),
    ("knez mihailova", "kraljevo"),
    ("kralja petra", "beograd stari grad"),
    ("kralja urosa prvog", "beograd zemun"),
    ("terazije", "beograd stari grad"),
    ("terazije", "uzice"),
    ("nemanjina", "beograd savski venac"),
    ("nemanjina", "kragujevac"),
    ("bulevar kralja aleksandra", "beograd palilula"),
    ("obrenoviceva", "nis"),
    ("djurdjevdanska", "sopot"),
    ("zmaj jovina", "novi sad"),
    ("kosmajski put", "koracica"),
    ("27 marta", "subotica"),
    ("jurija gagarina", "beograd novi beograd"),
    ("lenjinova", "elemir"),  # has '1Đ'-style house numbers
]
KEEP_NUMBERS = {"1", "1dj", "3", "4", "5", "5a", "10", "14", "20", "73", "171"}
PER_STREET = 40


def main() -> None:
    settings = Settings.from_env()
    snap = latest_snapshot(settings)
    if len(sys.argv) > 1:
        from serbia_address_mcp.cache import Manifest, Snapshot

        path = Path(sys.argv[1])
        snap = Snapshot(path, Manifest.from_json((path / "manifest.json").read_text()))
    if snap is None:
        sys.exit("no snapshot")
    csv.field_size_limit(sys.maxsize)

    wanted = set(WANTED)
    street_ids: set[str] = set()
    OUT.mkdir(parents=True, exist_ok=True)

    with snap.csv_path("ulica_csv").open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = []
        for row in reader:
            key = norm_name(row["ulica_ime"])
            place = norm_name(row["naselje_ime"])
            if any(key == s and place.startswith(p) for s, p in wanted):
                street_ids.add(row["ulica_maticni_broj"])
                row["wkt"] = _short_line(row["wkt"])
                rows.append(row)
        _write(OUT / "ulica.csv", reader.fieldnames or [], rows)

    per_street: dict[str, int] = {}
    with snap.csv_path("kucni_br_csv").open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = []
        for row in reader:
            sid = row["ulica_maticni_broj"]
            number = norm_house_number(row["kucni_broj"])
            if sid not in street_ids:
                continue
            n = per_street.get(sid, 0)
            if n < PER_STREET or number in KEEP_NUMBERS:
                per_street[sid] = n + 1
                rows.append(row)
        _write(OUT / "kucni_broj.csv", reader.fieldnames or [], rows)
    print(f"{len(street_ids)} streets, {len(rows)} addresses -> {OUT}")


def _short_line(wkt: str) -> str:
    start = wkt.find("(")
    pairs = wkt[start:].replace("(", " ").replace(")", " ").split(",")[:4]
    coords = ",".join(" ".join(p.split()[:2]) for p in pairs if len(p.split()) >= 2)
    return f"LINESTRING({coords})"


def _write(path: Path, fields: list[str], rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
