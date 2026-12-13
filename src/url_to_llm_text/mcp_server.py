# SPDX-License-Identifier: MIT

import contextlib
import os
import sys
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Any, Dict, List, Literal, Optional

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

_INSTRUCTIONS = (
    "llm-reader converts any webpage URL into clean, LLM-ready Markdown or text using "
    "fast HTTP-first fetching with automatic browser fallback for JS-rendered pages.\n\n"
    "Usage guidelines:\n"
    "- Use `read_url` to read a single webpage, documentation page, or article.\n"
    "- Use `crawl_site` to explore a documentation section or multi-page site (use `include_path` "
    "and `exclude_path` to stay focused and within token budgets).\n"
    "- Keep `fetch_mode='auto'` by default; only pass `fetch_mode='browser'` if `auto` returns "
    "incomplete JS-rendered content."
)

_READ_ONLY_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)


def _env_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    val = os.getenv(name)
    if val is None:
        return default
    try:
        return int(val)
    except ValueError:
        return default


def _format_browser_missing_hint(error_msg: str) -> str:
    lower = error_msg.lower()
    if (
        "executable doesn't exist" in lower
        or "playwright install" in lower
        or "browsertype.launch" in lower
        or "cannot find" in lower
    ):
        return (
            f"{error_msg}\n\n"
            "Hint: Local Chromium is not installed in this environment. "
            "If you are running via uvx, HTTP-first pages work automatically; for JS-rendered pages "
            "either install Chromium (`uvx --with playwright playwright install chromium` or "
            "`playwright install chromium`) or retry with `fetch_mode='http'`."
        )
    return error_msg


class _McpState:
    """Lazy-initialized shared state for the stateless MCP tools."""

    def __init__(self) -> None:
        from url_to_llm_text.config import (
            load_config,
            resolve_external_fetch_mode,
            resolve_html_fetcher,
        )
        from url_to_llm_text.get_html_text import BrowserManager
        from url_to_llm_text.server_cache import create_cache

        cfg = load_config()
        cfg.use_shared_browser = True
        cfg.browser_concurrency = max(1, _env_int("LLM_READER_BROWSER_CONCURRENCY", cfg.browser_concurrency))
        cfg.browser_max_pages = max(0, _env_int("LLM_READER_BROWSER_MAX_PAGES", cfg.browser_max_pages))
        cfg.max_html_bytes = max(0, _env_int("LLM_READER_MAX_HTML_BYTES", cfg.max_html_bytes))
        cfg.block_private_ips = not _env_bool("LLM_READER_ALLOW_PRIVATE_IPS", False)

        self.base_config = cfg
        self.html_fetcher = resolve_html_fetcher(cfg)
        self.external_fetch_mode = resolve_external_fetch_mode(cfg)
        self.browser_manager = BrowserManager(
            concurrency=cfg.browser_concurrency,
            max_pages=cfg.browser_max_pages,
        )
        self.cache = create_cache(
            backend=os.getenv("LLM_READER_CACHE_BACKEND", "memory"),
            ttl_seconds=_env_int("LLM_READER_CACHE_TTL", 300),
            max_entries=_env_int("LLM_READER_CACHE_MAX_ENTRIES", 500),
            db_path=os.getenv("LLM_READER_CACHE_DB", "llm_reader_cache.db"),
        )
        self.max_crawl_limit = max(1, _env_int("LLM_READER_MAX_CRAWL_LIMIT", 50))
        self.allow_private_ips = _env_bool("LLM_READER_ALLOW_PRIVATE_IPS", False)

    async def close(self) -> None:
        await self.browser_manager.close()
        await self.cache.close()


_state: Optional[_McpState] = None


def _get_state() -> _McpState:
    global _state
    if _state is None:
        _state = _McpState()
    return _state


@asynccontextmanager
async def _lifespan(server: FastMCP):
    state = _get_state()
    try:
        yield
    finally:
        await state.close()
        global _state
        _state = None


