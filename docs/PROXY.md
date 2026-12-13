# Built-in Proxy Support & Bandwidth Optimization Guide

You can route `llm-reader` requests directly through any **residential, mobile, ISP, or datacenter proxy** (HTTP, HTTPS, or SOCKS5). Proxies work seamlessly across `url_to_llm_text`, `read_url`, `get_page_source`, `crawl_url`, the CLI, the self-hosted server, and the MCP server.

---

## 1. Pass Directly in Code (URL String, Dict, or List)

You can pass a proxy directly to `url_to_llm_text`, `read_url`, `get_page_source`, or `crawl_url`:

```python
from url_to_llm_text import url_to_llm_text, read_url, get_page_source, crawl_url

# Option A: Standard proxy URL string
# Format: http://login:password@ip:port_http (or socks5://login:password@ip:port_socks)
proxy_url = "http://login:password@11.55.11.0:49353"  # update host and port
text = await url_to_llm_text("https://example.com", proxy=proxy_url)

# Option B: Dictionary format (Playwright-style, supports optional "bypass")
proxy_dict = {
    "server": "http://11.55.11.0:49353",  # update host and port
    "username": "login",
    "password": "password",
    # "bypass": "localhost,127.0.0.1",
}
text = await url_to_llm_text("https://example.com", proxy=proxy_dict)

# Option C: Pass a list of proxies for automatic rotation
proxies = [
    "http://login:password@11.55.11.0:49353",
    "http://login:password@11.55.11.1:49353",
]
result = await read_url("https://example.com", proxy=proxies)

# Works with multi-page crawling as well
crawl_res = await crawl_url("https://example.com/docs", max_depth=2, proxy=proxy_url)
```

---

## 2. Zero-Code Setup via Environment Variables

Set the proxy in your `.env` or system environment, and `llm-reader` will automatically use it across all requests without altering your code:

```bash
# Single proxy (also falls back to HTTPS_PROXY / HTTP_PROXY if unset)
export LLM_READER_PROXY="http://login:password@11.55.11.0:49353"  # update host and port

# Or comma-separated list for automatic rotation
export LLM_READER_PROXIES="http://login:password@11.55.11.0:49353,http://login:password@11.55.11.1:49353"
```

For the **MCP server**, you can pass these in the `env` block of your `mcpServers` config:

```json
{
  "mcpServers": {
    "llm-reader": {
      "command": "uvx",
      "args": ["llm-reader-ai", "mcp"],
      "env": {
        "LLM_READER_PROXY": "http://login:password@11.55.11.0:49353"
      }
    }
  }
}
```

---

## 3. Using a Configuration File (`llm_reader.yaml` or `llm_reader.json`)

Copy [`llm_reader.example.yaml`](../llm_reader.example.yaml) to `llm_reader.yaml` in your project root (or set `LLM_READER_CONFIG=/path/to/llm_reader.yaml`). Configure your proxy, proxy rotation, browser stealth, and bandwidth savers:

```yaml
proxy:
  # Connection format 1 (Recommended): standard URL string
  # url: "http://login:password@11.55.11.0:49353"

  # Connection format 2: separate host/port and credentials
  server: "http://11.55.11.0:49353"  # update host and port
  username: "login"
  password: "password"
  bypass: "localhost,127.0.0.1"

  # Optional proxy list for automatic rotation:
  # proxies:
  #   - "http://login:password@11.55.11.0:49353"
  #   - "http://login:password@11.55.11.1:49353"
  # proxy_rotation: "round_robin"  # "round_robin" | "random"

browser:
  # Match these to your proxy country to avoid location-mismatch bot detection:
  # locale: "en-US"
  # timezone_id: "America/New_York"

performance:
  block_images: false       # Keeps image downloads. If set to true, image URLs are still extracted from data-src!
  block_media: true         # Blocks heavy streaming video/audio (.mp4) to save paid proxy GB
  block_fonts: true         # Blocks web fonts (.woff2) to save proxy bandwidth
  block_trackers: true      # Blocks ads and analytics trackers for 2x faster loading

content:
  remove_header_footer: false # Set true to strip navbars and footers to save LLM tokens
  max_characters: null        # Max output character limit (default: null / no truncation)
```

---

## 4. Using Proxies with the CLI

You can also pass proxy options directly from the command line:

```bash
llm-reader read https://example.com --proxy "http://login:password@11.55.11.0:49353"
llm-reader crawl https://example.com --proxy "http://login:password@11.55.11.0:49353" --proxy-rotation round_robin
```

See the **[CLI Guide](CLI.md)** for all proxy-related CLI flags.

---

## 5. Tips to Avoid Blocks & Save Proxy Bandwidth

* **Save Paid Residential Proxy GB:** Turn on `block_media`, `block_fonts`, and `block_trackers` in your config (or `ScraperConfig`) to avoid wasting paid residential proxy bandwidth on heavy assets. Set `block_images: true` if you don't need image downloads (image URLs are still extracted from `src`/`data-src`).
* **Match Geo & Timezone:** When using country-targeted residential proxies in browser mode, set `browser.locale` and `browser.timezone_id` in `llm_reader.yaml` (or `ScraperConfig`) to match your proxy's exit country to prevent location-mismatch detection.
* **Use Hybrid External Fetchers as Fallback:** If a site still blocks direct proxy requests with heavy anti-bot challenges (e.g., Cloudflare Turnstile), consider combining `llm-reader` with an external unblocking API in hybrid fallback mode — see the **[External Fetcher & Hybrid Mode Guide](EXTERNAL_FETCHERS.md)**.
