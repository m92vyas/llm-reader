# SPDX-License-Identifier: MIT

import importlib
import importlib.util
import json
import os
import random
import sys
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Union
from urllib.parse import quote, urlsplit

try:
    import yaml
    HAS_YAML = True
except ImportError:
    HAS_YAML = False


def parse_proxy(proxy: Optional[Union[str, Dict[str, Any]]] = None) -> Optional[Dict[str, str]]:
    """
    Normalizes a proxy URL string, dictionary, or environment variable into Playwright format.

    Accepts:
      - "http://user:pass@host:port" or "http://host:port" or "socks5://host:port"
      - {"server": "http://host:port", "username": "...", "password": "..."}
      - Environment variable LLM_READER_PROXY / HTTPS_PROXY / HTTP_PROXY
    """
    if not proxy:
        proxy = os.getenv("LLM_READER_PROXY") or os.getenv("HTTPS_PROXY") or os.getenv("HTTP_PROXY")

    if not proxy:
        return None

    if isinstance(proxy, dict):
        config: Dict[str, str] = {}
        server = proxy.get("server") or proxy.get("url")
        if server:
            config["server"] = str(server)
        if proxy.get("username"):
            config["username"] = str(proxy["username"])
        if proxy.get("password"):
            config["password"] = str(proxy["password"])
        if proxy.get("bypass"):
            config["bypass"] = str(proxy["bypass"])
        return config if "server" in config else None

    if isinstance(proxy, str):
        parsed = urlsplit(proxy.strip())
        if not parsed.hostname:
            return None

        server_netloc = parsed.hostname
        if parsed.port:
            server_netloc += f":{parsed.port}"

        server_scheme = parsed.scheme or "http"
        config = {"server": f"{server_scheme}://{server_netloc}"}

        if parsed.username:
            config["username"] = parsed.username
        if parsed.password:
            config["password"] = parsed.password

        return config

    return None


def proxy_dict_to_url(proxy_cfg: Optional[Dict[str, str]]) -> Optional[str]:
    """Convert a normalized Playwright-style proxy dict into a URL string for HTTP clients."""
    if not proxy_cfg or not proxy_cfg.get("server"):
        return None
    server = proxy_cfg["server"]
    username = proxy_cfg.get("username")
    password = proxy_cfg.get("password")
    if not username:
        return server

    parsed = urlsplit(server)
    auth = quote(username, safe="")
    if password is not None:
        auth += f":{quote(password, safe='')}"
    scheme = parsed.scheme or "http"
    host = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port else ""
    return f"{scheme}://{auth}@{host}{port}"


def parse_proxy_list(
    proxy: Optional[Union[str, Dict[str, Any], List[Union[str, Dict[str, Any]]]]] = None,
    proxies: Optional[List[Union[str, Dict[str, Any]]]] = None,
) -> List[Dict[str, str]]:
    """
    Normalize single proxy, list of proxies, or LLM_READER_PROXIES env var
    into a deduplicated list of Playwright-compatible proxy dicts.
    """
    candidates: List[Union[str, Dict[str, Any]]] = []

    if isinstance(proxy, list):
        candidates.extend(proxy)
    elif proxy is not None:
        candidates.append(proxy)

    if proxies:
        candidates.extend(proxies)

    if not candidates:
        env_multi = os.getenv("LLM_READER_PROXIES")
        if env_multi:
            candidates.extend(p.strip() for p in env_multi.split(",") if p.strip())
        else:
            single = parse_proxy(None)
            return [single] if single else []

    normalized: List[Dict[str, str]] = []
    seen = set()
    for item in candidates:
        parsed = parse_proxy(item) if not isinstance(item, dict) else parse_proxy(item)
        if not parsed:
            continue
        key = (parsed.get("server", ""), parsed.get("username", ""), parsed.get("password", ""))
        if key not in seen:
            seen.add(key)
            normalized.append(parsed)

    return normalized


class ProxyRotator:
    """Thread-safe round-robin or random proxy rotator."""

    def __init__(
        self,
        proxies: List[Union[str, Dict[str, Any]]],
        strategy: str = "round_robin",
    ):
        self._proxies: List[Dict[str, str]] = parse_proxy_list(proxies=proxies)
        self._strategy = strategy if strategy in ("round_robin", "random") else "round_robin"
        self._index = 0
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._proxies)

    def next(self) -> Optional[Dict[str, str]]:
        """Return the next proxy dict, or None if no proxies are configured."""
        if not self._proxies:
            return None
        with self._lock:
            if self._strategy == "random":
                return random.choice(self._proxies)
            proxy = self._proxies[self._index % len(self._proxies)]
            self._index += 1
            return proxy