def create_mcp_server(host: str = "127.0.0.1", port: int = 8000) -> FastMCP:
    """Create and configure the llm-reader FastMCP server instance."""
    mcp = FastMCP(
        name="llm-reader",
        instructions=_INSTRUCTIONS,
        lifespan=_lifespan,
        host=host,
        port=port,
    )

    @mcp.tool(
        name="read_url",
        description=(
            "Fetch a single webpage URL and convert it into clean, LLM-ready Markdown or plain text. "
            "Uses fast HTTP-first fetching with automatic browser fallback for JS-rendered pages."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def mcp_read_url(
        url: str,
        output_format: Literal["markdown", "text"] = "markdown",
        fetch_mode: Literal["auto", "http", "browser"] = "auto",
        max_characters: int = 25000,
        remove_header_footer: bool = True,
        keep_webpage_links: bool = True,
        keep_images: bool = False,
        markdown_citations: bool = False,
        wait: Optional[float] = None,
        no_cache: bool = False,
    ) -> str:
        from url_to_llm_text.get_llm_ready_text import read_url as core_read_url
        from url_to_llm_text.security import validate_url_ssrf_async
        from url_to_llm_text.server_cache import make_cache_key

        state = _get_state()
        try:
            clean_url = await validate_url_ssrf_async(url, allow_private=state.allow_private_ips)
        except ValueError as exc:
            return f"Error: {exc}"

        cache_opts: Dict[str, Any] = {
            "_scope": "mcp_read",
            "output_format": output_format,
            "fetch_mode": fetch_mode,
            "remove_header_footer": remove_header_footer,
            "keep_webpage_links": keep_webpage_links,
            "keep_images": keep_images,
            "markdown_citations": markdown_citations,
            "wait": wait,
            "has_html_fetcher": bool(state.html_fetcher),
            "external_fetch_mode": state.external_fetch_mode,
        }
        cache_key = make_cache_key(clean_url, cache_opts)

        data: Optional[Dict[str, Any]] = None
        if not no_cache:
            cached = await state.cache.get(cache_key)
            if isinstance(cached, dict):
                data = cached

        if data is None:
            with contextlib.redirect_stdout(sys.stderr):
                result = await core_read_url(
                    url=clean_url,
                    wait=wait,
                    keep_images=keep_images,
                    keep_webpage_links=keep_webpage_links,
                    remove_header_footer=remove_header_footer,
                    fetch_mode=fetch_mode,
                    markdown_citations=markdown_citations,
                    html_fetcher=state.html_fetcher,
                    external_fetch_mode=state.external_fetch_mode,
                    use_shared_browser=True,
                    browser_manager=state.browser_manager,
                    config=state.base_config,
                    formats=(output_format,),
                )

            if result.error and not (result.markdown or result.text):
                return f"Error reading {clean_url}: {_format_browser_missing_hint(result.error)}"

            data = asdict(result)
            if not result.error:
                await state.cache.set(cache_key, data)

        content = (data.get("markdown") if output_format == "markdown" else data.get("text")) or ""
        if not content:
            content = data.get("markdown") or data.get("text") or ""

        total_chars = len(content)
        truncated = False
        if max_characters and max_characters > 0 and total_chars > max_characters:
            content = content[:max_characters]
            truncated = True

        header_lines = []
        if data.get("title"):
            header_lines.append(f"Title: {data['title']}")
        header_lines.append(f"URL: {data.get('url', clean_url)}")
        meta_parts = []
        if data.get("fetch_method"):
            meta_parts.append(f"fetch_method={data['fetch_method']}")
        if data.get("status_code") is not None:
            meta_parts.append(f"status={data['status_code']}")
        if meta_parts:
            header_lines.append(f"Metadata: {', '.join(meta_parts)}")

        output = "\n".join(header_lines) + "\n\n" + content
        if truncated:
            output += (
                f"\n\n[Truncated: showing {max_characters:,} of {total_chars:,} characters. "
                "Pass a higher `max_characters` or `max_characters=0` for full output.]"
            )
        return output

    @mcp.tool(
        name="crawl_site",
        description=(
            "Crawl a website starting from a URL using breadth-first search (BFS) and return "
            "clean Markdown or plain text for multiple pages. Ideal for reading documentation sites."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def mcp_crawl_site(
        url: str,
        crawl_limit: int = 10,
        max_depth: int = 2,
        include_path: Optional[List[str]] = None,
        exclude_path: Optional[List[str]] = None,
        include_subdomains: bool = False,
        output_format: Literal["markdown", "text"] = "markdown",
        fetch_mode: Literal["auto", "http", "browser"] = "auto",
        max_characters_per_page: int = 10000,
        max_total_characters: int = 60000,
        remove_header_footer: bool = True,
    ) -> str:
        from url_to_llm_text.crawl import crawl_url as core_crawl_url
        from url_to_llm_text.security import validate_url_ssrf_async

        state = _get_state()
        try:
            clean_url = await validate_url_ssrf_async(url, allow_private=state.allow_private_ips)
        except ValueError as exc:
            return f"Error: {exc}"

        effective_limit = max(1, min(crawl_limit, state.max_crawl_limit))
        effective_depth = max(0, max_depth)
        per_page_cap = max_characters_per_page if max_characters_per_page and max_characters_per_page > 0 else None

        with contextlib.redirect_stdout(sys.stderr):
            crawl_res = await core_crawl_url(
                base_url=clean_url,
                crawl_limit=effective_limit,
                max_depth=effective_depth,
                include_path=include_path,
                exclude_path=exclude_path,
                include_subdomains=include_subdomains,
                output_format=output_format,
                fetch_mode=fetch_mode,
                max_characters=per_page_cap,
                remove_header_footer=remove_header_footer,
                html_fetcher=state.html_fetcher,
                external_fetch_mode=state.external_fetch_mode,
                config=state.base_config,
                browser_manager=state.browser_manager,
            )

        results = crawl_res.get("results", [])
        failed = crawl_res.get("failed_urls", [])

        if not results and failed:
            first_err = failed[0].get("error", "Unknown crawl error")
            return f"Error crawling {clean_url}: {_format_browser_missing_hint(str(first_err))}"

        sections: List[str] = [
            f"Crawled {len(results)} page(s) from {clean_url} "
            f"(failed: {len(failed)}, max_depth={effective_depth}, limit={effective_limit})."
        ]

        total_budget = max_total_characters if max_total_characters and max_total_characters > 0 else None
        used_chars = len(sections[0])
        truncated_total = False

        for item in results:
            page_url = item.get("url", "")
            depth = item.get("depth", 0)
            status = item.get("status", "")
            text = item.get("text", "")
            block = f"\n---\n## {page_url}\n(depth={depth}, status={status})\n\n{text}"

            if total_budget is not None and used_chars + len(block) > total_budget:
                remaining = total_budget - used_chars
                if remaining > 200:
                    sections.append(block[:remaining])
                truncated_total = True
                break

            sections.append(block)
            used_chars += len(block)

        if truncated_total:
            sections.append(
                f"\n\n[Truncated total crawl output at {total_budget:,} characters. "
                "Increase `max_total_characters` or narrow `include_path` to see more pages.]"
            )

        if failed:
            failed_lines = [f"- {f.get('url', '')}: {f.get('error', '')}" for f in failed[:10]]
            sections.append("\n---\n### Failed URLs\n" + "\n".join(failed_lines))

        return "\n".join(sections)

    return mcp


def run_mcp_server(
    transport: Literal["stdio", "streamable-http", "sse"] = "stdio",
    host: str = "127.0.0.1",
    port: int = 8000,
) -> None:
    """Start the llm-reader MCP server with the requested transport."""
    mcp = create_mcp_server(host=host, port=port)
    mcp.run(transport=transport)
