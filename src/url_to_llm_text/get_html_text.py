# SPDX-License-Identifier: MIT

import asyncio
import inspect
import os
import re
from typing import Any, Callable, Dict, Optional, Tuple, Union
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from url_to_llm_text.config import (
    ProxyRotator,
    ScraperConfig,
    load_config,
    parse_proxy,
    parse_proxy_list,
    proxy_dict_to_url,
    resolve_external_fetch_mode,
    resolve_html_fetcher,
)
from url_to_llm_text.security import validate_url_ssrf_async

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


_BINARY_CONTENT_PREFIXES = (
    "image/",
    "video/",
    "audio/",
    "font/",
    "application/pdf",
    "application/zip",
    "application/gzip",
    "application/x-tar",
    "application/octet-stream",
)


async def fetch_page_http(
    url: str,
    cfg: ScraperConfig,
    user_agent: Optional[str] = None,
    proxy: Optional[Union[str, Dict[str, Any]]] = None,
) -> Tuple[str, Optional[int], Optional[str]]:
    """
    Fast HTTP fetch using curl_cffi with browser TLS fingerprint impersonation.

    Enforces SSRF validation (when cfg.block_private_ips=True), binary content-type
    rejection, and cfg.max_html_bytes response size limit.

    Returns:
        Tuple[str, Optional[int], Optional[str]]: (html, status_code, error_message)
    """
    if CurlAsyncSession is None:
        return "", None, "curl_cffi is not installed"

    if cfg.block_private_ips:
        try:
            await validate_url_ssrf_async(url, allow_private=False)
        except ValueError as e:
            return "", None, f"SSRF blocked: {e}"

    proxy_dict = _resolve_proxy(cfg, proxy=proxy)
    proxy_url = proxy_dict_to_url(proxy_dict)
    ua = user_agent if user_agent else cfg.user_agent

    headers = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": cfg.locale or "en-US,en;q=0.9",
    }

    max_bytes = cfg.max_html_bytes or 0

    try:
        async with CurlAsyncSession(impersonate=cfg.impersonate) as session:
            current_url = url
            resp = None
            # When SSRF protection is enabled, validate every redirect hop manually.
            if cfg.block_private_ips:
                for _ in range(10):
                    resp = await session.get(
                        current_url,
                        headers=headers,
                        proxy=proxy_url,
                        timeout=cfg.http_timeout,
                        allow_redirects=False,
                    )
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("location") or resp.headers.get("Location")
                        if not loc:
                            break
                        next_url = urljoin(current_url, loc)
                        try:
                            await validate_url_ssrf_async(next_url, allow_private=False)
                        except ValueError as e:
                            return "", resp.status_code, f"SSRF blocked redirect: {e}"
                        current_url = next_url
                        continue
                    break
            else:
                resp = await session.get(
                    current_url,
                    headers=headers,
                    proxy=proxy_url,
                    timeout=cfg.http_timeout,
                    allow_redirects=True,
                )

            if resp is None:
                return "", None, "Empty HTTP response"

            content_type = (resp.headers.get("content-type") or resp.headers.get("Content-Type") or "").lower()
            if any(content_type.startswith(prefix) for prefix in _BINARY_CONTENT_PREFIXES):
                return "", resp.status_code, f"Unsupported binary content-type: {content_type}"

            if max_bytes > 0:
                cl_header = resp.headers.get("content-length") or resp.headers.get("Content-Length")
                if cl_header:
                    try:
                        if int(cl_header) > max_bytes:
                            return "", resp.status_code, f"Response too large ({cl_header} bytes > {max_bytes})"
                    except ValueError:
                        pass
                raw_content = getattr(resp, "content", None)
                if raw_content is not None and len(raw_content) > max_bytes:
                    return "", resp.status_code, f"Response too large ({len(raw_content)} bytes > {max_bytes})"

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
    if cfg.block_private_ips:
        try:
            await validate_url_ssrf_async(url, allow_private=False)
        except ValueError as e:
            return "", None, f"SSRF blocked: {e}"

    page = None
    try:
        page = await context.new_page()

        async def handle_route(route):
            req = route.request
            resource_type = req.resource_type
            req_url = req.url.lower()

            if cfg.block_private_ips and req_url.startswith(("http://", "https://")):
                try:
                    await validate_url_ssrf_async(req.url, allow_private=False)
                except ValueError:
                    await route.abort()
                    return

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

        if cfg.block_private_ips or cfg.block_trackers or cfg.block_media or cfg.block_fonts or cfg.block_images:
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
                'pip install "llm-reader-ai[stealth]"\n'
                "patchright install chromium"
            )
        return async_patchright, "patchright"

    if async_playwright is None:
        raise ImportError(
            "Playwright is not installed. Install it with:\n"
            "pip install llm-reader-ai\n"
            "playwright install chromium"
        )
    return async_playwright, "browser"


