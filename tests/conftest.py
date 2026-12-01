from __future__ import annotations

import io
import json
import zipfile
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from serbia_address_mcp.config import DATASET_API_URL, Settings

EXPORT_BASE = "https://download.geosrbija.rs/download-api/opendata-proxy/export"
KB_URL = (
    f"{EXPORT_BASE}?category=ar&layer=kucni_broj_ar&geometry=true&fileName=kucni_br_csv&format=csv"
)
UL_URL = f"{EXPORT_BASE}?category=ar&layer=ulica_ar&geometry=true&fileName=ulica_csv&format=csv"
KB_GPKG_URL = f"{EXPORT_BASE}?category=ar&layer=kucni_broj_ar&fileName=kucni_br_gpkg&format=gpkg"

KB_CSV = "kucni_broj_id,kucni_broj,ulica_ime\n1,5А,КНЕЗ МИХАИЛОВА\n"
UL_CSV = "streetid,ulica_maticni_broj,ulica_ime\n7,704415053501,КНЕЗ МИХАИЛОВА\n"


def make_zip(members: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in members.items():
            zf.writestr(name, text)
    return buf.getvalue()


def dataset_json(resources: list[dict] | None = None) -> dict:
    if resources is None:
        resources = [
            {"id": "a", "format": "csv", "title": "kućni brojevi", "url": KB_URL},
            {"id": "b", "format": "gpkg", "title": "kućni brojevi gpkg", "url": KB_GPKG_URL},
            {"id": "c", "format": "csv", "title": "ulice", "url": UL_URL},
        ]
    return {
        "title": "Адресни регистар",
        "last_update": "2026-10-22T11:55:12.560000+00:00",
        "resources": resources,
    }


class FakeServer:
    """A MockTransport handler that serves the dataset API and the two export zips."""

    def __init__(self) -> None:
        self.calls: Counter[str] = Counter()
        self.kb_csv = KB_CSV
        self.ul_csv = UL_CSV
        self.dataset = dataset_json()
        self.fail_url: str | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.calls[url] += 1
        if url == self.fail_url:
            return httpx.Response(500)
        if url == DATASET_API_URL:
            return httpx.Response(200, json=self.dataset)
        if "fileName=kucni_br_csv" in url:
            return httpx.Response(200, content=make_zip({"kucni_broj.csv": self.kb_csv}))
        if "fileName=ulica_csv" in url:
            return httpx.Response(200, content=make_zip({"ulica.csv": self.ul_csv}))
        return httpx.Response(404)

    @property
    def downloads(self) -> int:
        return sum(n for url, n in self.calls.items() if url != DATASET_API_URL)

    def client(self) -> httpx.Client:
        from serbia_address_mcp.fetch import make_client

        return make_client(httpx.MockTransport(self))


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(cache_dir=tmp_path / "cache", data_dir=tmp_path / "data")


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


@pytest.fixture
def write_json() -> Callable[[Path, object], None]:
    def _write(path: Path, data: object) -> None:
        path.write_text(json.dumps(data), "utf-8")

    return _write


# --------------------------------------------------------------------------- fixture database

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def fixture_snapshot_dir(tmp_path_factory) -> Path:
    """Zips of the real-data fixture CSVs, as a seedable directory."""
    import zipfile

    src = tmp_path_factory.mktemp("fixture-zips")
    for export, csv_name in (("kucni_br_csv", "kucni_broj.csv"), ("ulica_csv", "ulica.csv")):
        with zipfile.ZipFile(src / f"{export}.zip", "w") as zf:
            zf.write(FIXTURES / csv_name, csv_name)
    return src


@pytest.fixture(scope="session")
def fixture_db(tmp_path_factory, fixture_snapshot_dir) -> Path:
    """A database built from tests/fixtures (19 real streets, ~600 addresses)."""
    from datetime import UTC, datetime

    from serbia_address_mcp.build import build
    from serbia_address_mcp.fetch import seed

    root = tmp_path_factory.mktemp("fixture-db")
    s = Settings(cache_dir=root / "cache", data_dir=root / "data")
    snap = seed(s, fixture_snapshot_dir, now=datetime(2026, 11, 28, 19, 15, tzinfo=UTC))
    return build(s, snap).path
