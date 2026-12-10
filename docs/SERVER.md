# Self-Hosted Server Guide

`llm-reader` includes a lightweight, single-process **FastAPI + Uvicorn** server designed for low memory footprint, low latency, and simple self-hosting, no `supervisord`, no Redis, and no multi-GB container overhead.

---

## 1. Quick Start

### Option A: Run Directly with Python
```bash
# 1. Install llm-reader-ai with server dependencies from PyPI
pip install "llm-reader-ai[server]"

# Or install the latest development version from GitHub
# pip install "llm-reader-ai[server] @ git+https://github.com/m92vyas/llm-reader.git"

# (Optional) Install Chromium if you want local JS/SPA browser fallback
playwright install chromium

# 2. Start the server (binds to 127.0.0.1:8000 by default)
llm-reader-server

# Or specify a custom host/port
llm-reader-server --host 0.0.0.0 --port 9000
```

If you cloned the repository locally:
```bash
pip install -e ".[server]"
llm-reader-server --port 8000
```

### Option B: Run with Docker Compose
```bash
docker compose up -d
```

Test it in one command:
```bash
curl http://localhost:8000/r/https://example.com
```

---

## 2. API Endpoints

### `GET /health`
Readiness probe for Docker/Kubernetes (never requires auth):
```bash
curl http://localhost:8000/health
```
Returns:
```json
{
  "status": "ok",
  "browser_active": false,
  "cache_backend": "memory",
  "cache_entries": 0,
  "ssrf_protection": true
}
```

### `GET /r/{url}` (Jina Reader-Style Instant Endpoint)
Returns clean **Markdown** by default (`text/markdown`), or full `ReadResult` JSON when `Accept: application/json` is sent.

```bash
# Clean Markdown
curl http://localhost:8000/r/https://example.com

# Structured ReadResult JSON
curl -H "Accept: application/json" http://localhost:8000/r/https://example.com

# Plain text + max character cap + bypass cache
curl "http://localhost:8000/r/https://example.com?output_format=text&max_characters=4000&no_cache=true"
```

### `POST /read`
Accepts a flat JSON body (`url` + any safe `ScraperConfig` options like `fetch_mode`, `output_format`, `remove_header_footer`, `markdown_citations`, `max_characters`, `wait`, `proxy`, `no_cache`).

```bash
curl -X POST http://localhost:8000/read \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com", "output_format": "markdown", "fetch_mode": "auto"}'
```

### `POST /crawl`
Crawls a site using BFS and returns `{"results": [...], "failed_urls": [...]}`:
```bash
curl -X POST http://localhost:8000/crawl \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com", "crawl_limit": 5, "max_depth": 1, "max_concurrency": 3}'
```

### `POST /crawl/stream` (NDJSON Streaming)
Streams each page as an NDJSON line (`application/x-ndjson`) the moment it finishes instead of blocking until the entire crawl completes:
```bash
curl -N -X POST http://localhost:8000/crawl/stream \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com", "crawl_limit": 5, "max_depth": 1}'
```
Each line is one JSON object with `"type": "page" | "error" | "done"`.

---

## 3. Configuration & Security Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `LLM_READER_HOST` | `127.0.0.1` | Bind host (`0.0.0.0` for Docker/remote access) |
| `LLM_READER_PORT` | `8000` | Listen port |
| `LLM_READER_WORKERS` | `1` | Uvicorn worker processes |
| `LLM_READER_API_KEY` | *(empty)* | Optional Bearer token (`Authorization: Bearer <key>`). Unauthenticated by default for easy self-hosting; set a key anytime to enforce auth |
| `LLM_READER_ALLOW_UNAUTHENTICATED` | `true` | Set `false` to refuse binding to `0.0.0.0` unless `LLM_READER_API_KEY` is configured |
| `LLM_READER_CACHE_BACKEND` | `memory` | `memory` (fast LRU+TTL), `sqlite` (optional persistent/multi-worker), or `none` |
| `LLM_READER_CACHE_TTL` | `300` | Cache TTL in seconds (`0` disables caching) |
| `LLM_READER_CACHE_MAX_ENTRIES` | `500` | Max cached entries |
| `LLM_READER_CACHE_DB` | `llm_reader_cache.db` | SQLite file path when `LLM_READER_CACHE_BACKEND=sqlite` |
| `LLM_READER_BROWSER_CONCURRENCY` | `3` | Max concurrent Playwright/Patchright tabs per worker |
| `LLM_READER_BROWSER_MAX_PAGES` | `150` | Recycle local Chromium after N pages (`0` disables) |
| `LLM_READER_MAX_HTML_BYTES` | `10000000` | Max HTTP response body size in bytes (10 MB default) |
| `LLM_READER_MAX_CRAWL_LIMIT` | `100` | Server-side cap on `crawl_limit` per request |
| `LLM_READER_ALLOW_PRIVATE_IPS` | `false` | Keep `false` to block SSRF (`127.0.0.1`, `169.254.169.254`, RFC1918) |
| `LLM_READER_ALLOW_REQUEST_CDP` | `false` | Keep `false` so callers cannot pass arbitrary `cdp_url` values |