class BrowserManager:
    """
    Lazy-initialized, shared browser manager for Playwright, Patchright (stealth),
    or remote CDP browsers.

    - Starts the browser only on the first browser-mode/fallback request.
    - Reuses one browser process across requests, creating lightweight contexts per call.
    - Bounds concurrent pages with an asyncio.Semaphore to prevent OOM.
    - Automatically recovers from crashed/disconnected browsers or changed event loops.
    - Periodically recycles local browsers after `max_pages` to avoid memory creep.
    """

    def __init__(self, concurrency: int = 3, max_pages: int = 150):
        self._concurrency = max(1, concurrency)
        self._max_pages = max(0, max_pages)
        self._semaphore: Optional[asyncio.Semaphore] = None
        self._lock: Optional[asyncio.Lock] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._playwright: Any = None
        self._browser: Any = None
        self._backend_key: Optional[Tuple[str, str, Optional[str]]] = None
        self._pages_served: int = 0
        self._active_pages: int = 0

    def _ensure_loop_primitives(self) -> None:
        current_loop = asyncio.get_running_loop()
        if self._loop is not current_loop:
            # Event loop changed (e.g., multiple asyncio.run() calls in Python scripts).
            # Drop stale references without awaiting on the old closed loop.
            self._playwright = None
            self._browser = None
            self._backend_key = None
            self._pages_served = 0
            self._active_pages = 0
            self._loop = current_loop
            self._semaphore = asyncio.Semaphore(self._concurrency)
            self._lock = asyncio.Lock()

    @property
    def is_running(self) -> bool:
        try:
            return self._browser is not None and bool(self._browser.is_connected())
        except Exception:
            return False

    async def _close_unlocked(self) -> None:
        browser = self._browser
        pw = self._playwright
        self._browser = None
        self._playwright = None
        self._backend_key = None
        self._pages_served = 0
        if browser is not None:
            try:
                await browser.close()
            except Exception:
                pass
        if pw is not None:
            try:
                await pw.stop()
            except Exception:
                pass

    async def close(self) -> None:
        """Close the shared browser and Playwright/Patchright driver cleanly."""
        if self._loop is None:
            return
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._loop is not current_loop:
            self._playwright = None
            self._browser = None
            self._backend_key = None
            return
        if self._lock is not None:
            async with self._lock:
                await self._close_unlocked()

    async def _get_or_launch_browser(
        self,
        backend: str,
        resolved_cdp: Optional[str],
        launch_kwargs: Dict[str, Any],
    ) -> Tuple[Any, bool]:
        is_cdp = bool(resolved_cdp)
        proxy_server = (launch_kwargs.get("proxy") or {}).get("server") if isinstance(launch_kwargs.get("proxy"), dict) else None
        key = (backend, resolved_cdp or "", proxy_server)

        assert self._lock is not None
        async with self._lock:
            need_recycle = (
                self._max_pages > 0
                and self._pages_served >= self._max_pages
                and self._active_pages == 0
            )
            if self._browser is not None and (not self.is_running or self._backend_key != key or need_recycle):
                await self._close_unlocked()

            if self._browser is None:
                engine_fn, _ = _select_playwright_engine("patchright" if backend == "patchright" else "local")
                self._playwright = await engine_fn().start()
                if is_cdp:
                    self._browser = await self._playwright.chromium.connect_over_cdp(resolved_cdp)
                else:
                    self._browser = await self._playwright.chromium.launch(**launch_kwargs)
                self._backend_key = key
                self._pages_served = 0

            return self._browser, is_cdp

    async def fetch(
        self,
        url: str,
        cfg: ScraperConfig,
        wait: Optional[float] = None,
        user_agent: Optional[str] = None,
        proxy: Optional[Union[str, Dict[str, Any]]] = None,
        cdp_url: Optional[str] = None,
    ) -> Tuple[str, Optional[int], str, Optional[str]]:
        self._ensure_loop_primitives()
        resolved_cdp = cdp_url or cfg.cdp_url or os.getenv("LLM_READER_CDP_URL")
        backend = "cdp" if (resolved_cdp or cfg.browser_backend == "cdp") else cfg.browser_backend
        is_cdp = bool(resolved_cdp)
        method_label = "cdp" if is_cdp else ("patchright" if backend == "patchright" else "browser")

        if cfg.block_private_ips:
            try:
                await validate_url_ssrf_async(url, allow_private=False)
            except ValueError as e:
                return "", None, method_label, f"SSRF blocked: {e}"

        launch_kwargs, context_kwargs = build_browser_kwargs(cfg, user_agent=user_agent, proxy=proxy)
        assert self._semaphore is not None

        async with self._semaphore:
            self._active_pages += 1
            context = None
            owns_context = True
            try:
                browser, is_cdp = await self._get_or_launch_browser(
                    backend="patchright" if backend == "patchright" else ("cdp" if is_cdp else "local"),
                    resolved_cdp=resolved_cdp,
                    launch_kwargs=launch_kwargs,
                )
                if is_cdp and browser.contexts:
                    context = browser.contexts[0]
                    owns_context = False
                else:
                    context = await browser.new_context(**context_kwargs)
                    owns_context = True

                html, status_code, error = await fetch_page_with_context(context, url, cfg, wait=wait)
                self._pages_served += 1
                return html, status_code, method_label, error
            except Exception as e:
                # If browser crashed mid-request, reset so next request relaunches cleanly
                if not self.is_running and self._lock is not None:
                    async with self._lock:
                        await self._close_unlocked()
                return "", None, method_label, str(e)
            finally:
                self._active_pages = max(0, self._active_pages - 1)
                if owns_context and context is not None:
                    try:
                        await context.close()
                    except Exception:
                        pass


