# Command Line Interface (CLI) Guide

`llm-reader-ai` ships with a full-featured CLI (`llm-reader` or `llm-reader-ai`, or `python -m url_to_llm_text.cli`) so you can read URLs, crawl websites, set up browsers, manage configuration, and launch the HTTP or MCP servers directly from your terminal.

---

## Command Overview

| Command | Purpose |
| :--- | :--- |
| `llm-reader read <url> [url ...]` | Fetch one or more URLs and output clean Markdown, plain text, or structured JSON. |
| `llm-reader crawl <url>` | BFS-crawl a website with depth/limit controls, keyword/regex filters, and optional NDJSON streaming. |
| `llm-reader browser setup` | Install Chromium/Firefox/WebKit binaries for Playwright or Patchright. |
| `llm-reader browser status` | Inspect installed browser packages, Chromium binary, proxy/CDP env vars, and lifecycle modes. |
| `llm-reader config init` | Generate a starter `llm_reader.yaml` or `llm_reader.json` config file. |
| `llm-reader config show` | Print the resolved `ScraperConfig` (after applying config file defaults). |
| `llm-reader server` | Start the self-hosted FastAPI + Uvicorn HTTP server. |
| `llm-reader mcp` | Start the Model Context Protocol (MCP) server (`stdio`, `streamable-http`, or `sse`). |

---

## 1. Browser Setup & Lazy vs. On-Demand Playwright

### Install & Check Browser Binaries
```bash
# Install default Playwright Chromium binary
llm-reader browser setup

# Install Linux OS dependencies as well (useful in Docker/CI)
llm-reader browser setup --with-deps

# Install Chromium for Patchright stealth backend (requires `pip install "llm-reader-ai[stealth]"`)
llm-reader browser setup --backend patchright

# Check current browser & environment status
llm-reader browser status
```

### Lazy Shared Browser vs. On-Demand Browser
`llm-reader` uses **HTTP-first fetching** (`--fetch-mode auto`) by default and only launches a browser when a page requires JavaScript rendering or triggers an anti-bot challenge. When a browser *is* needed, you can choose between two lifecycle modes:

| Mode | Flag | Behavior | Best For |
| :--- | :--- | :--- | :--- |
| **On-Demand** *(default for `read`)* | `--no-shared-browser` | Launches a fresh browser for the call and closes it immediately afterward. | Single-URL terminal lookups. |
| **Lazy Shared Pool** | `--shared-browser` | Creates a `BrowserManager` that **does not launch Chromium until the first URL actually needs a browser**, then reuses that single browser across multiple URLs and closes cleanly when done. | Reading multiple URLs in one command (`llm-reader read url1 url2 --shared-browser`), minimizing cold-start latency and RAM. |

> **Note:** `llm-reader crawl` and `llm-reader server` automatically reuse a single browser/pool across pages, and `--cdp-url` lets you offload rendering to a remote Chrome DevTools Protocol (`wss://...`) endpoint with zero local Chromium.

```bash
# Read multiple URLs with lazy shared Playwright (only launches if a page needs JS)
llm-reader read https://example.com/a https://example.com/b --shared-browser --browser-concurrency 3 --browser-max-pages 150

# Force Patchright stealth browser with visible window (non-headless)
llm-reader read https://example.com --fetch-mode browser --browser-backend patchright --no-headless

# Use a remote CDP browser (no local Chromium required)
llm-reader read https://example.com --fetch-mode browser --cdp-url "wss://remote-browser.example?token=KEY"
```

---

## 2. Reading URLs (`llm-reader read`)

### Quick Examples
```bash
# Clean Markdown (default)
llm-reader read https://example.com

# Plain layout-preserving text, truncated to 4000 characters
llm-reader read https://example.com --format text --max-chars 4000

# Structured ReadResult JSON (includes title, text, markdown, links, status_code, fetch_method)
llm-reader read https://example.com --json

# Strip header/footer/nav boilerplate and convert links to numbered citations
llm-reader read https://example.com --remove-header-footer --markdown-citations

# Save output to a file and append discovered links
llm-reader read https://example.com --include-links -o page.md

# Use a proxy (pass --proxy multiple times for automatic rotation)
llm-reader read https://example.com \
  --proxy "http://user:pass@proxy1:8080" \
  --proxy "http://user:pass@proxy2:8080" \
  --proxy-rotation round_robin
```

### `read` Parameters Reference

#### Output & Config
- `-c, --config PATH`: Path to `llm_reader.yaml` / `llm_reader.json`.
- `-f, --format {markdown,text}`: Output format (`markdown` or `text`).
- `--json`: Output structured `ReadResult` JSON.
- `--include-links`: Append discovered hyperlinks to text/markdown output.
- `-o, --output PATH`: Write output to a file instead of stdout.
- `--max-chars, --max-characters N`: Truncate output to `N` characters (`0` for unlimited).
- `--markdown-citations` / `--no-markdown-citations`: Convert inline links to numbered `[n]` citations + `## References`.
- `--extract` / `--no-extract`: Extract raw text directly without link/image formatting.

#### Fetch & Browser Lifecycle
- `--fetch-mode {auto,http,browser}`: `auto` (HTTP first with browser fallback), `http` (HTTP only), or `browser` (always use browser).
- `--browser-backend {local,patchright,cdp}`: Browser engine backend.
- `--cdp-url URL`: Remote CDP WebSocket URL (`wss://...`).
- `--shared-browser` / `--no-shared-browser`: Enable or disable lazy shared `BrowserManager`.
- `--browser-concurrency N`: Max concurrent browser pages for shared `BrowserManager`.
- `--browser-max-pages N`: Recycle shared browser after `N` pages (`0` = never).
- `--impersonate PROFILE`: TLS fingerprint for `curl_cffi` HTTP client (e.g. `chrome`).
- `--http-timeout SEC`: HTTP fast-path timeout in seconds.
- `--max-html-bytes N`: Max HTTP response size in bytes (`0` = unlimited).
- `--block-private-ips` / `--no-block-private-ips`: Enable/disable SSRF private IP blocking.

