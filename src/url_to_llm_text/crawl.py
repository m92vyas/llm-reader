# SPDX-License-Identifier: MIT

import asyncio
import inspect
import random
import re
from typing import Any, Callable, Dict, List, Optional, Pattern, Set, Tuple, Union
from urllib.parse import urlsplit, urlunsplit

try:
    from playwright.async_api import async_playwright
except ImportError:
    async_playwright = None

from url_to_llm_text.config import (
    ScraperConfig,
    load_config,
    resolve_external_fetch_mode,
    resolve_html_fetcher,
)
from url_to_llm_text.get_html_text import (
    BrowserManager,
    _call_custom_fetcher,
    build_browser_kwargs,
    fetch_page_http,
    fetch_page_with_context,
    needs_browser_fallback,
    should_use_external_fallback,
)
from url_to_llm_text.get_llm_input_text import get_processed_text_and_links
from url_to_llm_text.security import validate_url_ssrf_async

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


def normalize_url(url: str) -> Optional[str]:
    """
    Normalize an HTTP(S) URL by stripping fragments, lowercasing scheme/host,
    and normalizing trailing slashes on non-root paths.
    Returns None for non-HTTP(S) schemes (e.g., mailto:, javascript:, tel:, data:).
    """
    if not url or not isinstance(url, str):
        return None
    cleaned = url.strip()
    try:
        parts = urlsplit(cleaned)
    except Exception:
        return None

    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.netloc:
        return None

    netloc = parts.netloc.lower()
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")

    return urlunsplit((scheme, netloc, path, parts.query, ""))


def _is_same_domain(candidate_url: str, base_host: str, include_subdomains: bool) -> bool:
    """Check whether candidate_url belongs to the same host (or subdomain)."""
    try:
        cand_host = (urlsplit(candidate_url).hostname or "").lower()
    except Exception:
        return False
    if not cand_host or not base_host:
        return False
    if cand_host == base_host:
        return True
    if include_subdomains and cand_host.endswith("." + base_host):
        return True
    return False


def _compile_patterns(patterns: List[str]) -> List[Pattern[str]]:
    """Pre-compile regex patterns, skipping invalid ones with a warning."""
    compiled: List[Pattern[str]] = []
    for patt in patterns:
        if not patt:
            continue
        try:
            compiled.append(re.compile(patt))
        except re.error as e:
            print(f"Warning: Invalid regex pattern '{patt}': {e}")
    return compiled


def _should_crawl_url(
    candidate_url: str,
    base_host: str,
    include_parent_url: bool,
    include_subdomains: bool,
    include_keywords: List[str],
    exclude_keywords: List[str],
    include_regexes: List[Pattern[str]],
    exclude_regexes: List[Pattern[str]],
) -> bool:
    """Determine whether a normalized URL passes include/exclude crawl filters."""
    included = False
    if include_parent_url and _is_same_domain(candidate_url, base_host, include_subdomains):
        included = True
    if not included and include_keywords:
        if any(kw in candidate_url for kw in include_keywords if kw):
            included = True
    if not included and include_regexes:
        if any(rx.search(candidate_url) for rx in include_regexes):
            included = True

    if not included:
        return False

    if exclude_keywords and any(kw in candidate_url for kw in exclude_keywords if kw):
        return False
    if exclude_regexes and any(rx.search(candidate_url) for rx in exclude_regexes):
        return False

    return True


async def _emit_callback(callback: Optional[Callable[[Dict[str, Any]], Any]], item: Dict[str, Any]) -> None:
    """Invoke optional sync or async on_page callback safely."""
    if callback is None:
        return
    try:
        res = callback(item)
        if inspect.isawaitable(res):
            await res
    except Exception as e:
        print(f"Warning: on_page callback raised an error: {e}")