_SHARED_BROWSER_MANAGER: Optional[BrowserManager] = None


def get_shared_browser_manager(concurrency: int = 3, max_pages: int = 150) -> BrowserManager:
    """Return the process-wide lazy-initialized BrowserManager for Python library usage."""
    global _SHARED_BROWSER_MANAGER
    if _SHARED_BROWSER_MANAGER is None:
        _SHARED_BROWSER_MANAGER = BrowserManager(concurrency=concurrency, max_pages=max_pages)
    return _SHARED_BROWSER_MANAGER


async def close_shared_browser() -> None:
    """Close the process-wide shared BrowserManager (safe to call even if never started)."""
    global _SHARED_BROWSER_MANAGER
    if _SHARED_BROWSER_MANAGER is not None:
        await _SHARED_BROWSER_MANAGER.close()


async def _fetch_via_browser(
    url: str,
    cfg: ScraperConfig,
    wait: Optional[float] = None,
    user_agent: Optional[str] = None,
    proxy: Optional[Union[str, Dict[str, Any]]] = None,
    cdp_url: Optional[str] = None,
    browser_manager: Optional[BrowserManager] = None,
) -> Tuple[str, Optional[int], str, Optional[str]]:
    """Fetch HTML using local Playwright/Patchright or a remote CDP WebSocket URL."""
    if browser_manager is not None:
        return await browser_manager.fetch(
            url=url, cfg=cfg, wait=wait, user_agent=user_agent, proxy=proxy, cdp_url=cdp_url
        )
    if cfg.use_shared_browser:
        mgr = get_shared_browser_manager(
            concurrency=cfg.browser_concurrency,
            max_pages=cfg.browser_max_pages,
        )
        return await mgr.fetch(
            url=url, cfg=cfg, wait=wait, user_agent=user_agent, proxy=proxy, cdp_url=cdp_url
        )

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
        if inspect.iscoroutinefunction(html_fetcher):
            res = await html_fetcher(url)
        else:
            res = await asyncio.to_thread(html_fetcher, url)
            if inspect.isawaitable(res):
                res = await res
        if isinstance(res, tuple):
            html = res[0] or ""
            status = res[1] if len(res) > 1 else None
            return html, status, "custom", None
        return str(res or ""), 200 if res else None, "custom", None
    except Exception as e:
        return "", None, "custom", str(e)


async def should_use_external_fallback(
    html: str,
    status_code: Optional[int],
    error: Optional[str],
) -> bool:
    """Return True if a standard fetch failed, returned an HTTP error, or hit a JS/anti-bot block."""
    if error and error.startswith("SSRF blocked"):
        return False
    if error or not html or not html.strip():
        return True
    if status_code is not None and status_code >= 400:
        return True
    fallback_needed, _ = await asyncio.to_thread(needs_browser_fallback, html, status_code)
    return fallback_needed


