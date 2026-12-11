# `llm-reader` Documentation

Welcome to the central documentation for **`llm-reader`** (`url_to_llm_text`). Use this page as the main reference for all web scraping, HTML-to-LLM processing, and configuration parameters, or jump directly to a specialized guide below.

---

## Documentation Guides

| Guide | Description |
| :--- | :--- |
| **[README](../README.md)** | Installation, quick start, end-to-end LLM extraction example, and proxy setup |
| **[Command Line Interface (CLI)](CLI.md)** | `read`, `crawl`, `browser setup`/`status`, `config init`/`show`, `server`, and `mcp` CLI commands and flags |
| **[Browser Options & Concurrency](BROWSER_OPTIONS.md)** | `fetch_mode` (`auto` / `http` / `browser`), local Playwright/Patchright, remote CDP, custom `html_fetcher`, RAM & concurrency sizing |
| **[Website Crawling Guide](CRAWLING.md)** | Multi-page BFS crawling with `crawl_url`, depth/limit controls, keyword & regex filters, retries, and concurrency |
| **[Self-Hosted Server Guide](SERVER.md)** | FastAPI + Uvicorn server, Docker setup, `/read`, `/r/{url}`, `/crawl`, `/crawl/stream`, `/health` endpoints, caching, and SSRF protection |
| **[Cost-Effective Alternatives](Cheaper_Alternative.md)** | Pay-as-you-go HTML fetching (e.g., Scrappey) paired with `get_processed_text` |

---

## Core Python API

```python
from url_to_llm_text import (
    url_to_llm_text,
    read_url,
    crawl_url,
    get_page_source,
    get_processed_text,
    ScraperConfig,
    load_config,
)
```

| Function | Purpose | Returns |
| :--- | :--- | :--- |
| `await url_to_llm_text(url, ...)` | Fetch a URL and return clean LLM-ready text or Markdown | `str` |
| `await read_url(url, ...)` | Fetch a URL and return structured output (`text`, `markdown`, `title`, `links`, metadata) | `ReadResult` |
| `await get_page_source(url, ...)` | Fetch raw HTML using HTTP-first + automatic browser fallback | `str` |
| `await fetch_page_details(url, ...)` | Fetch raw HTML along with HTTP status, fetch method, and error details | `Tuple[str, Optional[int], str, Optional[str]]` |
| `await get_processed_text(page_source, base_url, ...)` | Convert raw HTML into clean LLM-ready text or Markdown | `str` |
| `await get_processed_text_and_links(page_source, base_url, ...)` | Convert raw HTML and also return all discovered absolute hyperlinks | `Tuple[str, List[str]]` |
| `await crawl_url(base_url, ...)` | Crawl a website via BFS and process every discovered page (see [CRAWLING.md](CRAWLING.md)) | `Dict[str, Any]` |

---

## Web Scraping & Processing Parameters

### 1. Target & Fetching Parameters (`url_to_llm_text`, `read_url`, `get_page_source`)

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `url` | `str` | *Required* | Target URL to scrape. |
| `fetch_mode` | `str` | `"auto"` | `"auto"` (fast TLS-impersonated HTTP first with automatic browser fallback), `"http"` (HTTP only, no browser), or `"browser"` (always render in browser). |
| `wait` | `float` | `1.5` | Extra wait time in seconds after page load in browser mode (overrides `post_load_wait` in config). |
| `user_agent` | `str` | Chrome 128 UA | Custom `User-Agent` header string. |
| `proxy` | `str \| dict \| list` | `None` | Proxy URL (`"http://user:pass@host:port"` or `"socks5://..."`), Playwright-style dict (`{"server", "username", "password", "bypass"}`), or a list of proxies for automatic rotation. |
| `cdp_url` | `str` | `None` | Remote Chrome DevTools Protocol (CDP) WebSocket URL for connecting to an external headless browser (or set `LLM_READER_CDP_URL`). |
| `html_fetcher` | `Callable` | `None` | Custom sync or async callable `fn(url) -> html` to plug in external scraping APIs. |
| `use_shared_browser` | `bool` | `False` | Reuse a lazy-initialized shared `BrowserManager` across calls instead of launching a new browser per request. |
| `browser_manager` | `BrowserManager` | `None` | Explicit `BrowserManager` instance to use for browser requests. |
| `config` | `ScraperConfig \| dict \| str` | `None` | `ScraperConfig` instance, dictionary, or path to a YAML/JSON config file. |

