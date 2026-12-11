# SPDX-License-Identifier: MIT

import argparse
import asyncio
import importlib.util
import json
import os
import subprocess
import sys
from dataclasses import asdict
from importlib.metadata import PackageNotFoundError, version as pkg_version
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from url_to_llm_text.config import ScraperConfig, load_config


def _get_version() -> str:
    for dist_name in ("llm-reader-ai", "llm-reader"):
        try:
            return pkg_version(dist_name)
        except PackageNotFoundError:
            continue
    return "1.3.0"


def _parse_viewport(value: str) -> Dict[str, int]:
    """Parse a 'WIDTHxHEIGHT' viewport string such as '1920x1080'."""
    parts = value.lower().split("x")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError(
            f"Invalid viewport '{value}'. Expected WIDTHxHEIGHT (e.g. 1920x1080)."
        )
    try:
        width, height = int(parts[0]), int(parts[1])
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Invalid viewport '{value}'. Width and height must be integers."
        ) from exc
    if width <= 0 or height <= 0:
        raise argparse.ArgumentTypeError("Viewport width and height must be positive integers.")
    return {"width": width, "height": height}


def _add_common_scrape_args(parser: argparse.ArgumentParser) -> None:
    """Register shared config, fetch, browser, proxy, navigation, and cleaning flags."""
    cfg_group = parser.add_argument_group("Configuration & Output")
    cfg_group.add_argument(
        "-c",
        "--config",
        default=None,
        help="Path to llm_reader.yaml / llm_reader.json config file.",
    )
    cfg_group.add_argument(
        "-f",
        "--format",
        dest="output_format",
        choices=("markdown", "text"),
        default=None,
        help="Output format (default: markdown for read, config value for crawl).",
    )
    cfg_group.add_argument(
        "--max-chars",
        "--max-characters",
        dest="max_characters",
        type=int,
        default=None,
        help="Truncate extracted content to N characters (0 for unlimited).",
    )
    cfg_group.add_argument(
        "--markdown-citations",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Convert inline links to numbered [n] citations + References in markdown mode.",
    )
    cfg_group.add_argument(
        "--extract",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Extract raw text directly without link/image formatting.",
    )

    fetch_group = parser.add_argument_group("Fetch & Browser Lifecycle (Lazy vs On-Demand)")
    fetch_group.add_argument(
        "--fetch-mode",
        choices=("auto", "http", "browser"),
        default=None,
        help="Fetch strategy: auto (HTTP first -> browser fallback), http, or browser.",
    )
    fetch_group.add_argument(
        "--browser-backend",
        choices=("local", "patchright", "cdp"),
        default=None,
        help="Browser backend: local (playwright), patchright (stealth), or cdp (remote).",
    )
    fetch_group.add_argument(
        "--cdp-url",
        default=None,
        help="Remote Chrome DevTools Protocol WebSocket URL (wss://...).",
    )
    fetch_group.add_argument(
        "--shared-browser",
        dest="use_shared_browser",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Reuse a lazy-initialized shared Playwright BrowserManager across URLs "
            "(only launches on first browser need). Use --no-shared-browser for on-demand per-call launch."
        ),
    )
    fetch_group.add_argument(
        "--browser-concurrency",
        type=int,
        default=None,
        help="Max concurrent browser pages when using shared BrowserManager.",
    )
    fetch_group.add_argument(
        "--browser-max-pages",
        type=int,
        default=None,
        help="Recycle shared browser after N pages (0 = never).",
    )
    fetch_group.add_argument(
        "--impersonate",
        default=None,
        help="TLS fingerprint for curl_cffi HTTP client (e.g. chrome, safari).",
    )
    fetch_group.add_argument(
        "--http-timeout",
        type=float,
        default=None,
        help="HTTP fast-path request timeout in seconds.",
    )
    fetch_group.add_argument(
        "--max-html-bytes",
        type=int,
        default=None,
        help="Maximum HTTP response size in bytes (0 = unlimited).",
    )
    fetch_group.add_argument(
        "--block-private-ips",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Block private/loopback/link-local IP addresses (SSRF protection).",
    )

    browser_group = parser.add_argument_group("Browser Fingerprint & Navigation")
    browser_group.add_argument(
        "--headless",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Run browser in headless mode (use --no-headless to show browser window).",
    )
    browser_group.add_argument(
        "--user-agent",
        default=None,
        help="Custom User-Agent header string.",
    )
    browser_group.add_argument(
        "--viewport",
        type=_parse_viewport,
        default=None,
        help="Browser viewport size as WIDTHxHEIGHT (e.g. 1920x1080).",
    )
    browser_group.add_argument(
        "--locale",
        default=None,
        help="Browser locale (e.g. en-US).",
    )
    browser_group.add_argument(
        "--timezone",
        dest="timezone_id",
        default=None,
        help="Browser timezone ID (e.g. America/New_York).",
    )
    browser_group.add_argument(
        "--wait",
        dest="post_load_wait",
        type=float,
        default=None,
        help="Extra wait in seconds after page load in browser mode.",
    )
    browser_group.add_argument(
        "--timeout",
        type=int,
        default=None,
        help="Browser page navigation timeout in milliseconds.",
    )
    browser_group.add_argument(
        "--wait-until",
        choices=("load", "domcontentloaded", "networkidle"),
        default=None,
        help="Playwright navigation wait condition.",
    )
    browser_group.add_argument(
        "--scroll",
        dest="scroll_down",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Scroll down in browser mode to trigger lazy-loaded content.",
    )
    browser_group.add_argument(
        "--scroll-times",
        type=int,
        default=None,
        help="Number of PageDown scrolls to perform when scrolling is enabled.",
    )

    perf_group = parser.add_argument_group("Bandwidth & Proxy")
    perf_group.add_argument(
        "--block-images",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Block image downloads in browser mode (data-src URLs are still extracted).",
    )
    perf_group.add_argument(
        "--block-media",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Block video/audio streams in browser mode.",
    )
    perf_group.add_argument(
        "--block-fonts",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Block web font downloads in browser mode.",
    )
    perf_group.add_argument(
        "--block-trackers",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Block known analytics/ad tracker scripts in browser mode.",
    )
    perf_group.add_argument(
        "--proxy",
        action="append",
        default=None,
        help="Proxy URL (http://user:pass@host:port or socks5://...). Repeatable for rotation.",
    )
    perf_group.add_argument(
        "--proxy-rotation",
        choices=("round_robin", "random"),
        default=None,
        help="Proxy rotation strategy when multiple proxies are configured.",
    )

    clean_group = parser.add_argument_group("HTML Cleaning & Token Optimization")
    clean_group.add_argument(
        "--html-parser",
        default=None,
        help="BeautifulSoup parser backend (e.g. lxml, html.parser).",
    )
    clean_group.add_argument(
        "--sanitize",
        dest="sanitize_for_llm",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Strip hidden prompt-injection elements and zero-width Unicode characters.",
    )
    clean_group.add_argument(
        "--keep-images",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Keep image URLs in output.",
    )
    clean_group.add_argument(
        "--keep-links",
        dest="keep_webpage_links",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Keep webpage hyperlinks in output.",
    )
    clean_group.add_argument(
        "--remove-svg",
        dest="remove_svg_image",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Remove .svg image links.",
    )
    clean_group.add_argument(
        "--remove-gif",
        dest="remove_gif_image",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Remove .gif image links.",
    )
    clean_group.add_argument(
        "--remove-image-type",
        dest="remove_image_types",
        action="append",
        default=None,
        help="Additional image extension to remove (e.g. .webp). Repeatable.",
    )
    clean_group.add_argument(
        "--remove-script",
        dest="remove_script_tag",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Remove <script> tags.",
    )
    clean_group.add_argument(
        "--remove-style",
        dest="remove_style_tag",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Remove <style> tags.",
    )
    clean_group.add_argument(
        "--remove-header-footer",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Strip <header>, <footer>, <nav>, and <aside> boilerplate.",
    )
    clean_group.add_argument(
        "--remove-tag",
        dest="remove_tags",
        action="append",
        default=None,
        help="Additional HTML tag to remove (e.g. iframe). Repeatable.",
    )