async def _fetch_and_process_with_retries(
    get_context: Callable[[], Any],
    semaphore: asyncio.Semaphore,
    url: str,
    depth: int,
    cfg: ScraperConfig,
    fetch_mode: str,
    proxy: Optional[Union[str, Dict[str, Any]]],
    wait: Optional[float],
    html_parser: Optional[str],
    keep_images: Optional[bool],
    remove_svg_image: Optional[bool],
    remove_gif_image: Optional[bool],
    remove_image_types: Optional[List[str]],
    keep_webpage_links: Optional[bool],
    remove_script_tag: Optional[bool],
    remove_style_tag: Optional[bool],
    remove_tags: Optional[List[str]],
    extract: Optional[bool],
    remove_header_footer: Optional[bool],
    max_characters: Optional[int],
    output_format: Optional[str],
    max_retries: int,
    retry_backoff: float,
    request_delay: float,
    browser_manager: Optional[BrowserManager] = None,
    cdp_url: Optional[str] = None,
    html_fetcher: Optional[Callable[..., Any]] = None,
    external_fetch_mode: str = "only",
) -> Tuple[Optional[Dict[str, Any]], List[str], Optional[Dict[str, Any]]]:
    """
    Fetch a single URL with bounded concurrency, retries/backoff, and HTML processing.
    Returns (success_record, discovered_links, failure_record).
    """
    last_error: Optional[str] = None
    last_status: Optional[int] = None

    for attempt in range(max_retries + 1):
        async with semaphore:
            if request_delay > 0:
                await asyncio.sleep(request_delay)

            page_source = ""
            status_code = None
            error = None

            if html_fetcher is not None and external_fetch_mode == "only":
                if cfg.block_private_ips:
                    try:
                        await validate_url_ssrf_async(url, allow_private=False)
                    except ValueError as exc:
                        return None, [], {
                            "url": url,
                            "depth": depth,
                            "status": None,
                            "error": f"SSRF blocked: {exc}",
                        }
                page_source, status_code, _, error = await _call_custom_fetcher(html_fetcher, url)
            else:
                if fetch_mode in ("auto", "http"):
                    page_source, status_code, error = await fetch_page_http(
                        url=url,
                        cfg=cfg,
                        proxy=proxy,
                    )
                    if error and error.startswith("SSRF blocked"):
                        return None, [], {
                            "url": url,
                            "depth": depth,
                            "status": status_code,
                            "error": error,
                        }
                    if fetch_mode == "auto":
                        need_browser, _ = await asyncio.to_thread(needs_browser_fallback, page_source, status_code)
                        if error or need_browser:
                            if browser_manager is not None:
                                page_source, status_code, _, error = await browser_manager.fetch(
                                    url=url,
                                    cfg=cfg,
                                    wait=wait,
                                    proxy=proxy,
                                    cdp_url=cdp_url,
                                )
                            else:
                                ctx = await get_context()
                                page_source, status_code, error = await fetch_page_with_context(
                                    context=ctx,
                                    url=url,
                                    cfg=cfg,
                                    wait=wait,
                                )
                else:
                    if browser_manager is not None:
                        page_source, status_code, _, error = await browser_manager.fetch(
                            url=url,
                            cfg=cfg,
                            wait=wait,
                            proxy=proxy,
                            cdp_url=cdp_url,
                        )
                    else:
                        ctx = await get_context()
                        page_source, status_code, error = await fetch_page_with_context(
                            context=ctx,
                            url=url,
                            cfg=cfg,
                            wait=wait,
                        )

                if error and error.startswith("SSRF blocked"):
                    return None, [], {
                        "url": url,
                        "depth": depth,
                        "status": status_code,
                        "error": error,
                    }

                if html_fetcher is not None and external_fetch_mode == "fallback":
                    if await should_use_external_fallback(page_source, status_code, error):
                        ext_html, ext_status, _, ext_err = await _call_custom_fetcher(html_fetcher, url)
                        if ext_html or not ext_err:
                            page_source, status_code, error = ext_html, ext_status, ext_err
                        else:
                            page_source = ext_html or page_source
                            status_code = ext_status or status_code
                            error = ext_err or error

            last_status = status_code
            last_error = error

        # Check for HTTP errors
        if status_code is not None and status_code >= 400:
            last_error = last_error or f"HTTP {status_code}"
            if status_code in RETRYABLE_STATUS_CODES and attempt < max_retries:
                delay = retry_backoff * (2 ** attempt) + random.uniform(0, 0.5)
                await asyncio.sleep(delay)
                continue
            return None, [], {
                "url": url,
                "depth": depth,
                "status": status_code,
                "error": last_error,
            }

        # Check for fetch exception or empty HTML
        if error or not page_source:
            last_error = last_error or "Empty page source"
            if attempt < max_retries:
                delay = retry_backoff * (2 ** attempt) + random.uniform(0, 0.5)
                await asyncio.sleep(delay)
                continue
            return None, [], {
                "url": url,
                "depth": depth,
                "status": last_status,
                "error": last_error,
            }

        # Process HTML and extract links
        llm_text, raw_links = await get_processed_text_and_links(
            page_source=page_source,
            base_url=url,
            html_parser=html_parser,
            keep_images=keep_images,
            remove_svg_image=remove_svg_image,
            remove_gif_image=remove_gif_image,
            remove_image_types=remove_image_types,
            keep_webpage_links=keep_webpage_links,
            remove_script_tag=remove_script_tag,
            remove_style_tag=remove_style_tag,
            remove_tags=remove_tags,
            extract=extract,
            remove_header_footer=remove_header_footer,
            max_characters=max_characters,
            output_format=output_format,
            config=cfg,
        )

        if not llm_text or not llm_text.strip():
            last_error = "Extracted text is empty"
            if attempt < max_retries:
                delay = retry_backoff * (2 ** attempt) + random.uniform(0, 0.5)
                await asyncio.sleep(delay)
                continue
            return None, raw_links, {
                "url": url,
                "depth": depth,
                "status": last_status,
                "error": last_error,
            }

        return {
            "url": url,
            "depth": depth,
            "status": status_code,
            "text": llm_text,
        }, raw_links, None

    return None, [], {
        "url": url,
        "depth": depth,
        "status": last_status,
        "error": last_error or "Unknown crawl error",
    }


