"""Build a small database from tests/fixtures (19 real streets) for CI and local demos.

uv run python scripts/fixture_db.py build/addresses.sqlite
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from serbia_address_mcp.build import build
from serbia_address_mcp.config import Settings
from serbia_address_mcp.fetch import seed

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "build/addresses.sqlite")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        zips = root / "zips"
        zips.mkdir()
        for export, name in (("kucni_br_csv", "kucni_broj.csv"), ("ulica_csv", "ulica.csv")):
            with zipfile.ZipFile(zips / f"{export}.zip", "w") as zf:
                zf.write(FIXTURES / name, name)
        settings = Settings(cache_dir=root / "cache", data_dir=root / "data")
        snapshot = seed(settings, zips, now=datetime.now(UTC))
        result = build(settings, snapshot)
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(result.path, out)
    print(f"{out} ({result.counts['address']} addresses)")


if __name__ == "__main__":
    main()
