# Browser Options, Performance & Concurrency Guide

`llm-reader` is designed to be fast, lightweight, and cost-effective. Instead of launching a heavy headless browser for every URL, it uses an **HTTP-first strategy with automatic browser fallback** (`fetch_mode="auto"`).

---

## 1. Fetch Modes (`fetch_mode`)

You can control how `llm-reader` fetches HTML via `fetch_mode` in Python or `fetch.mode` in `llm_reader.yaml`:

| Mode | Behavior | Best For |
| :--- | :--- | :--- |
| `"auto"` *(default)* | Tries fast TLS-impersonated HTTP first (~50–200ms). Automatically falls back to a browser only if the page returns a bot challenge (`403`/`429`/`503`) or an empty JS-rendered SPA shell. | General scraping, AI agents, saving RAM & proxy bandwidth. |
| `"http"` | Uses fast HTTP only. Never launches a browser. | Static sites, blogs, docs, serverless environments without Chromium. |
| `"browser"` | Always uses a browser directly. | Known JavaScript-heavy SPAs, infinite scroll pages, or dynamic dashboards. |

```python
from url_to_llm_text import url_to_llm_text

# Default: automatic HTTP-first + browser fallback
text = await url_to_llm_text("https://example.com")

# Force HTTP only (no browser required)
text = await url_to_llm_text("https://example.com", fetch_mode="http")

# Force browser rendering
text = await url_to_llm_text("https://example.com", fetch_mode="browser")
```

---

## 2. Why Local Browsers Increase RAM Demand & Limit Concurrency

Running a headless Chromium browser locally is resource-intensive:

* **High Memory Footprint:** A single headless Chromium process typically consumes **150–400 MB of RAM** at idle, and each open tab/context adds **50–150 MB** depending on page scripts and media.
* **CPU & Startup Overhead:** Launching a browser adds **0.5–2.0 seconds** of cold-start latency and spikes CPU during JS execution and layout rendering.
* **Concurrency Limits:** On a typical 2 GB–4 GB server or container, running 10–20 concurrent browser tabs can trigger out-of-memory (OOM) crashes, whereas HTTP-first requests can handle **50–100+ concurrent pages** in a fraction of the memory.
* **Proxy Bandwidth Costs:** Even with `block_media`, `block_fonts`, and `block_trackers` enabled, browsers execute XHR/fetch requests and load subresources that consume far more proxy bandwidth than a single HTTP GET.

**Recommendation:** Keep `fetch_mode="auto"` so static pages stay on the fast HTTP path, and keep `max_concurrency` modest (e.g., `3–5`) when crawling browser-heavy sites locally.

---

## 3. Browser Backends & Remote / Paid Integrations

When a site requires a real browser, you do **not** have to run Chromium on your own machine. `llm-reader` supports four clean options:

### Option A: Local Headless Browser (Default Fallback)
`playwright` is included in the core install; just download the Chromium binary:
```bash
playwright install chromium
```

> **Lazy-Initialized Shared Browser Manager:**
> - **In the Self-Hosted Server:** Enabled automatically (`use_shared_browser=True`). Chromium is **never launched** on startup—it lazy-initializes only on the first request that needs a browser (`fetch_mode="browser"` or `"auto"` fallback), then reuses that single browser process across requests with bounded concurrency (`LLM_READER_BROWSER_CONCURRENCY`) and periodic recycling (`LLM_READER_BROWSER_MAX_PAGES`).
> - **In Python Scripts (Non-Server Usage):** By default, single-page calls (`url_to_llm_text` / `read_url`) launch and close a fresh browser per call so nothing stays running in short scripts. When scraping multiple URLs in a loop or batch, enable `use_shared_browser=True` to reuse the same lazy-initialized `BrowserManager` (works with **Playwright**, **Patchright Stealth**, and **remote CDP**), and call `close_shared_browser()` when finished:
>
> ```python
> from url_to_llm_text import url_to_llm_text, close_shared_browser
>
> try:
>     for u in urls:
>         text = await url_to_llm_text(u, use_shared_browser=True)
> finally:
>     await close_shared_browser()
> ```
>
> `BrowserManager` automatically handles crashed/disconnected browsers, event-loop changes across multiple `asyncio.run()` calls, and concurrent tab limits (`browser_concurrency`).

### Option B: Local Stealth Browser Fork
For stricter bot-detection checks when running locally, you can install the stealth extra (`browser_backend="patchright"`):
```bash
pip install "llm-reader-ai[stealth]"
# Or from GitHub: pip install "llm-reader-ai[stealth] @ git+https://github.com/m92vyas/llm-reader.git"
patchright install chromium
```
*(Works with `use_shared_browser=True` and the server's shared `BrowserManager` too.)*

### Option C: Remote CDP Browser (Zero Local Chromium)
If you use a **managed cloud browser service** or your own **remote browser container**, you can connect over the standard Chrome DevTools Protocol (CDP) WebSocket URL (`wss://...`).

* **Zero local RAM/CPU overhead** for rendering on your app server.
* **High concurrency** offloaded to your remote browser cluster.
* **Built-in unblocking/residential IPs** if provided by your cloud browser plan.

Pass `cdp_url` directly or set `LLM_READER_CDP_URL`:
```python
text = await url_to_llm_text(
    "https://example.com",
    cdp_url="wss://your-remote-browser-endpoint?token=YOUR_TOKEN",
)
```
```bash
export LLM_READER_CDP_URL="wss://your-remote-browser-endpoint?token=YOUR_TOKEN"
```

### Option D: External Headless Browser / Unlocker REST APIs (`html_fetcher`)
If you already use a **paid scraping API or headless browser REST service**, you can plug it directly into `llm-reader` via `html_fetcher` (sync or async callable) without needing local Playwright at all:

```python
import httpx
from url_to_llm_text import url_to_llm_text

async def custom_browser_api(url: str) -> str:
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            "https://your-browser-api.example/content",
            headers={"Authorization": "Bearer YOUR_API_KEY"},
            json={"url": url},
            timeout=30,
        )
        return resp.text

text = await url_to_llm_text("https://example.com", html_fetcher=custom_browser_api)
```

You can also fetch HTML with any external API and pass it directly to `get_processed_text(html, url)` to convert it into clean LLM-ready text or Markdown.