def _apply_common_overrides(cfg: ScraperConfig, args: argparse.Namespace) -> ScraperConfig:
    """Apply explicitly passed CLI flags onto a loaded ScraperConfig."""
    direct_fields = (
        "output_format",
        "max_characters",
        "markdown_citations",
        "extract",
        "fetch_mode",
        "browser_backend",
        "cdp_url",
        "use_shared_browser",
        "browser_concurrency",
        "browser_max_pages",
        "impersonate",
        "http_timeout",
        "max_html_bytes",
        "block_private_ips",
        "headless",
        "user_agent",
        "viewport",
        "locale",
        "timezone_id",
        "post_load_wait",
        "timeout",
        "wait_until",
        "scroll_down",
        "scroll_times",
        "block_images",
        "block_media",
        "block_fonts",
        "block_trackers",
        "proxy_rotation",
        "html_parser",
        "sanitize_for_llm",
        "keep_images",
        "keep_webpage_links",
        "remove_svg_image",
        "remove_gif_image",
        "remove_image_types",
        "remove_script_tag",
        "remove_style_tag",
        "remove_header_footer",
        "remove_tags",
    )
    for field_name in direct_fields:
        val = getattr(args, field_name, None)
        if val is not None:
            setattr(cfg, field_name, val)

    if getattr(args, "proxy", None):
        if len(args.proxy) == 1:
            cfg.proxy = args.proxy[0]
        else:
            cfg.proxies = list(args.proxy)

    return cfg


