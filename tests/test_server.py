"""The MCP surface, through FastMCP's in-memory client."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
from fastmcp import Client

from serbia_address_mcp.schemas import ABOUT, BATCH, ENVELOPE
from serbia_address_mcp.server import MAP_URI, create_server


@pytest.fixture
async def client(fixture_db: Path):
    async with Client(create_server(fixture_db)) as c:
        yield c


async def test_tools_are_listed_with_schemas_and_map_view(client):
    tools = {t.name: t for t in await client.list_tools()}
    assert set(tools) == {"address_lookup", "address_lookup_batch", "address_reverse", "about"}
    for name in ("address_lookup", "address_lookup_batch", "address_reverse"):
        t = tools[name]
        assert t.output_schema
        assert t.meta["ui"] == {"resourceUri": MAP_URI, "visibility": ["model", "app"]}
        assert t.meta["rs.mcpsrbija/domain"] == "address"
        assert t.annotations.read_only_hint is True
    assert tools["address_lookup"].title == "Pretraga adresa"


async def test_lookup_returns_summary_and_structured_content(client):
    r = await client.call_tool("address_lookup", {"query": "knez mihailova 5 bg", "limit": 2})
    jsonschema.validate(r.structured_content, ENVELOPE)
    assert r.content[0].text == r.structured_content["summary"]
    assert "Kneza Mihaila 5" in r.content[0].text


async def test_lookup_by_address_id(client):
    first = await client.call_tool("address_lookup", {"query": "Terazije 3, Beograd"})
    aid = first.structured_content["results"][0]["address_id"]
    again = await client.call_tool("address_lookup", {"address_id": aid})
    assert again.structured_content["results"][0]["address_id"] == aid


async def test_lookup_needs_query_or_id(client):
    r = await client.call_tool("address_lookup", {}, raise_on_error=False)
    assert r.is_error


async def test_reverse(client):
    r = await client.call_tool("address_reverse", {"lat": 44.81545, "lon": 20.45939})
    jsonschema.validate(r.structured_content, ENVELOPE)
    assert r.structured_content["results"][0]["street"] == "Kneza Mihaila"


async def test_reverse_rejects_points_outside_serbia(client):
    r = await client.call_tool("address_reverse", {"lat": 48.2, "lon": 16.4}, raise_on_error=False)
    assert r.is_error


async def test_about(client):
    r = await client.call_tool("about", {})
    jsonschema.validate(r.structured_content, ABOUT)
    assert r.structured_content["domains"][0]["domain"] == "address"


async def test_batch(client):
    r = await client.call_tool(
        "address_lookup_batch",
        {"queries": ["knez mihailova 5 bg", "Terazije 3", "nepostojeca 999 xyz"]},
    )
    jsonschema.validate(r.structured_content, BATCH)
    assert r.structured_content["matched"] == 2
    assert r.structured_content["items"][2]["result"] is None


async def test_batch_as_background_task(client):
    from fastmcp_tasks import call_tool_task

    task = await call_tool_task(client, "address_lookup_batch", {"queries": ["Terazije 3"]})
    result = await task.result()
    assert result.structured_content["matched"] == 1


async def test_map_view_is_an_mcp_app(client):
    listed = {str(r.uri): r for r in await client.list_resources()}
    ui = listed[MAP_URI]
    assert ui.mime_type == "text/html;profile=mcp-app"
    assert "https://tile.openstreetmap.org" in ui.meta["ui"]["csp"]["resourceDomains"]
    html = (await client.read_resource(MAP_URI))[0].text
    for marker in ("ui/initialize", "ui/notifications/tool-result", "tools/call", "ui/open-link"):
        assert marker in html
    assert "leaflet@1.9.4" in html and 'integrity="sha256-' in html


async def test_resource_templates(client):
    templates = {t.uri_template for t in await client.list_resource_templates()}
    assert templates == {"address://{address_id}", "street://{street_id}"}
    r = await client.call_tool("address_lookup", {"query": "Terazije 3, Beograd"})
    best = r.structured_content["results"][0]
    body = json.loads((await client.read_resource(f"address://{best['address_id']}"))[0].text)
    assert body["results"][0]["address_id"] == best["address_id"]
    body = json.loads((await client.read_resource(f"street://{best['street_id']}"))[0].text)
    assert body["results"][0]["match"] == "street_only"


async def test_prompt_and_municipality_completion(client):
    prompts = {p.name: p for p in await client.list_prompts()}
    assert "address_to_parcel" in prompts
    msg = await client.get_prompt("address_to_parcel", {"address": "Terazije 3, Beograd"})
    assert "address_lookup" in msg.messages[0].content.text
    done = await client.complete(
        {"type": "ref/prompt", "name": "address_to_parcel"},
        {"name": "municipality", "value": "Stari"},
    )
    assert "STARI GRAD" in done.values


async def test_mounts_into_a_hub_without_prefix(fixture_db: Path):
    """mcp-srbija mounts this server; the hub needs the tasks extension too."""
    from fastmcp import FastMCP
    from fastmcp_tasks import TasksExtension

    hub = FastMCP("mcp-srbija")
    hub.add_extension(TasksExtension())
    hub.mount(create_server(fixture_db))
    async with Client(hub) as c:
        names = {t.name for t in await c.list_tools()}
        assert {"address_lookup", "address_lookup_batch", "address_reverse"} <= names
        r = await c.call_tool("address_lookup", {"query": "Terazije 3, Beograd"})
        assert r.structured_content["results"][0]["street"] == "Terazije"


@pytest.mark.parametrize("path", ["/health", "/healthz"])
def test_health_routes(fixture_db: Path, path: str):
    from starlette.testclient import TestClient

    with TestClient(create_server(fixture_db).http_app()) as http:
        resp = http.get(path)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["counts"]["address"] > 0
