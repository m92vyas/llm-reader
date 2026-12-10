# SPDX-License-Identifier: MIT

import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from url_to_llm_text import cli
from url_to_llm_text.config import ReadResult
from url_to_llm_text.mcp_server import _format_browser_missing_hint, create_mcp_server


@pytest.fixture(autouse=True)
def _reset_mcp_state():
    import url_to_llm_text.mcp_server as mod

    mod._state = None
    yield
    mod._state = None


@pytest.mark.asyncio
async def test_mcp_tools_registered_with_readonly_annotations():
    mcp = create_mcp_server()
    tools = await mcp.list_tools()
    by_name = {t.name: t for t in tools}

    assert set(by_name.keys()) == {"read_url", "crawl_site"}
    for name, tool in by_name.items():
        assert tool.annotations is not None, f"{name} missing ToolAnnotations"
        assert tool.annotations.readOnlyHint is True
        assert tool.annotations.destructiveHint is False
        assert tool.annotations.idempotentHint is True
        assert tool.annotations.openWorldHint is True


@pytest.mark.asyncio
async def test_mcp_read_url_ssrf_blocked():
    mcp = create_mcp_server()
    for bad_url in (
        "http://127.0.0.1:8000/secret",
        "http://localhost/admin",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
    ):
        res = await mcp.call_tool("read_url", {"url": bad_url})
        text = res[0][0].text if isinstance(res, tuple) else res.content[0].text
        assert text.startswith("Error:"), f"Expected SSRF block for {bad_url}, got: {text}"


@pytest.mark.asyncio
async def test_mcp_read_url_success_truncation_cache_and_stdout_hygiene():
    mcp = create_mcp_server()
    call_count = 0

    async def fake_read_url(**kwargs):
        nonlocal call_count
        call_count += 1
        print("NOISY LIBRARY STDOUT THAT MUST NOT LEAK")
        return ReadResult(
            url=kwargs["url"],
            title="Example Docs",
            markdown="# Heading\n\n" + ("A" * 200),
            status_code=200,
            fetch_method="http",
        )

    captured_stdout = io.StringIO()
    with (
        patch("url_to_llm_text.security.validate_url_ssrf_async", AsyncMock(return_value="https://example.com/docs")),
        patch("url_to_llm_text.get_llm_ready_text.read_url", side_effect=fake_read_url),
        redirect_stdout(captured_stdout),
    ):
        res1 = await mcp.call_tool("read_url", {"url": "https://example.com/docs", "max_characters": 50})
        res2 = await mcp.call_tool("read_url", {"url": "https://example.com/docs", "max_characters": 50})
        res3 = await mcp.call_tool(
            "read_url",
            {"url": "https://example.com/docs", "max_characters": 0, "no_cache": True},
        )

    assert captured_stdout.getvalue() == ""
    assert call_count == 2  # res2 hit cache, res3 bypassed cache

    text1 = res1[0][0].text if isinstance(res1, tuple) else res1.content[0].text
    assert "Title: Example Docs" in text1
    assert "fetch_method=http, status=200" in text1
    assert "[Truncated: showing 50 of" in text1

    text3 = res3[0][0].text if isinstance(res3, tuple) else res3.content[0].text
    assert "[Truncated:" not in text3
    assert "A" * 200 in text3


@pytest.mark.asyncio
async def test_mcp_missing_browser_hint():
    hint = _format_browser_missing_hint("BrowserType.launch: Executable doesn't exist at /ms-playwright/chromium")
    assert "playwright install chromium" in hint
    assert "fetch_mode='http'" in hint


@pytest.mark.asyncio
async def test_mcp_crawl_site_formatting_and_budget():
    mcp = create_mcp_server()
    fake_crawl = {
        "results": [
            {"url": "https://example.com/docs", "depth": 0, "status": 200, "text": "# Intro\n" + ("B" * 300)},
            {"url": "https://example.com/docs/api", "depth": 1, "status": 200, "text": "# API\n" + ("C" * 300)},
        ],
        "failed_urls": [
            {"url": "https://example.com/docs/broken", "depth": 1, "status": 404, "error": "HTTP 404"},
        ],
    }

    with (
        patch("url_to_llm_text.security.validate_url_ssrf_async", AsyncMock(return_value="https://example.com/docs")),
        patch("url_to_llm_text.crawl.crawl_url", AsyncMock(return_value=fake_crawl)),
    ):
        res = await mcp.call_tool(
            "crawl_site",
            {"url": "https://example.com/docs", "max_total_characters": 450},
        )

    text = res[0][0].text if isinstance(res, tuple) else res.content[0].text
    assert "Crawled 2 page(s)" in text
    assert "## https://example.com/docs" in text
    assert "[Truncated total crawl output at 450 characters." in text
    assert "### Failed URLs" in text
    assert "HTTP 404" in text


@pytest.mark.asyncio
async def test_mcp_stdio_end_to_end_handshake_and_tool_call():
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "url_to_llm_text.cli", "mcp"],
    )
    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            init_result = await session.initialize()
            assert init_result.serverInfo.name == "llm-reader"

            tools_result = await session.list_tools()
            names = {t.name for t in tools_result.tools}
            assert names == {"read_url", "crawl_site"}

            call_res = await session.call_tool("read_url", {"url": "http://127.0.0.1:9999"})
            assert call_res.content[0].text.startswith("Error:")


def test_cli_mcp_dispatch_and_server_json():
    with patch("url_to_llm_text.mcp_server.run_mcp_server") as mock_run:
        cli.main(["mcp", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9090"])
        mock_run.assert_called_once_with(transport="streamable-http", host="0.0.0.0", port=9090)

    server_json_path = Path(__file__).resolve().parent.parent / "server.json"
    data = json.loads(server_json_path.read_text(encoding="utf-8"))
    assert data["packages"][0]["identifier"] == "llm-reader-ai"
    assert data["packages"][0]["runtimeHint"] == "uvx"
    assert data["packages"][0]["packageArguments"][0]["value"] == "mcp"