def _write_text_output(content: str, output_path: Optional[str]) -> None:
    if output_path:
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        print(f"Saved output to {path}", file=sys.stderr)
    else:
        print(content)


async def _run_read(args: argparse.Namespace) -> int:
    from url_to_llm_text.get_html_text import close_shared_browser
    from url_to_llm_text.get_llm_ready_text import read_url

    cfg = load_config(args.config)
    _apply_common_overrides(cfg, args)

    fmt = args.output_format or (
        cfg.output_format if getattr(args, "output_format", None) is not None else "markdown"
    )
    want_formats: Tuple[str, ...] = ("text", "markdown") if args.as_json else (fmt,)
    proxy_arg = cfg.proxies if cfg.proxies else cfg.proxy

    results = []
    exit_code = 0

    try:
        for url in args.urls:
            result = await read_url(
                url=url,
                config=cfg,
                fetch_mode=cfg.fetch_mode,
                max_characters=cfg.max_characters,
                proxy=proxy_arg,
                use_shared_browser=cfg.use_shared_browser,
                formats=want_formats,
            )
            results.append(result)
            if result.error and not (result.markdown or result.text):
                print(f"Error ({url}): {result.error}", file=sys.stderr)
                exit_code = 1
    finally:
        if cfg.use_shared_browser:
            await close_shared_browser()

    if args.as_json:
        payload: Any = (
            asdict(results[0]) if len(results) == 1 else [asdict(r) for r in results]
        )
        _write_text_output(json.dumps(payload, indent=2, ensure_ascii=False), args.output)
        return exit_code

    chunks: List[str] = []
    for res in results:
        body = (res.markdown if fmt == "markdown" else res.text) or res.markdown or res.text or ""
        if len(results) > 1:
            header = f"# {res.title or res.url}\nSource: {res.url}\n\n"
            body = header + body
        if args.include_links and res.links:
            links_block = "\n".join(f"- {lnk}" for lnk in res.links)
            body = f"{body}\n\n## Discovered Links\n{links_block}"
        chunks.append(body)

    _write_text_output("\n\n---\n\n".join(chunks), args.output)
    return exit_code


