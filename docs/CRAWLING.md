# Website Crawling Guide (`crawl_url`)

`llm-reader` provides an asynchronous `crawl_url` function to crawl a website starting from a `base_url` using breadth-first search (BFS) and return LLM-ready text for every discovered page—along with any URLs that failed.

It reuses a single Playwright Chromium browser/context across pages, supports bounded concurrency, retries transient failures with exponential backoff, and accepts **all** single-page `url_to_llm_text` parameters (including `proxy`, `user_agent`, `wait`, HTML cleaning, and `config`).

---

## Quick Start

```python
import asyncio
from url_to_llm_text import crawl_url

async def main():
    output = await crawl_url(
        base_url="https://example.com",
        max_depth=2,
        crawl_limit=50,
        max_concurrency=5,
        remove_header_footer=True,
    )

    print(f"Crawled {len(output['results'])} pages")
    print(f"Failed {len(output['failed_urls'])} URLs")

    for page in output["results"]:
        print(f"[depth={page['depth']}] {page['url']} ({len(page['text'])} chars)")

    for err in output["failed_urls"]:
        print(f"FAILED {err['url']}: {err['error']} (status={err['status']})")

asyncio.run(main())
```

---

## Return Format

`crawl_url` returns a dictionary with two keys:

```python
{
    "results": [
        {
            "url": "https://example.com/",
            "depth": 0,
            "status": 200,
            "text": "..."
        },
        ...
    ],
    "failed_urls": [
        {
            "url": "https://example.com/broken",
            "depth": 1,
            "status": 404,
            "error": "HTTP 404"
        },
        ...
    ]
}
```

* **`results`**: Successfully crawled and parsed pages with `url`, `depth`, HTTP `status`, and cleaned `text`.
* **`failed_urls`**: URLs that could not be fetched or yielded empty content after retries, including `url`, `depth`, `status` (if an HTTP response was received), and `error`.

---

## Parameters

### Crawl Control & Filtering

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `base_url` | `str` | *(required)* | Starting URL for the crawl (`http://` or `https://`). |
| `max_depth` | `int` | `2` (config) | Maximum link depth to follow from `base_url`. `0` crawls only `base_url`. |
| `crawl_limit` | `int` | `100` (config) | Maximum number of successfully crawled pages to collect. |
| `include_parent_url` | `bool` | `True` (config `same_domain_only`) | Include links on the same host as `base_url`. |
| `include_subdomains` | `bool` | `False` (config) | When `include_parent_url=True`, also allow subdomains of `base_url`'s host. |
| `include_keyword` | `List[str]` | `[]` | Additional substrings; URLs containing any keyword are eligible to crawl. |
| `exclude_keyword` | `List[str]` | `[]` | Substrings; any matching URL is excluded (takes precedence over includes). |
| `include_path` | `List[str]` | `[]` | Regex patterns; URLs matching any pattern are eligible to crawl. |
| `exclude_path` | `List[str]` | `[]` | Regex patterns; any matching URL is excluded (takes precedence over includes). |
| `max_concurrency` | `int` | `5` (config) | Maximum number of concurrent browser tabs fetching pages at once. |
| `max_retries` | `int` | `2` (config) | Number of retry attempts for transient errors (timeouts, empty HTML, HTTP `429`/`5xx`). |
| `retry_backoff` | `float` | `1.0` (config) | Base delay in seconds for exponential backoff (`retry_backoff * 2**attempt + jitter`). |
| `request_delay` | `float` | `0.0` (config) | Optional delay in seconds before each page request for polite crawling. |
| `on_page` | `Callable` | `None` | Optional sync or async callback invoked with each result dict as soon as it completes. |

