# External Fetcher & Hybrid Mode Guide (`html_fetcher`)

`llm-reader` lets you plug in **any external HTML fetching service or paid unblocking API** (such as Scrappey, Zyte, ZenRows, ScrapingBee, Bright Data Web Unlocker, or your own internal proxy/browser service) while still using `llm-reader`'s free, open-source HTML cleaning, prompt-injection sanitization, Markdown conversion, crawling, and MCP server tools.

You can run your external fetcher in two ways:
1. **External-only (`external_fetch_mode="only"`)**: Every URL is fetched directly through your external function (zero local HTTP or browser calls).
2. **Hybrid / Fallback (`external_fetch_mode="fallback"`)**: `llm-reader` tries its free/standard pipeline first (`fetch_mode`: `"http"`, `"auto"`, or `"browser"`), and **only calls your paid external API if the standard fetch fails, returns empty HTML, or hits a bot challenge / JS shell**.

---

## 1. Custom Function Contract

Create a Python function (either `async def` or `def`) that accepts a single `url: str` argument and returns either:
* `html` (`str`) — treated as `(html, 200)` when non-empty
* `(html, status_code)` (`tuple[str, int | None]`) — recommended when your API returns an upstream HTTP status code

Returning an empty string `""` (or raising an exception) signals that the fetch failed. Sync functions are automatically executed in a worker thread (`asyncio.to_thread`) so they never block the async event loop or MCP server.

### Example (`scrappey_fetcher.py`)

Because `curl_cffi` is already bundled with `llm-reader-ai`, using `curl_cffi.requests.AsyncSession` works out of the box even inside isolated `uvx llm-reader-ai mcp` environments without installing extra packages (`requests` or `httpx` also work if installed in your environment):

```python
# scrappey_fetcher.py
import os
from curl_cffi.requests import AsyncSession


async def fetch_html(url: str) -> tuple[str, int | None]:
    """Fetch HTML via an external API (Scrappey example) and return (html, status_code)."""
    api_key = os.environ["SCRAPPEY_API_KEY"]

    async with AsyncSession() as session:
        resp = await session.post(
            "https://publisher.scrappey.com/api/v1",
            params={"key": api_key},
            headers={"Content-Type": "application/json"},
            json={
                "cmd": "request.get",
                "url": url,
                # "requestType": "request",  # uncomment for cheaper HTTP mode
                "browserActions": [{"type": "wait", "wait": 3}],
            },
            timeout=60,
        )
        data = resp.json()
        solution = data.get("solution") or {}
        html = solution.get("response", "")
        status = solution.get("statusCode") or resp.status_code
        return html, status
```

---

## 2. Mode Combinations (`external_fetch_mode` × `fetch_mode`)

| `external_fetch_mode` | `fetch_mode` | Runtime Behavior | Best For |
| :--- | :--- | :--- | :--- |
| `"only"` *(default when `html_fetcher` is set)* | *(ignored)* | Calls `html_fetcher(url)` directly. Skips local `curl_cffi` HTTP and local/CDP browsers completely. | Dedicated paid-API setups, environments with no local browser or outbound direct access. |
| `"fallback"` *(hybrid)* | `"http"` | 1. Tries fast, free `curl_cffi` HTTP.<br>2. Only if HTTP fails, returns `>= 400`, or hits a challenge/empty SPA shell → calls `html_fetcher(url)`. | **MCP / `uvx` / serverless** setups with no local Chromium installed, maximizing cost savings. |
| `"fallback"` *(hybrid)* | `"auto"` | 1. Tries `curl_cffi` HTTP.<br>2. If needed, tries local Playwright/Patchright or remote CDP browser.<br>3. Only if still blocked/failed → calls `html_fetcher(url)`. | Maximum resilience: free HTTP → local/CDP browser → paid external API as last resort. |
| `"fallback"` *(hybrid)* | `"browser"` | 1. Tries local or remote CDP browser.<br>2. Only if browser fails or is blocked → calls `html_fetcher(url)`. | Known JS-heavy SPAs where you want to try your own browser before paying for an unlocker API. |

> **Cost-Saving Tip:** In `"fallback"` mode, `llm-reader` inspects the standard response using `needs_browser_fallback()` (checking status codes like `401`/`403`/`429`/`503`, anti-bot challenge markers such as Cloudflare Turnstile, and empty SPA shells). Normal static pages return immediately without spending external API credits.

---

## 3. Using with the MCP Server (`read_url` & `crawl_site`)

Save your fetcher file anywhere on disk (for example, `C:/Users/you/scrappey_fetcher.py` or `~/.llm-reader/scrappey_fetcher.py`). Point `LLM_READER_HTML_FETCHER` to `path/to/file.py:function_name` (or `module.path:function_name` if installed in your Python environment):

```json
{
  "mcpServers": {
    "llm-reader": {
      "command": "uvx",
      "args": ["llm-reader-ai", "mcp"],
      "env": {
        "LLM_READER_HTML_FETCHER": "C:/Users/you/scrappey_fetcher.py:fetch_html",
        "LLM_READER_EXTERNAL_FETCH_MODE": "fallback",
        "SCRAPPEY_API_KEY": "your_scrappey_api_key"
      }
    }
  }
}
```

Both `read_url` and `crawl_site` MCP tools will automatically use your configured `html_fetcher` and `external_fetch_mode`.

* **No Chromium installed?** Pass `fetch_mode="http"` when calling `read_url`/`crawl_site` (or set `LLM_READER_EXTERNAL_FETCH_MODE="only"`), and `llm-reader` will never require Playwright Chromium.

---

## 4. Using with `llm_reader.yaml`

You can configure the same options in `llm_reader.yaml` (or `llm_reader.json`):

```yaml
fetch:
  fetch_mode: "http"                 # "auto" | "http" | "browser"
  html_fetcher: "C:/Users/you/scrappey_fetcher.py:fetch_html"
  external_fetch_mode: "fallback"    # "only" | "fallback"
```

---

## 5. Using in Python (`url_to_llm_text`, `read_url`, `crawl_url`)

In Python, you can pass the callable directly (or a `"file.py:func"` / `"module:func"` string):

```python
from scrappey_fetcher import fetch_html
from url_to_llm_text import crawl_url, read_url, url_to_llm_text

# 1. Hybrid single-page read (free HTTP first -> Scrappey only if blocked)
result = await read_url(
    "https://example.com",
    fetch_mode="http",
    html_fetcher=fetch_html,
    external_fetch_mode="fallback",
)
print(result.fetch_method)  # "http" if free path worked, "custom" if Scrappey was used
print(result.markdown)

# 2. External-only convenience call
markdown = await url_to_llm_text(
    "https://example.com",
    html_fetcher=fetch_html,
    external_fetch_mode="only",
    output_format="markdown",
)

# 3. Multi-page crawl with hybrid fallback
crawl_res = await crawl_url(
    "https://example.com/docs",
    max_depth=1,
    crawl_limit=10,
    fetch_mode="http",
    html_fetcher=fetch_html,
    external_fetch_mode="fallback",
)
```

---

## 6. Security Notes

* **SSRF Protection:** When `block_private_ips=True` (enabled by default in the MCP server), `llm-reader` validates the target URL against private/loopback/link-local IP ranges **before** invoking `html_fetcher`.
* **Server-side configuration only:** `html_fetcher` can only be configured via Python code, `llm_reader.yaml`, or host environment variables (`LLM_READER_HTML_FETCHER`). The HTTP API server (`server.py`) and MCP tool arguments intentionally **do not** accept `html_fetcher` paths or callables from untrusted request payloads.