@dataclass
class ReadResult:
    """Structured result returned by `read_url()`."""

    url: str
    title: str = ""
    text: str = ""
    markdown: str = ""
    links: List[str] = field(default_factory=list)
    status_code: Optional[int] = None
    fetch_method: str = ""  # "http" | "browser" | "patchright" | "cdp" | "custom"
    error: Optional[str] = None


@dataclass
class ScraperConfig:
    """Configuration for fetching, proxying, browser fallback, bandwidth saving, and text extraction."""

    # Proxy Configuration
    proxy: Optional[Union[str, Dict[str, Any], List[Union[str, Dict[str, Any]]]]] = None
    proxies: List[Union[str, Dict[str, Any]]] = field(default_factory=list)
    proxy_rotation: str = "round_robin"  # "round_robin" | "random"

    # Fetch Strategy & Remote Browser Options
    fetch_mode: str = "auto"         # "auto" (HTTP first -> browser fallback) | "http" | "browser"
    browser_backend: str = "local"   # "local" (playwright) | "patchright" | "cdp"
    cdp_url: Optional[str] = None    # Remote CDP WebSocket URL (or LLM_READER_CDP_URL env var)
    html_fetcher: Optional[Union[str, Callable[..., Any]]] = None  # Custom fetcher callable or "path/to/file.py:func" / "module:func"
    external_fetch_mode: str = "only"  # "only" (always use html_fetcher) | "fallback" (try fetch_mode first, then html_fetcher)
    use_shared_browser: bool = False # Reuse a lazy-initialized shared BrowserManager across calls
    browser_concurrency: int = 3     # Max concurrent browser pages when using shared BrowserManager
    browser_max_pages: int = 150     # Recycle shared browser after N pages (0 = never)
    impersonate: str = "chrome"      # TLS fingerprint for curl_cffi HTTP client
    http_timeout: float = 15.0       # HTTP request timeout in seconds
    max_html_bytes: int = 10_000_000 # Max HTTP response size in bytes (0 = unlimited)
    block_private_ips: bool = False  # Block private/loopback/link-local IPs (SSRF protection)

    # Browser & Anti-Bot Fingerprint
    headless: bool = True
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    )
    viewport: Optional[Dict[str, int]] = field(default_factory=lambda: {"width": 1920, "height": 1080})
    locale: Optional[str] = None
    timezone_id: Optional[str] = None

    # Performance & Bandwidth Saving
    block_images: bool = False       # Default False so full image rendering is preserved; inspects data-src if True
    block_media: bool = True         # Blocks heavy video/audio streams (.mp4, .webm, .mp3)
    block_fonts: bool = True         # Blocks web fonts (.woff, .woff2) to save bandwidth
    block_trackers: bool = True      # Blocks ads and analytics scripts (GTM, FB Pixel, etc.)

    # Navigation Strategy
    timeout: int = 30000             # Page timeout in milliseconds
    wait_until: str = "load"         # 'load', 'domcontentloaded', or 'networkidle'
    post_load_wait: float = 1.5      # Extra pause in seconds after load
    scroll_down: bool = True         # Scroll down to trigger lazy loading
    scroll_times: int = 1            # How many PageDown scrolls to perform

    # Content & HTML Cleaning (Token Reduction)
    html_parser: str = "lxml"
    output_format: str = "text"      # "text" (inscriptis layout) | "markdown"
    markdown_citations: bool = False # Convert inline links to numbered [n] + References section
    sanitize_for_llm: bool = True    # Strip hidden prompt-injection elements & zero-width chars
    keep_images: bool = True
    remove_svg_image: bool = True
    remove_gif_image: bool = True
    remove_image_types: List[str] = field(default_factory=list)
    keep_webpage_links: bool = True
    remove_script_tag: bool = True
    remove_style_tag: bool = True
    remove_header_footer: bool = False  # Set True to strip <header>, <footer>, <nav>, <aside>
    remove_tags: List[str] = field(default_factory=list)
    extract: bool = False

    # Context window truncation (default None / 0: no truncation)
    max_characters: Optional[int] = None

    # Crawling Configuration
    max_depth: int = 2
    crawl_limit: int = 100
    same_domain_only: bool = True
    include_subdomains: bool = False
    include_keywords: List[str] = field(default_factory=list)
    exclude_keywords: List[str] = field(default_factory=list)
    include_paths: List[str] = field(default_factory=list)
    exclude_paths: List[str] = field(default_factory=list)
    max_concurrency: int = 5
    max_retries: int = 2
    retry_backoff: float = 1.0
    request_delay: float = 0.0

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ScraperConfig":
        """Build ScraperConfig from a flattened or nested dictionary."""
        merged: Dict[str, Any] = {}

        # Allow nested structure (proxy.*, fetch.*, browser.*, performance.*, navigation.*, content.*, crawl.*)
        sections = ["proxy", "fetch", "browser", "performance", "navigation", "content", "crawl"]
        for section in sections:
            if section in data and isinstance(data[section], dict):
                merged.update(data[section])

        # Overwrite with top-level keys if any
        for k, v in data.items():
            if k not in ("fetch", "browser", "performance", "navigation", "content", "crawl"):
                merged[k] = v

        valid_fields = set(cls.__dataclass_fields__.keys())
        filtered = {k: v for k, v in merged.items() if k in valid_fields}
        return cls(**filtered)


