# SPDX-License-Identifier: MIT

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from url_to_llm_text import cli
from url_to_llm_text.config import ReadResult


def test_cli_read_single_url_with_overrides(tmp_path: Path):
    out_file = tmp_path / "out.md"
    fake_result = ReadResult(
        url="https://example.com",
        title="Example",
        text="Plain text",
        markdown="# Example\n\nBody",
        links=["https://example.com/about"],
        status_code=200,
        fetch_method="http",
    )

    mock_read = AsyncMock(return_value=fake_result)
    with patch("url_to_llm_text.get_llm_ready_text.read_url", mock_read):
        cli.main(
            [
                "read",
                "https://example.com",
                "--format",
                "markdown",
                "--fetch-mode",
                "http",
                "--browser-backend",
                "patchright",
                "--cdp-url",
                "wss://cdp.example",
                "--max-chars",
                "500",
                "--remove-header-footer",
                "--markdown-citations",
                "--no-keep-images",
                "--viewport",
                "1280x720",
                "--proxy",
                "http://user:pass@1.2.3.4:8080",
                "--include-links",
                "-o",
                str(out_file),
            ]
        )

    mock_read.assert_awaited_once()
    kwargs = mock_read.call_args.kwargs
    cfg = kwargs["config"]
    assert kwargs["url"] == "https://example.com"
    assert kwargs["fetch_mode"] == "http"
    assert kwargs["max_characters"] == 500
    assert cfg.browser_backend == "patchright"
    assert cfg.cdp_url == "wss://cdp.example"
    assert cfg.remove_header_footer is True
    assert cfg.markdown_citations is True
    assert cfg.keep_images is False
    assert cfg.viewport == {"width": 1280, "height": 720}
    assert cfg.proxy == "http://user:pass@1.2.3.4:8080"

    written = out_file.read_text(encoding="utf-8")
    assert "# Example" in written
    assert "## Discovered Links" in written
    assert "https://example.com/about" in written


def test_cli_read_shared_browser_closes_pool_and_outputs_json():
    fake_result = ReadResult(
        url="https://example.com",
        title="Example",
        text="Plain",
        markdown="# Example",
        links=[],
        status_code=200,
        fetch_method="browser",
    )

    mock_read = AsyncMock(return_value=fake_result)
    mock_close = AsyncMock()
    buf = io.StringIO()

    with (
        patch("url_to_llm_text.get_llm_ready_text.read_url", mock_read),
        patch("url_to_llm_text.get_html_text.close_shared_browser", mock_close),
        redirect_stdout(buf),
    ):
        cli.main(
            [
                "read",
                "https://example.com/a",
                "https://example.com/b",
                "--shared-browser",
                "--browser-concurrency",
                "4",
                "--browser-max-pages",
                "50",
                "--json",
            ]
        )

    assert mock_read.await_count == 2
    assert mock_read.call_args.kwargs["use_shared_browser"] is True
    assert mock_read.call_args.kwargs["config"].browser_concurrency == 4
    assert mock_read.call_args.kwargs["config"].browser_max_pages == 50
    mock_close.assert_awaited_once()

    parsed = json.loads(buf.getvalue())
    assert isinstance(parsed, list)
    assert len(parsed) == 2


def test_cli_crawl_options_and_json_output(tmp_path: Path):
    out_file = tmp_path / "crawl.json"
    fake_crawl = {
        "results": [{"url": "https://example.com", "depth": 0, "status": 200, "text": "Hello"}],
        "failed_urls": [],
    }
    mock_crawl = AsyncMock(return_value=fake_crawl)

    with patch("url_to_llm_text.crawl.crawl_url", mock_crawl):
        cli.main(
            [
                "crawl",
                "https://example.com",
                "--max-depth",
                "3",
                "--crawl-limit",
                "25",
                "--include-subdomains",
                "--include-keyword",
                "docs",
                "--exclude-path",
                "/login",
                "--max-concurrency",
                "4",
                "--request-delay",
                "0.5",
                "--fetch-mode",
                "auto",
                "--format",
                "markdown",
                "--quiet",
                "-o",
                str(out_file),
            ]
        )

    mock_crawl.assert_awaited_once()
    kwargs = mock_crawl.call_args.kwargs
    assert kwargs["base_url"] == "https://example.com"
    assert kwargs["max_depth"] == 3
    assert kwargs["crawl_limit"] == 25
    assert kwargs["include_subdomains"] is True
    assert kwargs["include_keyword"] == ["docs"]
    assert kwargs["exclude_path"] == ["/login"]
    assert kwargs["max_concurrency"] == 4
    assert kwargs["request_delay"] == 0.5
    assert kwargs["output_format"] == "markdown"

    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["results"][0]["url"] == "https://example.com"


def test_cli_browser_setup_and_status():
    with (
        patch("importlib.util.find_spec", return_value=object()),
        patch("subprocess.run", return_value=MagicMock(returncode=0)) as mock_run,
    ):
        cli.main(["browser", "setup", "--backend", "patchright", "--browser", "chromium", "--with-deps"])
        called_cmd = mock_run.call_args.args[0]
        assert called_cmd[1:] == ["-m", "patchright", "install", "--with-deps", "chromium"]

    buf = io.StringIO()
    with redirect_stdout(buf):
        cli.main(["browser", "status"])
    status = json.loads(buf.getvalue())
    assert "playwright_installed" in status
    assert "browser_modes" in status


def test_cli_config_init_and_show(tmp_path: Path):
    cfg_path = tmp_path / "llm_reader.yaml"
    cli.main(["config", "init", "-o", str(cfg_path)])
    assert cfg_path.exists()

    with pytest.raises(SystemExit) as exc_info:
        cli.main(["config", "init", "-o", str(cfg_path)])
    assert exc_info.value.code == 1

    buf = io.StringIO()
    with redirect_stdout(buf):
        cli.main(["config", "show", "-c", str(cfg_path)])
    shown = json.loads(buf.getvalue())
    assert shown["fetch_mode"] == "auto"
    assert "use_shared_browser" in shown


def test_cli_server_dispatch():
    import sys
    from types import SimpleNamespace

    fake_server = SimpleNamespace(main=MagicMock())
    with patch.dict(sys.modules, {"url_to_llm_text.server": fake_server}):
        cli.main(["server", "--host", "0.0.0.0", "--port", "9001"])
        fake_server.main.assert_called_once()
        assert sys.argv[1:] == ["--host", "0.0.0.0", "--port", "9001"]
