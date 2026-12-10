# SPDX-License-Identifier: MIT

import inspect
import os
import re
from typing import Any, Callable, Dict, Optional, Tuple, Union

from bs4 import BeautifulSoup

from url_to_llm_text.config import (
    ProxyRotator,
    ScraperConfig,
    load_config,
    parse_proxy,
    parse_proxy_list,
    proxy_dict_to_url,
)

try:
    from playwright.async_api import async_playwright
except ImportError:
    async_playwright = None

try:
    from patchright.async_api import async_playwright as async_patchright
except ImportError:
    async_patchright = None

try:
    from curl_cffi.requests import AsyncSession as CurlAsyncSession
except ImportError:
    CurlAsyncSession = None


TRACKER_DOMAINS = (
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
    "facebook.net",
    "connect.facebook.net",
    "hotjar.com",
    "clarity.ms",
    "criteo.net",
    "adroll.com",
    "scorecardresearch.com",
    "analytics.twitter.com",
)

CHALLENGE_STATUS_CODES = {401, 403, 429, 503}

_CHALLENGE_MARKERS = (
    "just a moment...",
    "cf-turnstile",
    "_cf_chl_opt",
    "attention required! | cloudflare",
    "checking your browser before accessing",
    "enable javascript and cookies to continue",
    "ddos protection by",
    "px-captcha",
    "datadome",
    "incapsula incident",
)

_NOSCRIPT_JS_PHRASES = (
    "enable javascript",
    "javascript is required",
    "requires javascript",
    "turn javascript on",
    "please enable js",
    "browser does not support javascript",
)

_SPA_ROOT_RE = re.compile(r'<div[^>]+id=["\'](?:root|app|__next|__nuxt)["\'][^>]*>\s*</div>', re.IGNORECASE)
_META_REFRESH_RE = re.compile(r'<meta[^>]+http-equiv=["\']refresh["\']', re.IGNORECASE)


def needs_browser_fallback(html: str, status_code: Optional[int] = None) -> Tuple[bool, str]:
    """
    Heuristically determine whether an HTTP response needs a real browser
    (due to anti-bot challenges, empty SPA shells, or JS-required pages).

    Returns:
        Tuple[bool, str]: (needs_browser, reason)
    """
    if status_code in CHALLENGE_STATUS_CODES:
        return True, f"http_status_{status_code}"

    if not html or not html.strip():
        return True, "empty_html"

    lower = html[:16000].lower()

    for marker in _CHALLENGE_MARKERS:
        if marker in lower:
            return True, f"challenge_marker:{marker}"

    if _META_REFRESH_RE.search(lower) and len(html) < 4000:
        return True, "meta_refresh"

    # Strip non-visible tags to measure real visible text length
    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        soup = BeautifulSoup(html, "html.parser")

    noscript_text = " ".join(ns.get_text(" ", strip=True) for ns in soup.find_all("noscript")).lower()
    if any(phrase in noscript_text for phrase in _NOSCRIPT_JS_PHRASES):
        # Only trigger if the main visible body is also sparse
        for tag in soup.find_all(["script", "style", "noscript", "svg"]):
            tag.decompose()
        visible_len = len(soup.get_text(" ", strip=True))
        if visible_len < 400:
            return True, "noscript_js_required"
    else:
        script_count = len(soup.find_all("script"))
        for tag in soup.find_all(["script", "style", "noscript", "svg"]):
            tag.decompose()
        visible_len = len(soup.get_text(" ", strip=True))
        if visible_len < 200 and (_SPA_ROOT_RE.search(html) or script_count >= 2 or len(html) > 5000):
            return True, "spa_empty_shell"

    return False, ""


def _resolve_proxy(
    cfg: ScraperConfig,
    proxy: Optional[Union[str, Dict[str, Any]]] = None,
) -> Optional[Dict[str, str]]:
    """Resolve a single proxy from explicit argument, config proxy/proxies, or env."""
    if proxy is not None:
        if isinstance(proxy, list):
            return ProxyRotator(proxy, cfg.proxy_rotation).next()
        return parse_proxy(proxy)
    if cfg.proxies:
        return ProxyRotator(cfg.proxies, cfg.proxy_rotation).next()
    if isinstance(cfg.proxy, list):
        return ProxyRotator(cfg.proxy, cfg.proxy_rotation).next()
    return parse_proxy(cfg.proxy)