async def _run_crawl(args: argparse.Namespace) -> int:
    from url_to_llm_text.crawl import crawl_url

    cfg = load_config(args.config)
    _apply_common_overrides(cfg, args)

    if args.same_domain_only is not None:
        cfg.same_domain_only = args.same_domain_only
    if args.include_subdomains is not None:
        cfg.include_subdomains = args.include_subdomains
    if args.include_keyword is not None:
        cfg.include_keywords = list(args.include_keyword)
    if args.exclude_keyword is not None:
        cfg.exclude_keywords = list(args.exclude_keyword)
    if args.include_path is not None:
        cfg.include_paths = list(args.include_path)
    if args.exclude_path is not None:
        cfg.exclude_paths = list(args.exclude_path)
    if args.max_depth is not None:
        cfg.max_depth = args.max_depth
    if args.crawl_limit is not None:
        cfg.crawl_limit = args.crawl_limit
    if args.max_concurrency is not None:
        cfg.max_concurrency = args.max_concurrency
    if args.max_retries is not None:
        cfg.max_retries = args.max_retries
    if args.retry_backoff is not None:
        cfg.retry_backoff = args.retry_backoff
    if args.request_delay is not None:
        cfg.request_delay = args.request_delay

    fmt = args.output_format or cfg.output_format or "markdown"
    proxy_arg = cfg.proxies if cfg.proxies else cfg.proxy

    stream_file = None
    if args.stream and args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        stream_file = out_path.open("w", encoding="utf-8")

    def on_page(item: Dict[str, Any]) -> None:
        if args.stream:
            line = json.dumps({"type": "page", **item}, ensure_ascii=False)
            if stream_file is not None:
                stream_file.write(line + "\n")
                stream_file.flush()
            else:
                print(line, flush=True)
        elif not args.quiet:
            print(f"[crawled] depth={item.get('depth')} {item.get('url')}", file=sys.stderr)

    def on_error(item: Dict[str, Any]) -> None:
        if args.stream:
            line = json.dumps({"type": "error", **item}, ensure_ascii=False)
            if stream_file is not None:
                stream_file.write(line + "\n")
                stream_file.flush()
            else:
                print(line, flush=True)
        elif not args.quiet:
            print(
                f"[failed] {item.get('url')}: {item.get('error')}",
                file=sys.stderr,
            )

    try:
        crawl_res = await crawl_url(
            base_url=args.url,
            include_parent_url=cfg.same_domain_only,
            include_subdomains=cfg.include_subdomains,
            include_keyword=cfg.include_keywords,
            exclude_keyword=cfg.exclude_keywords,
            include_path=cfg.include_paths,
            exclude_path=cfg.exclude_paths,
            max_depth=cfg.max_depth,
            crawl_limit=cfg.crawl_limit,
            max_concurrency=cfg.max_concurrency,
            max_retries=cfg.max_retries,
            retry_backoff=cfg.retry_backoff,
            request_delay=cfg.request_delay,
            on_page=on_page,
            on_error=on_error,
            proxy=proxy_arg,
            fetch_mode=cfg.fetch_mode,
            output_format=fmt,
            config=cfg,
        )
    finally:
        if stream_file is not None:
            stream_file.close()

    if args.stream:
        if args.output and not args.quiet:
            print(f"Saved NDJSON stream to {args.output}", file=sys.stderr)
        return 0 if crawl_res.get("results") else 1

    use_json = args.as_json or (args.output and args.output.lower().endswith(".json"))
    if use_json:
        _write_text_output(json.dumps(crawl_res, indent=2, ensure_ascii=False), args.output)
    else:
        sections = [
            f"## {item['url']} (depth={item.get('depth', 0)})\n\n{item.get('text', '')}"
            for item in crawl_res.get("results", [])
        ]
        if crawl_res.get("failed_urls"):
            failed_lines = "\n".join(
                f"- {f['url']}: {f.get('error', 'unknown error')}"
                for f in crawl_res["failed_urls"]
            )
            sections.append(f"## Failed URLs\n\n{failed_lines}")
        _write_text_output("\n\n---\n\n".join(sections), args.output)

    return 0 if crawl_res.get("results") else 1


def _run_browser_setup(args: argparse.Namespace) -> int:
    module_name = "patchright" if args.backend == "patchright" else "playwright"
    if importlib.util.find_spec(module_name) is None:
        if module_name == "patchright":
            print(
                'Patchright is not installed. Install it with: pip install "llm-reader-ai[stealth]"',
                file=sys.stderr,
            )
        else:
            print(
                "Playwright is not installed. Install it with: pip install playwright",
                file=sys.stderr,
            )
        return 1

    cmd = [sys.executable, "-m", module_name, "install"]
    if args.with_deps:
        cmd.append("--with-deps")
    cmd.append(args.browser)

    print(f"Running: {' '.join(cmd)}")
    proc = subprocess.run(cmd)
    return proc.returncode


def _run_browser_status() -> int:
    has_playwright = importlib.util.find_spec("playwright") is not None
    has_patchright = importlib.util.find_spec("patchright") is not None

    chromium_path: Optional[str] = None
    chromium_installed = False
    if has_playwright:
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                chromium_path = p.chromium.executable_path
                chromium_installed = bool(chromium_path and os.path.exists(chromium_path))
        except Exception:
            chromium_installed = False

    status = {
        "playwright_installed": has_playwright,
        "patchright_installed": has_patchright,
        "chromium_installed": chromium_installed,
        "chromium_executable": chromium_path,
        "cdp_url_env": os.getenv("LLM_READER_CDP_URL"),
        "proxy_env": bool(
            os.getenv("LLM_READER_PROXY")
            or os.getenv("LLM_READER_PROXIES")
            or os.getenv("HTTPS_PROXY")
            or os.getenv("HTTP_PROXY")
        ),
        "browser_modes": {
            "on_demand_default": "Launches and closes a browser per call (use_shared_browser=False).",
            "lazy_shared": (
                "Reuses one BrowserManager across calls, launching only on first browser need "
                "(--shared-browser / use_shared_browser=True)."
            ),
        },
    }
    print(json.dumps(status, indent=2))
    return 0