### 2. HTML Cleaning & Token-Optimization Parameters (`url_to_llm_text`, `read_url`, `get_processed_text`)

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `keep_images` | `bool` | `True` | Keep image links (including lazy-loaded `data-src` / `srcset` URLs). Set `False` to remove image links when not needed, saving LLM tokens. |
| `remove_svg_image` | `bool` | `True` | Remove `.svg` image links. Usually `.svg` icons/assets are not needed while scraping. |
| `remove_gif_image` | `bool` | `True` | Remove `.gif` image links. Usually `.gif` files are not needed while scraping. |
| `remove_image_types` | `List[str]` | `[]` | Additional image extensions to exclude, e.g. `['.png', '.jpg', '.webp']`. |
| `keep_webpage_links` | `bool` | `True` | Keep webpage hyperlinks (`<a href>`). Set `False` when links are not required to reduce input token count. |
| `remove_script_tag` | `bool` | `True` | Remove `<script>` tags from HTML before extraction. |
| `remove_style_tag` | `bool` | `True` | Remove `<style>` tags from HTML before extraction. |
| `remove_tags` | `List[str]` | `[]` | List of additional HTML tags to remove, e.g. `['iframe', 'form']`. |
| `remove_header_footer` | `bool` | `False` | Strip `<header>`, `<footer>`, `<nav>`, and `<aside>` elements to remove navigation boilerplate and save LLM tokens. |
| `html_parser` | `str` | `"lxml"` | BeautifulSoup parser backend (e.g., `"lxml"`, `"html.parser"`). |
| `output_format` | `str` | `"text"` | Output format for `url_to_llm_text` and `get_processed_text`: `"text"` (layout-preserving via `inscriptis`) or `"markdown"` (clean ATX Markdown). |
| `markdown_citations` | `bool` | `False` | When `output_format="markdown"` (and `keep_webpage_links=True`), convert inline `[label](url)` links into numbered `[n]` citations with a `## References` section. |
| `sanitize_for_llm` | `bool` | `True` | Strip hidden HTML elements (`display:none`, `visibility:hidden`, `opacity:0`, `font-size:0`, `hidden`, `aria-hidden="true"`, comments, `<template>`, `<noscript>`) and zero-width/directional Unicode characters to mitigate prompt injection. |
| `max_characters` | `int` | `None` | Maximum character count of the returned text (`None` or `0` for unlimited). |
| `extract` | `bool` | `False` | Available on `get_processed_text`: if `True`, extracts raw text directly without link/image formatting. |
| `formats` | `Tuple[str, ...]` | `("text", "markdown")` | Available on `read_url` only: choose which output formats to populate on `ReadResult` (e.g., `("markdown",)`). |

### 3. `ReadResult` Fields (Returned by `read_url`)

| Field | Type | Description |
| :--- | :--- | :--- |
| `url` | `str` | Target URL. |
| `title` | `str` | Extracted `<title>` text (if present). |
| `text` | `str` | Layout-preserving plain text output (when `"text"` is in `formats`). |
| `markdown` | `str` | Clean Markdown output (when `"markdown"` is in `formats`). |
| `links` | `List[str]` | All discovered absolute hyperlinks on the page. |
| `status_code` | `Optional[int]` | HTTP status code (if available). |
| `fetch_method` | `str` | Method used: `"http"`, `"browser"`, `"patchright"`, `"cdp"`, or `"custom"`. |
| `error` | `Optional[str]` | Error message if fetching/processing failed, otherwise `None`. |

---

## Configuration (`ScraperConfig` & `llm_reader.yaml`)

`load_config()` resolves configuration in the following priority order:
1. Explicit `ScraperConfig` instance or `dict` passed via `config=...`
2. File path passed via `config="path/to/config.yaml"` or `LLM_READER_CONFIG` environment variable
3. Auto-discovered file in the working directory: `llm_reader.yaml`, `llm_reader.yml`, `llm_reader.json`, or `.llm_reader.json`
4. Built-in `ScraperConfig()` defaults