def _get_proxy_rotator(
    cfg: ScraperConfig,
    proxy: Optional[Union[str, Dict[str, Any]]] = None,
) -> ProxyRotator:
    """Build a ProxyRotator from explicit proxy, config proxies, or env vars."""
    if proxy is not None:
        plist = parse_proxy_list(proxy=proxy)
    elif cfg.proxies:
        plist = parse_proxy_list(proxies=cfg.proxies)
    else:
        plist = parse_proxy_list(proxy=cfg.proxy)
    return ProxyRotator(plist, strategy=cfg.proxy_rotation)


def build_browser_kwargs(
    cfg: ScraperConfig,
    user_agent: Optional[str] = None,
    proxy: Optional[Union[str, Dict[str, Any]]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Build Playwright launch and context keyword arguments from config and overrides."""
    proxy_config = _resolve_proxy(cfg, proxy=proxy)
    ua = user_agent if user_agent else cfg.user_agent

    launch_kwargs: Dict[str, Any] = {
        "headless": cfg.headless,
        "args": [
            "--disable-dev-shm-usage",
            "--no-sandbox",
            "--disable-blink-features=AutomationControlled",
            "--disable-infobars",
        ],
    }
    if proxy_config:
        launch_kwargs["proxy"] = proxy_config

    context_kwargs: Dict[str, Any] = {
        "user_agent": ua,
        "device_scale_factor": 1,
    }
    if cfg.viewport:
        context_kwargs["viewport"] = cfg.viewport
    if cfg.locale:
        context_kwargs["locale"] = cfg.locale
    if cfg.timezone_id:
        context_kwargs["timezone_id"] = cfg.timezone_id

    return launch_kwargs, context_kwargs


async def fetch_page_http(
    url: str,
    cfg: ScraperConfig,
    user_agent: Optional[str] = None,
    proxy: Optional[Union[str, Dict[str, Any]]] = None,
) -> Tuple[str, Optional[int], Optional[str]]:
    """
    Fast HTTP fetch using curl_cffi with browser TLS fingerprint impersonation.

    Returns:
        Tuple[str, Optional[int], Optional[str]]: (html, status_code, error_message)
    """
    if CurlAsyncSession is None:
        return "", None, "curl_cffi is not installed"

    proxy_dict = _resolve_proxy(cfg, proxy=proxy)
    proxy_url = proxy_dict_to_url(proxy_dict)
    ua = user_agent if user_agent else cfg.user_agent

    headers = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": cfg.locale or "en-US,en;q=0.9",
    }

    try:
        async with CurlAsyncSession(impersonate=cfg.impersonate) as session:
            resp = await session.get(
                url,
                headers=headers,
                proxy=proxy_url,
                timeout=cfg.http_timeout,
                allow_redirects=True,
            )
            return resp.text or "", resp.status_code, None
    except Exception as e:
        return "", None, str(e)


async def fetch_page_with_context(
    context: Any,
    url: str,
    cfg: ScraperConfig,
    wait: Optional[float] = None,
) -> Tuple[str, Optional[int], Optional[str]]:
    """
    Fetch raw HTML for a URL using an existing Playwright/Patchright BrowserContext.

    Returns:
        Tuple[str, Optional[int], Optional[str]]: (page_source, http_status, error_message)
    """
    post_load_wait = wait if wait is not None else cfg.post_load_wait
    page = None
    try:
        page = await context.new_page()

        async def handle_route(route):
            req = route.request
            resource_type = req.resource_type
            req_url = req.url.lower()

            if cfg.block_trackers and any(t in req_url for t in TRACKER_DOMAINS):
                await route.abort()
                return

            if cfg.block_media and resource_type in ("media",):
                await route.abort()
                return

            if cfg.block_fonts and resource_type in ("font",):
                await route.abort()
                return

            if cfg.block_images and resource_type in ("image",):
                await route.abort()
                return

            await route.continue_()

        if cfg.block_trackers or cfg.block_media or cfg.block_fonts or cfg.block_images:
            await page.route("**/*", handle_route)

        response = await page.goto(url, wait_until=cfg.wait_until, timeout=cfg.timeout)
        status_code = response.status if response else None

        await page.wait_for_timeout(post_load_wait * 1000)

        if cfg.scroll_down:
            for _ in range(max(1, cfg.scroll_times)):
                await page.keyboard.press("PageDown")
                await page.wait_for_timeout(post_load_wait * 1000)

        page_source = await page.content()
        return page_source, status_code, None
    except Exception as e:
        return "", None, str(e)
    finally:
        if page is not None:
            try:
                await page.close()
            except Exception:
                pass


def _select_playwright_engine(backend: str):
    """Select async_playwright or async_patchright based on backend name."""
    if backend == "patchright":
        if async_patchright is None:
            raise ImportError(
                "Patchright is not installed. Install it with:\n"
                "pip install llm-reader[stealth]\n"
                "patchright install chromium"
            )
        return async_patchright, "patchright"

    if async_playwright is None:
        raise ImportError(
            "Playwright is not installed. Install it with:\n"
            "pip install llm-reader[browser]\n"
            "playwright install chromium"
        )
    return async_playwright, "browser"


async def _fetch_via_browser(
    url: str,
    cfg: ScraperConfig,
    wait: Optional[float] = None,
    user_agent: Optional[str] = None,
    proxy: Optional[Union[str, Dict[str, Any]]] = None,
    cdp_url: Optional[str] = None,
) -> Tuple[str, Optional[int], str, Optional[str]]:
    """Fetch HTML using local Playwright/Patchright or a remote CDP WebSocket URL."""
    resolved_cdp = cdp_url or cfg.cdp_url or os.getenv("LLM_READER_CDP_URL")
    backend = "cdp" if (resolved_cdp or cfg.browser_backend == "cdp") else cfg.browser_backend

    playwright = None
    browser = None
    context = None
    is_cdp = bool(resolved_cdp)
    method_label = "cdp" if is_cdp else ("patchright" if backend == "patchright" else "browser")

    try:
        engine_fn, _ = _select_playwright_engine("patchright" if backend == "patchright" else "local")
        launch_kwargs, context_kwargs = build_browser_kwargs(cfg, user_agent=user_agent, proxy=proxy)

        playwright = await engine_fn().start()
        if is_cdp:
            browser = await playwright.chromium.connect_over_cdp(resolved_cdp)
            if browser.contexts:
                context = browser.contexts[0]
            else:
                context = await browser.new_context(**context_kwargs)
        else:
            browser = await playwright.chromium.launch(**launch_kwargs)
            context = await browser.new_context(**context_kwargs)

        html, status_code, error = await fetch_page_with_context(context, url, cfg, wait=wait)
        return html, status_code, method_label, error
    except Exception as e:
        return "", None, method_label, str(e)
    finally:
        if not is_cdp and context is not None:
            try:
                await context.close()
            except Exception:
                pass
        if browser is not None:
            try:
                await browser.close()
            except Exception:
                pass
        if playwright is not None:
            try:
                await playwright.stop()
            except Exception:
                pass


async def _call_custom_fetcher(html_fetcher: Callable[..., Any], url: str) -> Tuple[str, Optional[int], str, Optional[str]]:
    """Invoke a user-supplied custom HTML fetcher (sync or async)."""
    try:
        res = html_fetcher(url)
        if inspect.isawaitable(res):
            res = await res
        if isinstance(res, tuple):
            html = res[0] or ""
            status = res[1] if len(res) > 1 else None
            return html, status, "custom", None
        return str(res or ""), 200 if res else None, "custom", None
    except Exception as e:
        return "", None, "custom", str(e)


async def fetch_page_details(
    url: str,
    wait: Optional[float] = None,
    user_agent: Optional[str] = None,
    proxy: Optional[Union[str, Dict[str, Any]]] = None,
    config: Optional[Union[ScraperConfig, Dict[str, Any], str]] = None,
    fetch_mode: Optional[str] = None,
    cdp_url: Optional[str] = None,
    html_fetcher: Optional[Callable[..., Any]] = None,
) -> Tuple[str, Optional[int], str, Optional[str]]:
    """
    Fetch raw HTML for a URL using the configured strategy:
      - Custom `html_fetcher` if provided
      - `fetch_mode="http"`: curl_cffi HTTP only
      - `fetch_mode="browser"`: Playwright/Patchright/CDP directly
      - `fetch_mode="auto"` (default): HTTP first, automatic browser fallback if JS/challenge detected

    Returns:
        Tuple[str, Optional[int], str, Optional[str]]: (html, status_code, fetch_method, error)
    """
    cfg = load_config(config)
    mode = (fetch_mode or cfg.fetch_mode or "auto").lower()

    if html_fetcher is not None:
        return await _call_custom_fetcher(html_fetcher, url)

    rotator = _get_proxy_rotator(cfg, proxy=proxy)
    chosen_proxy = rotator.next()

    if mode == "http":
        html, status, err = await fetch_page_http(url, cfg, user_agent=user_agent, proxy=chosen_proxy)
        # Retry once with next proxy if multiple proxies exist and request failed
        if (err or status in CHALLENGE_STATUS_CODES) and len(rotator) > 1:
            html, status, err = await fetch_page_http(url, cfg, user_agent=user_agent, proxy=rotator.next())
        return html, status, "http", err

    if mode == "browser":
        return await _fetch_via_browser(
            url, cfg, wait=wait, user_agent=user_agent, proxy=chosen_proxy, cdp_url=cdp_url
        )

    # Default: "auto" (HTTP first -> browser fallback)
    if CurlAsyncSession is not None:
        html, status, err = await fetch_page_http(url, cfg, user_agent=user_agent, proxy=chosen_proxy)
        if not err:
            fallback_needed, _ = needs_browser_fallback(html, status)
            if not fallback_needed:
                return html, status, "http", None
        elif len(rotator) > 1:
            # Try another proxy via HTTP before spinning up a browser
            html2, status2, err2 = await fetch_page_http(url, cfg, user_agent=user_agent, proxy=rotator.next())
            if not err2:
                fallback_needed, _ = needs_browser_fallback(html2, status2)
                if not fallback_needed:
                    return html2, status2, "http", None

    # Fallback to browser (local Playwright, Patchright, or remote CDP)
    b_html, b_status, b_method, b_err = await _fetch_via_browser(
        url, cfg, wait=wait, user_agent=user_agent, proxy=rotator.next() or chosen_proxy, cdp_url=cdp_url
    )
    if b_html:
        return b_html, b_status, b_method, b_err

    # If browser is not installed/failed, return HTTP result if we got one
    return b_html, b_status, b_method, b_err


async def get_page_source(
    url: str,
    wait: Optional[float] = None,
    user_agent: Optional[str] = None,
    proxy: Optional[Union[str, Dict[str, Any]]] = None,
    config: Optional[Union[ScraperConfig, Dict[str, Any], str]] = None,
    fetch_mode: Optional[str] = None,
    cdp_url: Optional[str] = None,
    html_fetcher: Optional[Callable[..., Any]] = None,
) -> str:
    """
    Get HTML text for a URL using smart HTTP-first fetching with automatic browser fallback,
    proxy rotation, bandwidth optimization, and optional remote CDP / custom fetcher support.
    """
    try:
        html, _, _, error = await fetch_page_details(
            url=url,
            wait=wait,
            user_agent=user_agent,
            proxy=proxy,
            config=config,
            fetch_mode=fetch_mode,
            cdp_url=cdp_url,
            html_fetcher=html_fetcher,
        )
        if error and not html:
            print("Error while getting page source: ", error)
            return ""
        return html
    except Exception as e:
        print("Error while getting page source: ", str(e))
        return ""