### Single-Page & Proxy Parameters (Full Parity with `url_to_llm_text`)

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `wait` | `float` | `config.post_load_wait` (`1.5`) | Extra seconds to wait after page load. |
| `user_agent` | `str` | `config.user_agent` | Custom `User-Agent` header. |
| `proxy` | `str \| dict` | `config.proxy` / env | Proxy URL (`"http://user:pass@host:port"`) or Playwright proxy dict. Also reads `LLM_READER_PROXY` / `HTTPS_PROXY` / `HTTP_PROXY`. |
| `html_parser` | `str` | `config.html_parser` (`"lxml"`) | BeautifulSoup parser (`"lxml"`, `"html.parser"`, etc.). |
| `keep_images` | `bool` | `True` | Keep image URLs in output text (supports lazy-loaded `data-src` / `srcset`). |
| `remove_svg_image` | `bool` | `True` | Strip `.svg` image links. |
| `remove_gif_image` | `bool` | `True` | Strip `.gif` image links. |
| `remove_image_types` | `List[str]` | `[]` | Additional image extensions/substrings to strip (e.g. `[".webp"]`). |
| `keep_webpage_links` | `bool` | `True` | Keep anchor link text and URLs in the extracted output. |
| `remove_script_tag` | `bool` | `True` | Remove `<script>` tags before extraction. |
| `remove_style_tag` | `bool` | `True` | Remove `<style>` tags before extraction. |
| `remove_header_footer` | `bool` | `False` | Remove `<header>`, `<footer>`, `<nav>`, and `<aside>` tags to reduce noise and tokens. |
| `remove_tags` | `List[str]` | `[]` | Additional HTML tag names to strip (e.g. `["noscript", "iframe"]`). |
| `extract` | `bool` | `False` | If `True`, extract raw text via BeautifulSoup instead of `inscriptis` + markdown tables. |
| `max_characters` | `int` | `None` | Maximum characters per page output (`None` or `0` for unlimited). |
| `config` | `ScraperConfig \| dict \| str` | `None` | `ScraperConfig` instance, dictionary, or path to a YAML/JSON config file. |

---

## Using with Proxies & Streaming Callback

```python
import asyncio
import json
from url_to_llm_text import crawl_url

async def save_page(page):
    with open("crawled_pages.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(page) + "\n")

async def main():
    output = await crawl_url(
        base_url="https://example.com/docs",
        max_depth=2,
        crawl_limit=30,
        include_path=[r"/docs/"],
        exclude_keyword=["login", "signup"],
        proxy="http://login:password@11.55.11.0:49353",
        remove_header_footer=True,
        on_page=save_page,
    )
    print("Done:", len(output["results"]), "ok,", len(output["failed_urls"]), "failed")

asyncio.run(main())
```

---

## Configuration via `llm_reader.yaml`

You can configure crawl defaults in `llm_reader.yaml` (see [`llm_reader.example.yaml`](../llm_reader.example.yaml)):

```yaml
crawl:
  max_depth: 2
  crawl_limit: 100
  same_domain_only: true
  include_subdomains: false
  include_keywords: []
  exclude_keywords: ["login", "logout"]
  include_paths: []
  exclude_paths: [".*\\.pdf$"]
  max_concurrency: 5
  max_retries: 2
  retry_backoff: 1.0
  request_delay: 0.0
```

Any argument passed directly to `crawl_url(...)` overrides the configuration file value.

---

## Efficiency & Resilience Design

* **Single Browser / Shared Context:** Playwright Chromium is launched once per `crawl_url` call and reused across all pages, avoiding per-URL browser startup overhead.
* **Bounded Concurrency:** `asyncio.Semaphore(max_concurrency)` fetches batches concurrently without exhausting memory or CPU.
* **URL Normalization & Global `visited` Set:** Strips `#fragments`, normalizes trailing slashes, skips non-HTTP(S) schemes (`mailto:`, `javascript:`, `tel:`, `data:`), and tracks visited URLs across all depths to prevent duplicate crawls and cycles.
* **Retries with Exponential Backoff & Jitter:** Transient network/Playwright errors and HTTP `429`/`5xx` responses are retried automatically.
* **Per-Page Error Isolation & Guaranteed Cleanup:** Failures on individual URLs are captured in `failed_urls` without aborting the crawl, and browser/context/page resources are always closed in `finally` blocks.