async def fetch_page_details(
    url: str,
    wait: Optional[float] = None,
    user_agent: Optional[str] = None,
    proxy: Optional[Union[str, Dict[str, Any]]] = None,
    config: Optional[Union[ScraperConfig, Dict[str, Any], str]] = None,
    fetch_mode: Optional[str] = None,
    cdp_url: Optional[str] = None,
    html_fetcher: Optional[Union[str, Callable[..., Any]]] = None,
    external_fetch_mode: Optional[str] = None,
    use_shared_browser: Optional[bool] = None,
    browser_manager: Optional[BrowserManager] = None,
) -> Tuple[str, Optional[int], str, Optional[str]]:
    """
    Fetch raw HTML for a URL using the configured strategy:
      - Custom `html_fetcher` if provided (`external_fetch_mode="only"` or `"fallback"`)
      - `fetch_mode="http"`: curl_cffi HTTP only
      - `fetch_mode="browser"`: Playwright/Patchright/CDP directly
      - `fetch_mode="auto"` (default): HTTP first, automatic browser fallback if JS/challenge detected

    Returns:
        Tuple[str, Optional[int], str, Optional[str]]: (html, status_code, fetch_method, error)
    """
    cfg = load_config(config)
    if use_shared_browser is not None:
        cfg.use_shared_browser = use_shared_browser
    mode = (fetch_mode or cfg.fetch_mode or "auto").lower()
    resolved_fetcher = resolve_html_fetcher(cfg, html_fetcher=html_fetcher)
    ext_mode = resolve_external_fetch_mode(cfg, external_fetch_mode=external_fetch_mode)

    if resolved_fetcher is not None and ext_mode == "only":
        if cfg.block_private_ips:
            try:
                await validate_url_ssrf_async(url, allow_private=False)
            except ValueError as e:
                return "", None, "custom", f"SSRF blocked: {e}"
        return await _call_custom_fetcher(resolved_fetcher, url)

    rotator = _get_proxy_rotator(cfg, proxy=proxy)
    chosen_proxy = rotator.next()

    if mode == "http":
        html, status, err = await fetch_page_http(url, cfg, user_agent=user_agent, proxy=chosen_proxy)
        # Retry once with next proxy if multiple proxies exist and request failed
        if (err and not err.startswith("SSRF blocked")) or status in CHALLENGE_STATUS_CODES:
            if len(rotator) > 1 and not (err and err.startswith("SSRF blocked")):
                html, status, err = await fetch_page_http(url, cfg, user_agent=user_agent, proxy=rotator.next())
        result = (html, status, "http", err)
    elif mode == "browser":
        result = await _fetch_via_browser(
            url, cfg, wait=wait, user_agent=user_agent, proxy=chosen_proxy, cdp_url=cdp_url, browser_manager=browser_manager
        )
    else:
        # Default: "auto" (HTTP first -> browser fallback)
        result = None
        if CurlAsyncSession is not None:
            html, status, err = await fetch_page_http(url, cfg, user_agent=user_agent, proxy=chosen_proxy)
            if err and err.startswith("SSRF blocked"):
                return "", status, "http", err
            if not err:
                fallback_needed, _ = await asyncio.to_thread(needs_browser_fallback, html, status)
                if not fallback_needed:
                    result = (html, status, "http", None)
            elif len(rotator) > 1:
                # Try another proxy via HTTP before spinning up a browser
                html2, status2, err2 = await fetch_page_http(url, cfg, user_agent=user_agent, proxy=rotator.next())
                if err2 and err2.startswith("SSRF blocked"):
                    return "", status2, "http", err2
                if not err2:
                    fallback_needed, _ = await asyncio.to_thread(needs_browser_fallback, html2, status2)
                    if not fallback_needed:
                        result = (html2, status2, "http", None)

        if result is None:
            result = await _fetch_via_browser(
                url,
                cfg,
                wait=wait,
                user_agent=user_agent,
                proxy=rotator.next() or chosen_proxy,
                cdp_url=cdp_url,
                browser_manager=browser_manager,
            )

    if resolved_fetcher is not None and ext_mode == "fallback":
        r_html, r_status, r_method, r_err = result
        if await should_use_external_fallback(r_html, r_status, r_err):
            ext_html, ext_status, ext_method, ext_err = await _call_custom_fetcher(resolved_fetcher, url)
            if ext_html or not ext_err:
                return ext_html, ext_status, ext_method, ext_err
            return ext_html or r_html, ext_status or r_status, ext_method, ext_err or r_err

    return result


async def get_page_source(
    url: str,
    wait: Optional[float] = None,
    user_agent: Optional[str] = None,
    proxy: Optional[Union[str, Dict[str, Any]]] = None,
    config: Optional[Union[ScraperConfig, Dict[str, Any], str]] = None,
    fetch_mode: Optional[str] = None,
    cdp_url: Optional[str] = None,
    html_fetcher: Optional[Union[str, Callable[..., Any]]] = None,
    external_fetch_mode: Optional[str] = None,
    use_shared_browser: Optional[bool] = None,
    browser_manager: Optional[BrowserManager] = None,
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
            external_fetch_mode=external_fetch_mode,
            use_shared_browser=use_shared_browser,
            browser_manager=browser_manager,
        )
        if error and not html:
            print("Error while getting page source: ", error)
            return ""
        return html
    except Exception as e:
        print("Error while getting page source: ", str(e))
        return ""
