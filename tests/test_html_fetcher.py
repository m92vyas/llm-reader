# SPDX-License-Identifier: MIT

from unittest.mock import AsyncMock, patch

import pytest

from url_to_llm_text.config import ScraperConfig, load_html_fetcher
from url_to_llm_text.crawl import crawl_url
from url_to_llm_text.get_llm_ready_text import read_url, url_to_llm_text
from url_to_llm_text.mcp_server import create_mcp_server


@pytest.mark.asyncio
async def test_html_fetcher_only_mode_skips_http_and_browser():
    called = []

    async def custom(url: str):
        called.append(url)
        return "<html><head><title>Custom</title></head><body><h1>Hello External</h1></body></html>", 201

    with (
        patch("url_to_llm_text.get_html_text.fetch_page_http", AsyncMock()) as mock_http,
        patch("url_to_llm_text.get_html_text._fetch_via_browser", AsyncMock()) as mock_browser,
    ):
        res = await read_url("https://example.com/page", html_fetcher=custom)

    assert called == ["https://example.com/page"]
    assert mock_http.call_count == 0
    assert mock_browser.call_count == 0
    assert res.fetch_method == "custom"
    assert res.status_code == 201
    assert res.title == "Custom"
    assert "Hello External" in res.markdown


@pytest.mark.asyncio
async def test_html_fetcher_fallback_http_success_does_not_call_external():
    ext_called = False

    async def custom(url: str):
        nonlocal ext_called
        ext_called = True
        return "<html><body>Should not be used</body></html>"

    good_html = "<html><body><h1>Article</h1><p>" + ("Valid content. " * 25) + "</p></body></html>"

    with (
        patch(
            "url_to_llm_text.get_html_text.fetch_page_http",
            AsyncMock(return_value=(good_html, 200, None)),
        ),
        patch("url_to_llm_text.get_html_text._fetch_via_browser", AsyncMock()) as mock_browser,
    ):
        res = await read_url(
            "https://example.com/article",
            fetch_mode="http",
            html_fetcher=custom,
            external_fetch_mode="fallback",
        )

    assert ext_called is False
    assert mock_browser.call_count == 0
    assert res.fetch_method == "http"
    assert res.status_code == 200
    assert "Valid content." in res.text


@pytest.mark.asyncio
async def test_html_fetcher_fallback_on_http_block_calls_external():
    called = []

    def sync_custom(url: str) -> str:
        called.append(url)
        return "<html><body><h1>Unblocked via API</h1></body></html>"

    with (
        patch(
            "url_to_llm_text.get_html_text.fetch_page_http",
            AsyncMock(return_value=("<html><body>Just a moment...</body></html>", 403, None)),
        ),
        patch("url_to_llm_text.get_html_text._fetch_via_browser", AsyncMock()) as mock_browser,
    ):
        text = await url_to_llm_text(
            "https://example.com/protected",
            fetch_mode="http",
            html_fetcher=sync_custom,
            external_fetch_mode="fallback",
            output_format="markdown",
        )

    assert called == ["https://example.com/protected"]
    assert mock_browser.call_count == 0
    assert "Unblocked via API" in text


@pytest.mark.asyncio
async def test_html_fetcher_fallback_auto_tries_http_and_browser_before_external():
    called = []

    async def custom(url: str):
        called.append(url)
        return "<html><body><p>External Rescue</p></body></html>", 200

    with (
        patch(
            "url_to_llm_text.get_html_text.fetch_page_http",
            AsyncMock(return_value=("<html><body>Just a moment...</body></html>", 403, None)),
        ) as mock_http,
        patch(
            "url_to_llm_text.get_html_text._fetch_via_browser",
            AsyncMock(return_value=("", 503, "browser", "Blocked")),
        ) as mock_browser,
    ):
        res = await read_url(
            "https://example.com/hard",
            fetch_mode="auto",
            html_fetcher=custom,
            external_fetch_mode="fallback",
        )

    assert mock_http.call_count == 1
    assert mock_browser.call_count == 1
    assert called == ["https://example.com/hard"]
    assert res.fetch_method == "custom"
    assert "External Rescue" in res.text


@pytest.mark.asyncio
async def test_html_fetcher_exception_is_captured_cleanly():
    async def broken_fetcher(url: str):
        raise RuntimeError("API quota exceeded")

    res = await read_url("https://example.com/fail", html_fetcher=broken_fetcher)
    assert res.error == "API quota exceeded"
    assert res.fetch_method == "custom"
    assert res.text == ""


def test_load_html_fetcher_from_file_path(tmp_path):
    fetcher_file = tmp_path / "my_fetcher.py"
    fetcher_file.write_text(
        "def fetch_html(url: str):\n"
        "    return f'<html><body>{url}</body></html>', 200\n",
        encoding="utf-8",
    )

    fn = load_html_fetcher(f"{fetcher_file}:fetch_html")
    html, status = fn("https://example.com")
    assert status == 200
    assert "https://example.com" in html


@pytest.mark.asyncio
async def test_crawl_url_supports_html_fetcher_only_and_fallback():
    calls = []

    async def custom(url: str):
        calls.append(url)
        return "<html><body><h1>Crawled External</h1></body></html>", 200

    res = await crawl_url(
        "https://example.com",
        max_depth=0,
        crawl_limit=1,
        html_fetcher=custom,
        external_fetch_mode="only",
    )
    assert calls == ["https://example.com/"]
    assert len(res["results"]) == 1
    assert "Crawled External" in res["results"][0]["text"]

    # Fallback mode in crawl_url when HTTP is blocked
    calls.clear()
    with patch(
        "url_to_llm_text.crawl.fetch_page_http",
        AsyncMock(return_value=("", 403, None)),
    ):
        res_fb = await crawl_url(
            "https://example.com",
            max_depth=0,
            crawl_limit=1,
            fetch_mode="http",
            html_fetcher=custom,
            external_fetch_mode="fallback",
            max_retries=0,
        )
    assert calls == ["https://example.com/"]
    assert len(res_fb["results"]) == 1
    assert "Crawled External" in res_fb["results"][0]["text"]


@pytest.mark.asyncio
async def test_mcp_read_url_with_env_html_fetcher(tmp_path, monkeypatch):
    import url_to_llm_text.mcp_server as mod

    mod._state = None
    fetcher_file = tmp_path / "mcp_fetcher.py"
    fetcher_file.write_text(
        "async def fetch_html(url: str):\n"
        "    return '<html><head><title>MCP Ext</title></head><body><p>From Scrappey</p></body></html>', 200\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("LLM_READER_HTML_FETCHER", f"{fetcher_file}:fetch_html")
    monkeypatch.setenv("LLM_READER_EXTERNAL_FETCH_MODE", "fallback")

    mcp = create_mcp_server()
    with (
        patch("url_to_llm_text.security.validate_url_ssrf_async", AsyncMock(return_value="https://example.com/mcp")),
        patch("url_to_llm_text.get_html_text.fetch_page_http", AsyncMock(return_value=("", 403, None))),
    ):
        res = await mcp.call_tool("read_url", {"url": "https://example.com/mcp", "fetch_mode": "http"})

    text = res[0][0].text if isinstance(res, tuple) else res.content[0].text
    assert "Title: MCP Ext" in text
    assert "fetch_method=custom, status=200" in text
    assert "From Scrappey" in text
    mod._state = None