See [`llm_reader.example.yaml`](../llm_reader.example.yaml) for a ready-to-copy template.

### Additional `ScraperConfig` Options (Beyond Direct Function Arguments)

| Section | Key | Type | Default | Description |
| :--- | :--- | :--- | :--- | :--- |
| `proxy` | `proxies` | `List[str \| dict]` | `[]` | List of proxies for rotation. |
| `proxy` | `proxy_rotation` | `str` | `"round_robin"` | Proxy rotation strategy: `"round_robin"` or `"random"`. |
| `fetch` | `browser_backend` | `str` | `"local"` | Browser engine: `"local"` (Playwright), `"patchright"`, or `"cdp"`. |
| `fetch` | `browser_concurrency` | `int` | `3` | Max concurrent browser pages when using the shared `BrowserManager`. |
| `fetch` | `browser_max_pages` | `int` | `150` | Recycle shared browser after N pages (`0` = never). |
| `fetch` | `impersonate` | `str` | `"chrome"` | Browser TLS fingerprint used by `curl_cffi` in HTTP mode. |
| `fetch` | `http_timeout` | `float` | `15.0` | HTTP request timeout in seconds. |
| `fetch` | `max_html_bytes` | `int` | `10_000_000` | Maximum HTTP response size in bytes (`0` = unlimited). |
| `fetch` | `block_private_ips` | `bool` | `False` | Block private, loopback, and link-local IPs (SSRF protection). |
| `browser` | `headless` | `bool` | `True` | Run browser in headless mode. |
| `browser` | `viewport` | `dict` | `{"width": 1920, "height": 1080}` | Browser viewport dimensions. |
| `browser` | `locale` | `str` | `None` | Browser locale (e.g. `"en-US"`). Match to proxy region to reduce bot detection. |
| `browser` | `timezone_id` | `str` | `None` | Browser timezone (e.g. `"America/New_York"`). |
| `performance` | `block_images` | `bool` | `False` | Abort image downloads in browser mode to save proxy bandwidth (`data-src` URLs are still extracted). |
| `performance` | `block_media` | `bool` | `True` | Block heavy video/audio streams (`.mp4`, `.webm`, `.mp3`). |
| `performance` | `block_fonts` | `bool` | `True` | Block web fonts (`.woff`, `.woff2`) to save bandwidth. |
| `performance` | `block_trackers` | `bool` | `True` | Block ads and analytics trackers (GTM, FB Pixel, etc.). |
| `navigation` | `timeout` | `int` | `30000` | Browser page navigation timeout in milliseconds. |
| `navigation` | `wait_until` | `str` | `"load"` | Playwright wait condition: `"load"`, `"domcontentloaded"`, or `"networkidle"`. |
| `navigation` | `post_load_wait` | `float` | `1.5` | Extra pause in seconds after page load. |
| `navigation` | `scroll_down` | `bool` | `True` | Scroll down after load to trigger lazy-loaded content. |
| `navigation` | `scroll_times` | `int` | `1` | Number of `PageDown` scrolls to perform. |
| `crawl` | *(all crawl keys)* | — | — | See **[Website Crawling Guide](CRAWLING.md)** for `max_depth`, `crawl_limit`, `same_domain_only`, `include_subdomains`, `include_keywords`, `exclude_keywords`, `include_paths`, `exclude_paths`, `max_concurrency`, `max_retries`, `retry_backoff`, and `request_delay`. |

---

## Environment Variables

| Variable | Description |
| :--- | :--- |
| `LLM_READER_PROXY` | Default single proxy URL (falls back to `HTTPS_PROXY` / `HTTP_PROXY`). |
| `LLM_READER_PROXIES` | Comma-separated list of proxy URLs for automatic rotation. |
| `LLM_READER_CDP_URL` | Default remote CDP WebSocket URL when `cdp_url` is not passed explicitly. |
| `LLM_READER_CONFIG` | Path to a YAML or JSON `ScraperConfig` file. |
