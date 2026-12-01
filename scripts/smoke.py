"""Smoke-test a running server over Streamable HTTP.

    uv run python scripts/smoke.py https://<service>.run.app/mcp [--expect-full]

Checks the tool list, one lookup with structured content, and the map view resource.
--expect-full also checks that a Belgrade address resolves (the full database is loaded).
"""

from __future__ import annotations

import asyncio
import sys

from fastmcp import Client

EXPECTED_TOOLS = {"address_lookup", "address_lookup_batch", "address_reverse", "about"}


async def main(url: str, expect_full: bool) -> None:
    async with Client(url, timeout=60) as client:
        tools = {t.name for t in await client.list_tools()}
        missing = EXPECTED_TOOLS - tools
        assert not missing, f"missing tools: {missing}"

        result = await client.call_tool("address_lookup", {"query": "knez mihailova 5 bg"})
        data = result.structured_content
        assert data and data["results"], f"no results: {data}"
        best = data["results"][0]
        print(f"lookup: {best['label']['text_latin']} ({best['lat']}, {best['lon']})")
        if expect_full:
            assert "Stari Grad" in best["settlement"], best

        about = await client.call_tool("about", {})
        print(f"about: {about.content[0].text}")
        if expect_full:
            counts = about.structured_content["domains"][0]
            assert counts, about.structured_content

        html = (await client.read_resource("ui://srbija/map.html"))[0].text
        assert "ui/initialize" in html
    print("smoke test passed")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    asyncio.run(main(args[0], "--expect-full" in sys.argv))