def _run_config_init(args: argparse.Namespace) -> int:
    target = args.output
    if not target:
        target = "llm_reader.json" if args.format == "json" else "llm_reader.yaml"

    path = Path(target)
    if path.exists() and not args.force:
        print(
            f"Error: '{path}' already exists. Pass --force to overwrite.",
            file=sys.stderr,
        )
        return 1

    cfg_dict = asdict(ScraperConfig())
    if args.format == "json" or path.suffix.lower() == ".json":
        content = json.dumps(cfg_dict, indent=2) + "\n"
    else:
        try:
            import yaml

            content = yaml.safe_dump(cfg_dict, sort_keys=False)
        except ImportError:
            print(
                "PyYAML is not installed; use --format json or install pyyaml.",
                file=sys.stderr,
            )
            return 1

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    print(f"Created config file: {path}")
    return 0


def _run_config_show(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    cfg_dict = asdict(cfg)
    if args.format == "yaml":
        try:
            import yaml

            print(yaml.safe_dump(cfg_dict, sort_keys=False), end="")
            return 0
        except ImportError:
            print("PyYAML is not installed; falling back to JSON.", file=sys.stderr)
    print(json.dumps(cfg_dict, indent=2, default=str))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="llm-reader-ai",
        description="Convert any webpage URL or website into clean, LLM-ready text or Markdown.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {_get_version()}",
    )

    subparsers = parser.add_subparsers(dest="command")

    # `llm-reader read <url> [url ...]`
    read_parser = subparsers.add_parser(
        "read",
        help="Read one or more URLs and print clean Markdown, text, or JSON.",
    )
    read_parser.add_argument("urls", nargs="+", help="Target http:// or https:// URL(s).")
    read_parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Output structured ReadResult JSON.",
    )
    read_parser.add_argument(
        "--include-links",
        action="store_true",
        help="Append discovered hyperlinks to text/markdown output.",
    )
    read_parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="Write output to a file instead of stdout.",
    )
    _add_common_scrape_args(read_parser)

    # `llm-reader crawl <url>`
    crawl_parser = subparsers.add_parser(
        "crawl",
        help="BFS-crawl a website and extract LLM-ready content from discovered pages.",
    )
    crawl_parser.add_argument("url", help="Starting http:// or https:// URL.")
    crawl_group = crawl_parser.add_argument_group("Crawl Controls")
    crawl_group.add_argument("--max-depth", type=int, default=None, help="Maximum link depth from start URL.")
    crawl_group.add_argument("--crawl-limit", type=int, default=None, help="Maximum number of pages to crawl.")
    crawl_group.add_argument(
        "--same-domain",
        dest="same_domain_only",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Restrict crawl to the starting domain.",
    )
    crawl_group.add_argument(
        "--include-subdomains",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Allow crawling subdomains of the starting domain.",
    )
    crawl_group.add_argument(
        "--include-keyword",
        action="append",
        default=None,
        help="Only crawl URLs containing this keyword. Repeatable.",
    )
    crawl_group.add_argument(
        "--exclude-keyword",
        action="append",
        default=None,
        help="Skip URLs containing this keyword. Repeatable.",
    )
    crawl_group.add_argument(
        "--include-path",
        action="append",
        default=None,
        help="Only crawl URLs matching this regex pattern. Repeatable.",
    )
    crawl_group.add_argument(
        "--exclude-path",
        action="append",
        default=None,
        help="Skip URLs matching this regex pattern. Repeatable.",
    )
    crawl_group.add_argument(
        "--max-concurrency",
        type=int,
        default=None,
        help="Maximum concurrent page fetches during crawl.",
    )
    crawl_group.add_argument("--max-retries", type=int, default=None, help="Retry attempts for failed pages.")
    crawl_group.add_argument("--retry-backoff", type=float, default=None, help="Base backoff seconds between retries.")
    crawl_group.add_argument("--request-delay", type=float, default=None, help="Polite delay in seconds between requests.")
    crawl_group.add_argument(
        "--stream",
        action="store_true",
        help="Stream each crawled page/error as an NDJSON line as soon as it finishes.",
    )
    crawl_group.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Output full crawl results as JSON.",
    )
    crawl_group.add_argument(
        "-o",
        "--output",
        default=None,
        help="Write crawl output to a file (.json writes JSON automatically).",
    )
    crawl_group.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress per-page progress logs on stderr.",
    )
    _add_common_scrape_args(crawl_parser)

    # `llm-reader browser <setup|status>`
    browser_parser = subparsers.add_parser(
        "browser",
        help="Install or inspect Playwright/Patchright browser setup.",
    )
    browser_sub = browser_parser.add_subparsers(dest="browser_command")

    setup_parser = browser_sub.add_parser(
        "setup",
        help="Download browser binaries for local rendering (playwright/patchright).",
    )
    setup_parser.add_argument(
        "--backend",
        choices=("playwright", "patchright"),
        default="playwright",
        help="Browser package to install binaries for (default: playwright).",
    )
    setup_parser.add_argument(
        "--browser",
        choices=("chromium", "firefox", "webkit"),
        default="chromium",
        help="Browser engine to install (default: chromium).",
    )
    setup_parser.add_argument(
        "--with-deps",
        action="store_true",
        help="Also install OS-level browser dependencies (useful on Linux/Docker).",
    )

    browser_sub.add_parser(
        "status",
        help="Check Playwright/Patchright installation, Chromium binary, and env vars.",
    )

    # `llm-reader config <init|show>`
    config_parser = subparsers.add_parser(
        "config",
        help="Generate or inspect llm_reader.yaml / llm_reader.json configuration.",
    )
    config_sub = config_parser.add_subparsers(dest="config_command")

    init_parser = config_sub.add_parser("init", help="Create a starter configuration file.")
    init_parser.add_argument("-o", "--output", default=None, help="Target file path.")
    init_parser.add_argument(
        "--format",
        choices=("yaml", "json"),
        default="yaml",
        help="Configuration file format (default: yaml).",
    )
    init_parser.add_argument("--force", action="store_true", help="Overwrite existing file.")

    show_parser = config_sub.add_parser("show", help="Print the resolved ScraperConfig.")
    show_parser.add_argument("-c", "--config", default=None, help="Path to config file.")
    show_parser.add_argument(
        "--format",
        choices=("json", "yaml"),
        default="json",
        help="Display format (default: json).",
    )

    # `llm-reader mcp`
    mcp_parser = subparsers.add_parser(
        "mcp",
        help="Run the Model Context Protocol (MCP) server (stdio by default).",
    )
    mcp_parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http", "sse"),
        default="stdio",
        help="MCP transport protocol (default: stdio).",
    )
    mcp_parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host for HTTP/SSE transports (default: 127.0.0.1).",
    )
    mcp_parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Bind port for HTTP/SSE transports (default: 8000).",
    )

    # `llm-reader server`
    subparsers.add_parser(
        "server",
        help="Run the self-hosted FastAPI + Uvicorn HTTP server (passes remaining flags through).",
        add_help=False,
    )

    return parser


