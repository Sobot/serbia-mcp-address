from __future__ import annotations

import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from serbia_address_mcp.cache import MANIFEST, list_snapshots
from serbia_address_mcp.fetch import (
    FetchError,
    download,
    export_name,
    extract,
    fetch,
    list_resources,
    seed,
)

from .conftest import KB_CSV, KB_URL, UL_URL, FakeServer, dataset_json, make_zip

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def test_export_name_from_file_name_param():
    assert export_name({"id": "x", "url": KB_URL}) == "kucni_br_csv"
    assert export_name({"id": "fallback", "url": "https://example.org/a"}) == "fallback"


def test_list_resources_keeps_csv_only(server: FakeServer):
    with server.client() as client:
        dataset, resources = list_resources(client)
    assert set(resources) == {"kucni_br_csv", "ulica_csv"}
    assert dataset["last_update"].startswith("2026-10-22")


def test_list_resources_fails_when_an_export_is_missing(server: FakeServer):
    server.dataset = dataset_json([{"id": "a", "format": "csv", "url": KB_URL}])
    with server.client() as client, pytest.raises(FetchError, match="ulica_csv"):
        list_resources(client)


def test_fetch_downloads_extracts_and_writes_manifest(settings, server: FakeServer):
    with server.client() as client:
        result = fetch(settings, client=client, now=T0)
    assert not result.reused
    snap = result.snapshot
    assert snap.path.name == "20261201T100000Z"
    assert (snap.path / MANIFEST).is_file()
    assert snap.csv_path("kucni_br_csv").read_text("utf-8") == KB_CSV
    assert snap.csv_path("ulica_csv").name == "ulica.csv"
    m = snap.manifest
    assert m.origin == "data.gov.rs"
    assert m.dataset_last_update.startswith("2026-10-22")
    assert m.exports["kucni_br_csv"].url == KB_URL
    assert len(m.source_sha256) == 64
    assert server.downloads == 2


def test_fresh_snapshot_is_reused_without_any_request(settings, server: FakeServer):
    with server.client() as client:
        first = fetch(settings, client=client, now=T0)
        server.calls.clear()
        again = fetch(settings, client=client, now=T0 + timedelta(days=29))
    assert again.reused
    assert again.snapshot.path == first.snapshot.path
    assert sum(server.calls.values()) == 0


def test_stale_snapshot_triggers_download(settings, server: FakeServer):
    with server.client() as client:
        fetch(settings, client=client, now=T0)
        result = fetch(settings, client=client, now=T0 + timedelta(days=31))
    assert not result.reused
    assert server.downloads == 4


def test_force_downloads_even_when_fresh(settings, server: FakeServer):
    with server.client() as client:
        fetch(settings, client=client, now=T0)
        result = fetch(settings, client=client, force=True, now=T0 + timedelta(hours=1))
    assert not result.reused
    assert len(list_snapshots(settings.raw_dir)) == 2


def test_same_content_gives_same_source_sha(settings, server: FakeServer):
    with server.client() as client:
        a = fetch(settings, client=client, now=T0).snapshot
        b = fetch(settings, client=client, force=True, now=T0 + timedelta(days=1)).snapshot
        server.kb_csv = KB_CSV + "2,7,КНЕЗ МИХАИЛОВА\n"
        c = fetch(settings, client=client, force=True, now=T0 + timedelta(days=2)).snapshot
    assert a.manifest.source_sha256 == b.manifest.source_sha256
    assert c.manifest.source_sha256 != a.manifest.source_sha256


def test_only_keep_raw_snapshots_are_kept(settings, server: FakeServer):
    with server.client() as client:
        for day in range(4):
            fetch(settings, client=client, force=True, now=T0 + timedelta(days=day))
    names = [s.path.name for s in list_snapshots(settings.raw_dir)]
    assert names == ["20261204T100000Z", "20261203T100000Z"]
    assert sorted(p.name for p in settings.raw_dir.iterdir()) == sorted(names)


def test_failed_download_leaves_no_snapshot(settings, server: FakeServer):
    server.fail_url = UL_URL
    with server.client() as client, pytest.raises(httpx.HTTPStatusError):
        fetch(settings, client=client, now=T0)
    assert list(settings.raw_dir.iterdir()) == []


def test_failed_refresh_keeps_previous_snapshot(settings, server: FakeServer):
    with server.client() as client:
        good = fetch(settings, client=client, now=T0).snapshot
        server.fail_url = KB_URL
        with pytest.raises(httpx.HTTPStatusError):
            fetch(settings, client=client, force=True, now=T0 + timedelta(days=40))
    assert [s.path for s in list_snapshots(settings.raw_dir)] == [good.path]


def test_download_is_atomic(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"")

    target = tmp_path / "x.zip"
    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.raises(FetchError, match="empty"),
    ):
        download(client, "https://example.org/x", target)
    assert not target.exists()
    assert not (tmp_path / "x.zip.part").exists()


def test_extract_refuses_path_traversal(tmp_path: Path):
    archive = tmp_path / "evil.zip"
    archive.write_bytes(make_zip({"../../escape.csv": "x"}))
    with pytest.raises(FetchError, match="unsafe path"):
        extract(archive, tmp_path / "out")
    assert not (tmp_path / "escape.csv").exists()


def test_seed_from_local_zips(settings, tmp_path: Path):
    src = tmp_path / "manual"
    src.mkdir()
    (src / "kucni_br_csv.zip").write_bytes(make_zip({"kucni_broj.csv": KB_CSV}))
    (src / "ulica_csv.zip").write_bytes(make_zip({"ulica.csv": "a\n1\n"}))
    snap = seed(settings, src, now=T0)
    assert snap.manifest.origin.startswith("local:")
    assert snap.manifest.exports["ulica_csv"].url is None
    assert snap.csv_path("kucni_br_csv").read_text("utf-8") == KB_CSV
    assert zipfile.is_zipfile(snap.path / "kucni_br_csv.zip")


def test_seed_requires_both_zips(settings, tmp_path: Path):
    (tmp_path / "kucni_br_csv.zip").write_bytes(make_zip({"kucni_broj.csv": KB_CSV}))
    with pytest.raises(FetchError, match=r"ulica_csv\.zip"):
        seed(settings, tmp_path)