#### Browser Fingerprint & Navigation
- `--headless` / `--no-headless`: Run Chromium headlessly or show the browser window.
- `--user-agent UA`: Custom `User-Agent` header.
- `--viewport WxH`: Viewport size (e.g. `1920x1080`).
- `--locale LOCALE`: Browser locale (e.g. `en-US`).
- `--timezone ID`: Browser timezone ID (e.g. `America/New_York`).
- `--wait SEC`: Extra wait in seconds after page load (`post_load_wait`).
- `--timeout MS`: Page navigation timeout in milliseconds.
- `--wait-until {load,domcontentloaded,networkidle}`: Playwright wait condition.
- `--scroll` / `--no-scroll`: Scroll down to trigger lazy-loaded content.
- `--scroll-times N`: Number of `PageDown` scrolls.

#### Bandwidth & Proxy
- `--block-images` / `--no-block-images`: Abort image downloads in browser mode (`data-src` URLs are still extracted).
- `--block-media` / `--no-block-media`: Abort video/audio streams.
- `--block-fonts` / `--no-block-fonts`: Abort web fonts.
- `--block-trackers` / `--no-block-trackers`: Abort analytics/ad trackers.
- `--proxy URL`: Proxy URL (`http://user:pass@host:port` or `socks5://...`). Repeatable for rotation.
- `--proxy-rotation {round_robin,random}`: Rotation strategy when multiple proxies are set.

#### HTML Cleaning & Token Optimization
- `--html-parser PARSER`: BeautifulSoup parser (`lxml`, `html.parser`, etc.).
- `--sanitize` / `--no-sanitize`: Strip hidden prompt-injection elements and zero-width Unicode chars.
- `--keep-images` / `--no-keep-images`: Keep or remove image links.
- `--keep-links` / `--no-keep-links`: Keep or remove hyperlinks.
- `--remove-svg` / `--no-remove-svg`: Remove `.svg` image links.
- `--remove-gif` / `--no-remove-gif`: Remove `.gif` image links.
- `--remove-image-type EXT`: Remove additional image extension (repeatable, e.g. `--remove-image-type .webp`).
- `--remove-script` / `--no-remove-script`: Remove `<script>` tags.
- `--remove-style` / `--no-remove-style`: Remove `<style>` tags.
- `--remove-header-footer` / `--no-remove-header-footer`: Strip `<header>`, `<footer>`, `<nav>`, `<aside>`.
- `--remove-tag TAG`: Remove additional HTML tag (repeatable, e.g. `--remove-tag iframe`).

---

## 3. Crawling Websites (`llm-reader crawl`)

`crawl` supports **all** fetch, browser, proxy, navigation, bandwidth, and HTML-cleaning flags from `read`, plus BFS crawl controls:

```bash
# Crawl documentation up to depth 2, max 20 pages, saving JSON
llm-reader crawl https://docs.example.com \
  --max-depth 2 \
  --crawl-limit 20 \
  --include-path "^/docs" \
  --exclude-keyword "login" \
  --max-concurrency 5 \
  --remove-header-footer \
  -o docs_crawl.json

# Stream each page as NDJSON as soon as it finishes
llm-reader crawl https://example.com --crawl-limit 10 --stream
```

### Additional `crawl` Parameters
- `--max-depth N`: Maximum link depth from the starting URL.
- `--crawl-limit N`: Maximum number of pages to crawl.
- `--same-domain` / `--no-same-domain`: Restrict crawl to the starting host.
- `--include-subdomains` / `--no-include-subdomains`: Allow subdomains of the starting host.
- `--include-keyword KW`: Only crawl URLs containing `KW` (repeatable).
- `--exclude-keyword KW`: Skip URLs containing `KW` (repeatable).
- `--include-path REGEX`: Only crawl URLs matching regex (repeatable).
- `--exclude-path REGEX`: Skip URLs matching regex (repeatable).
- `--max-concurrency N`: Maximum concurrent page fetches.
- `--max-retries N`: Retry attempts for failed pages.
- `--retry-backoff SEC`: Base backoff seconds between retries.
- `--request-delay SEC`: Delay in seconds between requests.
- `--stream`: Stream each page/error as an NDJSON line in real time.
- `--json`: Output full `{"results": [...], "failed_urls": [...]}` JSON.
- `-o, --output PATH`: Save results to a file (`.json` writes JSON automatically).
- `-q, --quiet`: Suppress per-page progress logs on stderr.

---

## 4. Configuration (`llm-reader config`)

```bash
# Create a starter llm_reader.yaml in the current directory
llm-reader config init

# Create a JSON config at a custom path
llm-reader config init --format json -o config/reader.json

# Inspect the active resolved configuration
llm-reader config show
llm-reader config show -c config/reader.json --format yaml
```

---

## 5. Self-Hosted HTTP Server & MCP Server

```bash
# Start the FastAPI + Uvicorn server (see docs/SERVER.md for all env vars & endpoints)
llm-reader server --host 0.0.0.0 --port 8000 --workers 1

# Start the MCP server over stdio (for Claude Desktop, Cursor, Windsurf, Antigravity)
llm-reader mcp

# Start the MCP server over Streamable HTTP
llm-reader mcp --transport streamable-http --host 0.0.0.0 --port 8000
```