async def crawl_url(
    base_url: str,
    # Crawl-specific options
    include_parent_url: Optional[bool] = None,
    include_subdomains: Optional[bool] = None,
    include_keyword: Optional[List[str]] = None,
    exclude_keyword: Optional[List[str]] = None,
    include_path: Optional[List[str]] = None,
    exclude_path: Optional[List[str]] = None,
    max_depth: Optional[int] = None,
    crawl_limit: Optional[int] = None,
    max_concurrency: Optional[int] = None,
    max_retries: Optional[int] = None,
    retry_backoff: Optional[float] = None,
    request_delay: Optional[float] = None,
    on_page: Optional[Callable[[Dict[str, Any]], Any]] = None,
    on_error: Optional[Callable[[Dict[str, Any]], Any]] = None,
    # Single-page url_to_llm_text options (full parity + proxy integration)
    wait: Optional[float] = None,
    user_agent: Optional[str] = None,
    html_parser: Optional[str] = None,
    keep_images: Optional[bool] = None,
    remove_svg_image: Optional[bool] = None,
    remove_gif_image: Optional[bool] = None,
    remove_image_types: Optional[List[str]] = None,
    keep_webpage_links: Optional[bool] = None,
    remove_script_tag: Optional[bool] = None,
    remove_style_tag: Optional[bool] = None,
    remove_tags: Optional[List[str]] = None,
    remove_header_footer: Optional[bool] = None,
    extract: Optional[bool] = None,
    proxy: Optional[Union[str, Dict[str, Any], List[Union[str, Dict[str, Any]]]]] = None,
    max_characters: Optional[int] = None,
    fetch_mode: Optional[str] = None,
    output_format: Optional[str] = None,
    cdp_url: Optional[str] = None,
    html_fetcher: Optional[Union[str, Callable[..., Any]]] = None,
    external_fetch_mode: Optional[str] = None,
    config: Optional[Union[ScraperConfig, Dict[str, Any], str]] = None,
    browser_manager: Optional[BrowserManager] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """
    Crawl a website starting from `base_url` using breadth-first search (BFS),
    reusing a single Playwright browser/context with bounded concurrency and retries.

    Supports all single-page `url_to_llm_text` parameters (including `proxy`,
    `user_agent`, `wait`, HTML cleaning, and `config`) as well as crawl filters
    and resilience controls.

    Returns:
        dict: {
            "results": [{"url": str, "depth": int, "status": Optional[int], "text": str}, ...],
            "failed_urls": [{"url": str, "depth": int, "status": Optional[int], "error": str}, ...]
        }
    """
    results: List[Dict[str, Any]] = []
    failed_urls: List[Dict[str, Any]] = []

    cfg = load_config(config)

    _include_parent = include_parent_url if include_parent_url is not None else cfg.same_domain_only
    _include_subdomains = include_subdomains if include_subdomains is not None else cfg.include_subdomains
    _include_kw = list(include_keyword) if include_keyword is not None else list(cfg.include_keywords)
    _exclude_kw = list(exclude_keyword) if exclude_keyword is not None else list(cfg.exclude_keywords)
    _include_path = list(include_path) if include_path is not None else list(cfg.include_paths)
    _exclude_path = list(exclude_path) if exclude_path is not None else list(cfg.exclude_paths)
    _max_depth = max_depth if max_depth is not None else cfg.max_depth
    _crawl_limit = crawl_limit if crawl_limit is not None else cfg.crawl_limit
    _max_concurrency = max(1, max_concurrency if max_concurrency is not None else cfg.max_concurrency)
    _max_retries = max(0, max_retries if max_retries is not None else cfg.max_retries)
    _retry_backoff = retry_backoff if retry_backoff is not None else cfg.retry_backoff
    _request_delay = request_delay if request_delay is not None else cfg.request_delay

    normalized_base = normalize_url(base_url)
    if not normalized_base:
        failed_urls.append({
            "url": base_url,
            "depth": 0,
            "status": None,
            "error": "Invalid base_url (must be http or https)",
        })
        return {"results": results, "failed_urls": failed_urls}

    if _crawl_limit <= 0:
        return {"results": results, "failed_urls": failed_urls}

    _fetch_mode = (fetch_mode or cfg.fetch_mode or "auto").lower()
    resolved_fetcher = resolve_html_fetcher(cfg, html_fetcher=html_fetcher)
    ext_mode = resolve_external_fetch_mode(cfg, external_fetch_mode=external_fetch_mode)
    if _fetch_mode == "browser" and not (resolved_fetcher is not None and ext_mode == "only") and async_playwright is None:
        raise ImportError(
            "Playwright is not installed. Please install it using:\n"
            "pip install llm-reader-ai\n"
            "playwright install chromium"
        )

    base_host = (urlsplit(normalized_base).hostname or "").lower()
    include_regexes = _compile_patterns(_include_path)
    exclude_regexes = _compile_patterns(_exclude_path)

    visited: Set[str] = {normalized_base}
    frontier: List[str] = [normalized_base]

    playwright = None
    browser = None
    context = None
    browser_lock = asyncio.Lock()
    semaphore = asyncio.Semaphore(_max_concurrency)

    async def get_context():
        nonlocal playwright, browser, context
        if context is not None:
            return context
        async with browser_lock:
            if context is not None:
                return context
            if async_playwright is None:
                raise ImportError(
                    "Playwright is not installed. Please install it using:\n"
                    "pip install llm-reader-ai\n"
                    "playwright install chromium"
                )
            launch_kwargs, context_kwargs = build_browser_kwargs(cfg, user_agent=user_agent, proxy=proxy)
            playwright = await async_playwright().start()
            resolved_cdp = cdp_url or cfg.cdp_url
            if resolved_cdp:
                browser = await playwright.chromium.connect_over_cdp(resolved_cdp)
                context = browser.contexts[0] if browser.contexts else await browser.new_context(**context_kwargs)
            else:
                browser = await playwright.chromium.launch(**launch_kwargs)
                context = await browser.new_context(**context_kwargs)
            return context

    try:
        if _fetch_mode == "browser" and not (resolved_fetcher is not None and ext_mode == "only") and browser_manager is None:
            await get_context()

        for depth in range(_max_depth + 1):
            if not frontier or len(results) >= _crawl_limit:
                break

            next_frontier: List[str] = []

            # Process current depth in chunks so we respect crawl_limit closely
            idx = 0
            while idx < len(frontier) and len(results) < _crawl_limit:
                remaining = _crawl_limit - len(results)
                batch_size = min(_max_concurrency, remaining, len(frontier) - idx)
                batch = frontier[idx : idx + batch_size]
                idx += batch_size

                async def _run_one(target_url: str):
                    try:
                        out = await _fetch_and_process_with_retries(
                            get_context=get_context,
                            semaphore=semaphore,
                            url=target_url,
                            depth=depth,
                            cfg=cfg,
                            fetch_mode=_fetch_mode,
                            proxy=proxy,
                            wait=wait,
                            html_parser=html_parser,
                            keep_images=keep_images,
                            remove_svg_image=remove_svg_image,
                            remove_gif_image=remove_gif_image,
                            remove_image_types=remove_image_types,
                            keep_webpage_links=keep_webpage_links,
                            remove_script_tag=remove_script_tag,
                            remove_style_tag=remove_style_tag,
                            remove_tags=remove_tags,
                            extract=extract,
                            remove_header_footer=remove_header_footer,
                            max_characters=max_characters,
                            output_format=output_format,
                            max_retries=_max_retries,
                            retry_backoff=_retry_backoff,
                            request_delay=_request_delay,
                            browser_manager=browser_manager,
                            cdp_url=cdp_url,
                            html_fetcher=resolved_fetcher,
                            external_fetch_mode=ext_mode,
                        )
                        return target_url, out, None
                    except Exception as exc:
                        return target_url, None, exc

                coros = [_run_one(u) for u in batch]
                for fut in asyncio.as_completed(coros):
                    target_url, outcome, exc = await fut
                    if exc is not None:
                        failure = {
                            "url": target_url,
                            "depth": depth,
                            "status": None,
                            "error": str(exc),
                        }
                        failed_urls.append(failure)
                        await _emit_callback(on_error, failure)
                        continue

                    success_rec, raw_links, failure_rec = outcome
                    if success_rec is not None:
                        results.append(success_rec)
                        await _emit_callback(on_page, success_rec)
                    elif failure_rec is not None:
                        failed_urls.append(failure_rec)
                        await _emit_callback(on_error, failure_rec)

                    # Discover next-depth URLs if we haven't reached max_depth or crawl_limit
                    if depth < _max_depth and len(results) < _crawl_limit and raw_links:
                        for raw_link in raw_links:
                            norm_link = normalize_url(raw_link)
                            if not norm_link or norm_link in visited:
                                continue
                            if _should_crawl_url(
                                candidate_url=norm_link,
                                base_host=base_host,
                                include_parent_url=_include_parent,
                                include_subdomains=_include_subdomains,
                                include_keywords=_include_kw,
                                exclude_keywords=_exclude_kw,
                                include_regexes=include_regexes,
                                exclude_regexes=exclude_regexes,
                            ):
                                visited.add(norm_link)
                                next_frontier.append(norm_link)

            frontier = next_frontier

    except Exception as e:
        print(f"Error in crawl_url: {e}")
    finally:
        for resource in (context, browser):
            if resource is not None:
                try:
                    await resource.close()
                except Exception:
                    pass
        if playwright is not None:
            try:
                await playwright.stop()
            except Exception:
                pass

    return {
        "results": results,
        "failed_urls": failed_urls,
    }
