---
name: llm-reader
description: Read webpages and crawl documentation sites into clean, token-efficient Markdown or plain text using llm-reader-ai (MCP tools `read_url` and `crawl_site` or the `llm-reader-ai` CLI).
---

# llm-reader Skill

Use `llm-reader` whenever you need to read external web pages, API references, blog posts, or documentation sites without wasting context tokens on navigation chrome, ads, or raw HTML.

## Available Tools

### 1. `read_url`
Use for a **single webpage, article, or API reference page**.
- **Defaults:** `output_format="markdown"`, `fetch_mode="auto"` (fast HTTP-first via `curl_cffi`, automatic Playwright fallback for JS-rendered SPAs), `remove_header_footer=True`, `max_characters=25000`, `keep_images=False`.
- **When to adjust:**
  - If a page returns incomplete JS-rendered content, retry with `fetch_mode="browser"` and `wait=2.0`.
  - If the page is truncated (`[Truncated: showing ...]`), pass a higher `max_characters` (or `0` for full output).
  - Pass `markdown_citations=True` when you want numbered `[1]` reference links at the bottom.

### 2. `crawl_site`
Use for **multi-page documentation sites** or exploring linked sections.
- **Defaults:** `crawl_limit=10`, `max_depth=2`, `max_characters_per_page=10000`, `max_total_characters=60000`.
- **Best practice:** Always scope crawls with `include_path` (e.g. `["/docs/"]`) and `exclude_path` (e.g. `["/blog/", "/changelog/"]`) so you stay within context limits and avoid unrelated pages.

## CLI Fallback (when MCP is not connected)

```bash
# Quick one-liner with uvx
uvx llm-reader-ai read https://example.com

# Plain text, capped at 8,000 characters
uvx llm-reader-ai read https://example.com --format text --max-chars 8000
```