---

## 4. Worker, Browser & CPU/RAM Sizing Guide

`llm-reader` has two distinct resource profiles depending on which fetch path a request takes:
* **HTTP path (`curl_cffi`):** Mostly **async I/O-bound** (waiting on network/TLS). CPU-bound HTML parsing (`lxml`, `inscriptis`, `markdownify`) is offloaded to worker threads via `asyncio.to_thread`, so **1 Uvicorn worker** can handle many concurrent HTTP requests without blocking the event loop.
* **Browser path (Chromium via Playwright/Patchright):** While the Python Playwright client is async, the **Chromium browser subprocess itself is heavily CPU- and RAM-bound** (JavaScript execution, DOM layout, rendering).

### Why `--workers 1` Is Recommended by Default
* **Shared Browser Manager:** `--workers 1` keeps **one** lazy-initialized Chromium instance (~150–250 MB base RAM) shared across all requests. Multiple Uvicorn workers spawn separate OS processes, multiplying Chromium RAM usage and CPU contention.
* **Shared In-Memory Cache:** The default in-memory TTL cache lives inside the worker process. With `--workers 1`, every request hits the same cache.
* **Async HTTP Concurrency + Bounded Browser Queue:** One async event loop handles high concurrency for `http` requests (and `auto` requests that succeed over HTTP), while requests that fall back to Chromium are queued behind `LLM_READER_BROWSER_CONCURRENCY` so Chromium cannot OOM or saturate CPU.

### Recommended Configurations by Hardware & Workload

| Environment | `--workers` | `LLM_READER_BROWSER_CONCURRENCY` | Cache Backend | Est. RAM | Best For |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Tiny VPS / Local (512 MB–1 GB, 1 vCPU)** | `1` | `1–2` (or `fetch_mode=http`) | `memory` | 150–450 MB | Personal agents, mostly static sites |
| **Standard Self-Hosted (2–4 GB, 2 vCPU)** | `1` | `3–5` | `memory` or `sqlite` | 500 MB–1.2 GB | Team/RAG pipelines, mixed static + SPA sites |
| **High-Throughput HTTP-Only (4+ vCPU)** | `2–4` (≤ cores) | `0` (`fetch_mode=http`) | `sqlite` | 150–300 MB/worker | High-volume docs/blogs where JS is not needed |
| **Heavy Browser / SPA Farm (8+ GB, 4+ vCPU)** | `1–2` (or `1` + remote `cdp_url`) | `6–10` per worker | `sqlite` | 1.5–3 GB | Heavy JS/anti-bot sites |

### Browser Usage Rules (`fetch_mode` & Backends)
* **`fetch_mode="auto"` (default):** Best balance. Uses fast `curl_cffi` HTTP first (~50–200 ms, ~5 MB RAM) and only wakes the lazy Chromium `BrowserManager` on bot challenges (`401`/`403`/`429`/`503`) or empty SPA shells.
* **`fetch_mode="http"`:** Never launches Chromium. Ideal for `INSTALL_BROWSER=false` slim Docker builds and high-concurrency static scraping.
* **`fetch_mode="browser"`:** Always uses the shared `BrowserManager`. Use for known client-rendered React/Next/Vue SPAs or pages needing scroll/wait.
* **Stealth (`browser_backend="patchright"`):** Uses the same lazy-initialized `BrowserManager` with Patchright when `llm-reader-ai[stealth]` is installed.
* **External/Paid Remote Browser (`LLM_READER_CDP_URL`):** Connects `BrowserManager` to an external browser (e.g., Browserless or your own remote Chromium container) so the `llm-reader` server stays under ~150 MB RAM.

---