def load_config(config_source: Optional[Union[ScraperConfig, Dict[str, Any], str]] = None) -> ScraperConfig:
    """
    Loads ScraperConfig with fallback priority:
      1. Provided ScraperConfig instance or dictionary
      2. File path passed directly (or in LLM_READER_CONFIG env var)
      3. Default files in working directory: 'llm_reader.yaml', 'llm_reader.yml', 'llm_reader.json'
      4. Default ScraperConfig()
    """
    if isinstance(config_source, ScraperConfig):
        return config_source

    if isinstance(config_source, dict):
        return ScraperConfig.from_dict(config_source)

    target_file = None
    if isinstance(config_source, str) and os.path.isfile(config_source):
        target_file = config_source
    else:
        env_config = os.getenv("LLM_READER_CONFIG")
        if env_config and os.path.isfile(env_config):
            target_file = env_config
        else:
            candidates = ["llm_reader.yaml", "llm_reader.yml", "llm_reader.json", ".llm_reader.json"]
            for cand in candidates:
                if os.path.isfile(cand):
                    target_file = cand
                    break

    if target_file:
        try:
            with open(target_file, "r", encoding="utf-8") as f:
                if (target_file.endswith(".yaml") or target_file.endswith(".yml")) and HAS_YAML:
                    data = yaml.safe_load(f) or {}
                else:
                    data = json.load(f) or {}
                return ScraperConfig.from_dict(data)
        except Exception as e:
            print(f"Warning: Failed to load config from {target_file}: {e}")

    return ScraperConfig()


def load_html_fetcher(spec: Union[str, Callable[..., Any]]) -> Callable[..., Any]:
    """
    Load a custom HTML fetcher from a callable or a `'path/to/file.py:func'` / `'module.path:func'` string.
    """
    if callable(spec):
        return spec

    if not isinstance(spec, str) or ":" not in spec:
        raise ValueError(
            "html_fetcher must be a callable or a 'path/to/file.py:function' / 'module.path:function' string."
        )

    target, func_name = (part.strip() for part in spec.rsplit(":", 1))
    if not target or not func_name:
        raise ValueError(f"Invalid html_fetcher spec: {spec!r}. Expected 'target:function_name'.")

    is_file_target = (
        target.endswith(".py")
        or os.path.sep in target
        or "/" in target
        or os.path.isfile(target)
    )

    if is_file_target:
        abs_path = os.path.abspath(target)
        if not os.path.isfile(abs_path):
            raise FileNotFoundError(f"Custom html_fetcher file not found: {abs_path}")
        mod_name = f"_llm_reader_custom_fetcher_{abs(hash(abs_path))}"
        mod_spec = importlib.util.spec_from_file_location(mod_name, abs_path)
        if mod_spec is None or mod_spec.loader is None:
            raise ImportError(f"Could not load Python module from: {abs_path}")
        mod = importlib.util.module_from_spec(mod_spec)
        sys.modules[mod_name] = mod
        mod_spec.loader.exec_module(mod)
    else:
        mod = importlib.import_module(target)

    fn = getattr(mod, func_name, None)
    if fn is None or not callable(fn):
        raise AttributeError(f"Callable '{func_name}' not found in '{target}'.")
    return fn


def resolve_html_fetcher(
    cfg: ScraperConfig,
    html_fetcher: Optional[Union[str, Callable[..., Any]]] = None,
) -> Optional[Callable[..., Any]]:
    """Resolve custom HTML fetcher from explicit arg, ScraperConfig, or LLM_READER_HTML_FETCHER env var."""
    source = html_fetcher if html_fetcher is not None else (cfg.html_fetcher or os.getenv("LLM_READER_HTML_FETCHER"))
    if source is None or (isinstance(source, str) and not source.strip()):
        return None
    return load_html_fetcher(source)


def resolve_external_fetch_mode(
    cfg: ScraperConfig,
    external_fetch_mode: Optional[str] = None,
) -> str:
    """Resolve external fetch mode ('only' or 'fallback') from arg, env, or ScraperConfig."""
    raw = external_fetch_mode or os.getenv("LLM_READER_EXTERNAL_FETCH_MODE") or cfg.external_fetch_mode or "only"
    mode = str(raw).strip().lower()
    return mode if mode in ("only", "fallback") else "only"
