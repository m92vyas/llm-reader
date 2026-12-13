# A Cost Effective Alternative to paid options like Firecrawl

- Firecrawl does not provide Pay-As-You-Go Pricing, you can use [Scrappey](https://scrappey.com/?ref=rishi) to get HTML page source without getting blocked and then pass it to the llm-reader `get_processed_text` function to get LLM Ready Text.
- You can use any API to get HTML page source or your own set up as well. I have found [Scrappey](https://scrappey.com/?ref=rishi) to be most cost effective and performant. Feel free to share any other similar available option.

---

## Reasons to choose [Scrappey](https://scrappey.com/?ref=rishi) and llm-reader repo

### `1. True Pay-As-You-Go Pricing:`
Start for as little as $0.001 per URL, scale as needed, and never lose credits. Larger deposits automatically unlock discounts and your balance never expires.

### `2. Subscriptions That Actually Make Sense:`
Apart from the Pay-As-You-Go Option if you prefer predictable monthly billing then Scrappey plans give you more value, and `unused credits roll over` so you never waste money.

€15/month → 16,500 URLs ~84% cheaper than Firecrawl's $19 plan

€49/month → 59,300 URLs

€99/month → 125,200 URLs ~9% cheaper than Firecrawl's $99 plan

All with `unused credits roll over`

### `3. Lower Downstream LLM Costs:`
llm-reader output is optimized to give fewer tokens - meaning you pay less when sending data to LLMs.

### `4. Both JavaScript Rendered / Browser Mode and HTTP mode:`
If your websites do not require JavaScript rendering or need for browser then you can use the faster and cheaper (5 times cheaper) HTTP mode.

### `5. Open Source Code:`
Our code for converting webpages into clean, LLM-ready text is open source. You can self-host, modify, or integrate it into your existing workflows.

---

## Steps to Use [Scrappey](https://scrappey.com/?ref=rishi) with llm-reader

You can use Scrappey in **two ways**:
1. **Integrated Pipeline & MCP Mode (Recommended):** Wrap Scrappey in a small `fetch_html(url)` function and plug it into `url_to_llm_text`, `read_url`, `crawl_url`, or the **MCP server**: either **external-only** or in **hybrid fallback mode** (tries free `curl_cffi` HTTP / local browser first, and only calls Scrappey when blocked).
2. **Manual HTML Processing:** Fetch HTML with Scrappey yourself and pass it directly to `get_processed_text(html, url)`.

For all configuration options and the full `external_fetch_mode` × `fetch_mode` matrix, see the **[External Fetcher & Hybrid Mode Guide](EXTERNAL_FETCHERS.md)**.

### Option 1: Integrated Pipeline & MCP Server (Recommended)

- Install `llm-reader-ai` as per [README](../README.md). You can skip installing Playwright Chromium if you use `external_fetch_mode="only"` or `fetch_mode="http"` with `external_fetch_mode="fallback"`.
- Get your API Key from [Scrappey](https://scrappey.com/?ref=rishi).
- Create a small Python file anywhere on your machine (for example `C:/Users/you/scrappey_fetcher.py` or `~/.llm-reader/scrappey_fetcher.py`). Using `curl_cffi` (already included with `llm-reader-ai`) requires no extra dependencies even under `uvx`:

  ```python
  # scrappey_fetcher.py
  import os
  from curl_cffi.requests import AsyncSession


  async def fetch_html(url: str) -> tuple[str, int | None]:
      """Fetch HTML via Scrappey and return (html, status_code)."""
      api_key = os.environ["SCRAPPEY_API_KEY"]

      async with AsyncSession() as session:
          resp = await session.post(
              "https://publisher.scrappey.com/api/v1",
              params={"key": api_key},
              headers={"Content-Type": "application/json"},
              json={
                  "cmd": "request.get",
                  "url": url,
                  # "requestType": "request",  # uncomment for 5x cheaper HTTP mode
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

#### Use with MCP Server (`mcpServers` config)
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
* Set `LLM_READER_EXTERNAL_FETCH_MODE` to `"fallback"` (hybrid: tries free HTTP/browser first, calls Scrappey only when blocked) or `"only"` (always uses Scrappey).

#### Use with `llm_reader.yaml`
```yaml
fetch:
  fetch_mode: "http"                 # "auto" | "http" | "browser"
  html_fetcher: "C:/Users/you/scrappey_fetcher.py:fetch_html"
  external_fetch_mode: "fallback"    # "only" | "fallback"
```

#### Use in Python (`url_to_llm_text` / `read_url` / `crawl_url`)
```python
from scrappey_fetcher import fetch_html
from url_to_llm_text import url_to_llm_text

# Hybrid: try free HTTP first, fall back to Scrappey only if blocked
text = await url_to_llm_text(
    "https://parseextract.com",
    fetch_mode="http",
    html_fetcher=fetch_html,
    external_fetch_mode="fallback",
)
```

### Option 2: Manual `get_processed_text` Script
```python
import requests
from url_to_llm_text.get_llm_input_text import get_processed_text

headers = {"Content-Type": "application/json"}
params = {"key": "your_scrappey_api_key"}
json_data = {
    "cmd": "request.get",
    "url": "https://parseextract.com",
    # "requestType": "request",  # if using HTTP request mode
    "browserActions": [{"type": "wait", "wait": 3}],
}

response = requests.post("https://publisher.scrappey.com/api/v1", params=params, headers=headers, json=json_data)
res = response.json().get("solution", "")
page_source = res.get("response", "") if res else ""
llm_text = await get_processed_text(page_source, "https://parseextract.com")
print(llm_text)
```
Please make sure to use the [Scrappey](https://scrappey.com/?ref=rishi) API link provided above. It offers an affordable and high-performance way to obtain LLM-ready text, and using this link also helps support my open-source work through affiliation, at no additional cost to you. A win-win for everyone involved.

      