def main(argv: Optional[List[str]] = None) -> None:
    parser = build_parser()
    args, remaining = parser.parse_known_args(argv)

    if args.command == "mcp":
        from url_to_llm_text.mcp_server import run_mcp_server

        run_mcp_server(transport=args.transport, host=args.host, port=args.port)
        return

    if args.command == "server":
        from url_to_llm_text.server import main as server_main

        sys.argv = [sys.argv[0], *remaining]
        server_main()
        return

    # For all other commands, reject unknown flags so typos fail fast.
    if remaining:
        parser.parse_args(argv)

    if args.command == "read":
        code = asyncio.run(_run_read(args))
        if code != 0:
            sys.exit(code)
        return

    if args.command == "crawl":
        code = asyncio.run(_run_crawl(args))
        if code != 0:
            sys.exit(code)
        return

    if args.command == "browser":
        if args.browser_command == "setup":
            code = _run_browser_setup(args)
            if code != 0:
                sys.exit(code)
            return
        if args.browser_command == "status":
            _run_browser_status()
            return
        parser.parse_args(["browser", "--help"])
        return

    if args.command == "config":
        if args.config_command == "init":
            code = _run_config_init(args)
            if code != 0:
                sys.exit(code)
            return
        if args.config_command == "show":
            _run_config_show(args)
            return
        parser.parse_args(["config", "--help"])
        return

    parser.print_help()


if __name__ == "__main__":
    main()
