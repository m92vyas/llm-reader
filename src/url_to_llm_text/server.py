# SPDX-License-Identifier: MIT

import argparse
import asyncio
import json
import os
import secrets
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Any, Dict, Optional, Set
from urllib.parse import urlencode

try:
    from fastapi import Depends, FastAPI, HTTPException, Request
    from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "FastAPI is not installed. Install server dependencies with:\n"
        'pip install "git+https://github.com/m92vyas/llm-reader.git#egg=llm-reader[server]"'
    ) from exc

from url_to_llm_text.config import ScraperConfig, load_config
from url_to_llm_text.crawl import crawl_url
from url_to_llm_text.get_html_text import BrowserManager
from url_to_llm_text.get_llm_ready_text import read_url
from url_to_llm_text.security import validate_url_ssrf_async
from url_to_llm_text.server_cache import BaseTTLCache, create_cache, make_cache_key

# Explicit allowlist of flat config fields accepted from untrusted HTTP payloads.
# Never accept callables (html_fetcher) or arbitrary class/code references.
_ALLOWED_READ_FIELDS: Set[str] = {
    "fetch_mode",
    "browser_backend",
    "output_format",
    "markdown_citations",
    "sanitize_for_llm",
    "max_characters",
    "wait",
    "post_load_wait",
    "user_agent",
    "html_parser",
    "keep_images",
    "remove_svg_image",
    "remove_gif_image",
    "remove_image_types",
    "keep_webpage_links",
    "remove_script_tag",
    "remove_style_tag",
    "remove_header_footer",
    "remove_tags",
    "extract",
    "timeout",
    "wait_until",
    "scroll_down",
    "scroll_times",
    "block_images",
    "block_media",
    "block_fonts",
    "block_trackers",
    "locale",
    "timezone_id",
    "proxy",
    "no_cache",
}

_ALLOWED_CRAWL_FIELDS: Set[str] = _ALLOWED_READ_FIELDS | {
    "include_parent_url",
    "include_subdomains",
    "include_keyword",
    "exclude_keyword",
    "include_path",
    "exclude_path",
    "max_depth",
    "crawl_limit",
    "max_concurrency",
    "max_retries",
    "retry_backoff",
    "request_delay",
}

_SERVER_QUERY_KEYS = {
    "output_format",
    "fetch_mode",
    "browser_backend",
    "max_characters",
    "no_cache",
    "remove_header_footer",
    "markdown_citations",
    "sanitize_for_llm",
    "keep_images",
    "keep_webpage_links",
    "wait",
}


def _env_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    val = os.getenv(name)
    if val is None:
        return default
    try:
        return int(val)
    except ValueError:
        return default


def _build_base_config() -> ScraperConfig:
    cfg = load_config()
    cfg.use_shared_browser = True
    cfg.browser_concurrency = max(1, _env_int("LLM_READER_BROWSER_CONCURRENCY", cfg.browser_concurrency))
    cfg.browser_max_pages = max(0, _env_int("LLM_READER_BROWSER_MAX_PAGES", cfg.browser_max_pages))
    cfg.max_html_bytes = max(0, _env_int("LLM_READER_MAX_HTML_BYTES", cfg.max_html_bytes))
    cfg.block_private_ips = not _env_bool("LLM_READER_ALLOW_PRIVATE_IPS", False)
    return cfg


class _ServerState:
    def __init__(self) -> None:
        self.base_config: ScraperConfig = _build_base_config()
        self.browser_manager = BrowserManager(
            concurrency=self.base_config.browser_concurrency,
            max_pages=self.base_config.browser_max_pages,
        )
        self.cache: BaseTTLCache = create_cache(
            backend=os.getenv("LLM_READER_CACHE_BACKEND", "memory"),
            ttl_seconds=_env_int("LLM_READER_CACHE_TTL", 300),
            max_entries=_env_int("LLM_READER_CACHE_MAX_ENTRIES", 500),
            db_path=os.getenv("LLM_READER_CACHE_DB", "llm_reader_cache.db"),
        )
        self.max_crawl_limit: int = max(1, _env_int("LLM_READER_MAX_CRAWL_LIMIT", 100))
        self.allow_request_cdp: bool = _env_bool("LLM_READER_ALLOW_REQUEST_CDP", False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    state = _ServerState()
    app.state.llm_reader = state
    try:
        yield
    finally:
        await state.browser_manager.close()
        await state.cache.close()


app = FastAPI(
    title="llm-reader Server",
    description="Lightweight self-hosted HTTP-first web-to-LLM Markdown & crawl API.",
    version="1.2.0",
    lifespan=lifespan,
)


def _verify_auth(request: Request) -> None:
    expected = os.getenv("LLM_READER_API_KEY", "").strip()
    if not expected:
        return
    auth_header = request.headers.get("authorization") or ""
    if not auth_header.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = auth_header[7:].strip()
    if not secrets.compare_digest(token, expected):
        raise HTTPException(status_code=403, detail="Invalid API key")


async def _parse_json_dict(request: Request) -> Dict[str, Any]:
    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid JSON body: {exc}") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Request body must be a JSON object")
    return body


def _merge_request_config(base: ScraperConfig, payload: Dict[str, Any], allow_cdp: bool) -> ScraperConfig:
    merged = asdict(base)
    for k, v in payload.items():
        if k == "cdp_url" and allow_cdp:
            merged["cdp_url"] = v
        elif k in _ALLOWED_READ_FIELDS and k in merged:
            merged[k] = v
    if "wait" in payload and payload["wait"] is not None:
        merged["post_load_wait"] = float(payload["wait"])
    cfg = ScraperConfig.from_dict(merged)
    # Always enforce server-level security & shared browser settings
    cfg.block_private_ips = base.block_private_ips
    cfg.max_html_bytes = base.max_html_bytes
    cfg.use_shared_browser = True
    return cfg


def _parse_bool_str(val: Optional[str]) -> Optional[bool]:
    if val is None:
        return None
    return val.strip().lower() in ("1", "true", "yes", "on")


@app.get("/health")
async def health(request: Request):
    state: _ServerState = request.app.state.llm_reader
    return {
        "status": "ok",
        "browser_active": state.browser_manager.is_running,
        "cache_backend": state.cache.backend_name,
        "cache_entries": await state.cache.size(),
        "ssrf_protection": state.base_config.block_private_ips,
    }


async def _execute_read(
    state: _ServerState,
    url: str,
    cfg: ScraperConfig,
    output_format: str,
    want_both: bool,
    no_cache: bool,
    wait: Optional[float] = None,
    proxy: Any = None,
    cdp_url: Optional[str] = None,
) -> Dict[str, Any]:
    if cfg.block_private_ips:
        try:
            await validate_url_ssrf_async(url, allow_private=False)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"SSRF blocked: {exc}") from exc

    cache_params = {
        "output_format": "both" if want_both else output_format,
        "fetch_mode": cfg.fetch_mode,
        "browser_backend": cfg.browser_backend,
        "max_characters": cfg.max_characters,
        "remove_header_footer": cfg.remove_header_footer,
        "markdown_citations": cfg.markdown_citations,
        "sanitize_for_llm": cfg.sanitize_for_llm,
        "keep_images": cfg.keep_images,
        "keep_webpage_links": cfg.keep_webpage_links,
        "extract": cfg.extract,
    }
    cache_key = make_cache_key(url, cache_params)

    if not no_cache:
        cached = await state.cache.get(cache_key)
        if cached is not None:
            return {**cached, "cached": True}

    formats = ("text", "markdown") if want_both else (output_format,)
    result = await read_url(
        url=url,
        wait=wait,
        proxy=proxy,
        config=cfg,
        fetch_mode=cfg.fetch_mode,
        cdp_url=cdp_url,
        use_shared_browser=True,
        browser_manager=state.browser_manager,
        formats=formats,
    )
    data = asdict(result)
    data["cached"] = False

    if result.error and result.error.startswith("SSRF blocked"):
        raise HTTPException(status_code=400, detail=result.error)

    if not no_cache and not result.error and (result.markdown or result.text):
        await state.cache.set(cache_key, data)

    return data


@app.get("/r/{url:path}", dependencies=[Depends(_verify_auth)])
async def read_get(url: str, request: Request):
    state: _ServerState = request.app.state.llm_reader
    raw_url = url.strip()
    if not raw_url:
        raise HTTPException(status_code=400, detail="URL is required")
    if not raw_url.startswith(("http://", "https://")):
        raw_url = f"https://{raw_url}"

    # Preserve non-server query params on the target URL
    server_opts: Dict[str, Any] = {}
    target_qs = []
    for k, v in request.query_params.multi_items():
        if k in _SERVER_QUERY_KEYS:
            server_opts[k] = v
        else:
            target_qs.append((k, v))
    if target_qs:
        sep = "&" if "?" in raw_url else "?"
        raw_url = f"{raw_url}{sep}{urlencode(target_qs)}"

    payload: Dict[str, Any] = {}
    if "output_format" in server_opts:
        payload["output_format"] = server_opts["output_format"]
    if "fetch_mode" in server_opts:
        payload["fetch_mode"] = server_opts["fetch_mode"]
    if "browser_backend" in server_opts:
        payload["browser_backend"] = server_opts["browser_backend"]
    if "max_characters" in server_opts:
        try:
            payload["max_characters"] = int(server_opts["max_characters"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="max_characters must be an integer") from exc
    if "wait" in server_opts:
        try:
            payload["wait"] = float(server_opts["wait"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="wait must be a number") from exc
    for bool_key in (
        "remove_header_footer",
        "markdown_citations",
        "sanitize_for_llm",
        "keep_images",
        "keep_webpage_links",
    ):
        if bool_key in server_opts:
            payload[bool_key] = _parse_bool_str(server_opts[bool_key])

    no_cache = bool(_parse_bool_str(server_opts.get("no_cache")))
    cfg = _merge_request_config(state.base_config, payload, allow_cdp=False)
    output_format = (payload.get("output_format") or "markdown").lower()
    if output_format not in ("markdown", "text"):
        raise HTTPException(status_code=400, detail="output_format must be 'markdown' or 'text'")

    accept = (request.headers.get("accept") or "").lower()
    want_json = "application/json" in accept

    data = await _execute_read(
        state=state,
        url=raw_url,
        cfg=cfg,
        output_format=output_format,
        want_both=want_json,
        no_cache=no_cache,
        wait=payload.get("wait"),
    )

    if data.get("error") and not (data.get("markdown") or data.get("text")):
        raise HTTPException(status_code=502, detail=data["error"])

    if want_json:
        return JSONResponse(data)

    content = data.get("markdown") if output_format == "markdown" else data.get("text")
    media_type = "text/markdown; charset=utf-8" if output_format == "markdown" else "text/plain; charset=utf-8"
    return PlainTextResponse(content or "", media_type=media_type)


@app.post("/read", dependencies=[Depends(_verify_auth)])
async def read_post(request: Request):
    state: _ServerState = request.app.state.llm_reader
    payload = await _parse_json_dict(request)

    url = payload.get("url")
    if not isinstance(url, str) or not url.strip():
        raise HTTPException(status_code=400, detail="'url' is required and must be a string")
    url = url.strip()

    cfg = _merge_request_config(state.base_config, payload, allow_cdp=state.allow_request_cdp)
    output_format = (payload.get("output_format") or "markdown").lower()
    if output_format not in ("markdown", "text"):
        raise HTTPException(status_code=400, detail="output_format must be 'markdown' or 'text'")

    accept = (request.headers.get("accept") or "").lower()
    want_plain = "text/markdown" in accept or "text/plain" in accept
    no_cache = bool(payload.get("no_cache", False))

    data = await _execute_read(
        state=state,
        url=url,
        cfg=cfg,
        output_format=output_format,
        want_both=not want_plain,
        no_cache=no_cache,
        wait=payload.get("wait"),
        proxy=payload.get("proxy"),
        cdp_url=payload.get("cdp_url") if state.allow_request_cdp else None,
    )

    if want_plain:
        if data.get("error") and not (data.get("markdown") or data.get("text")):
            raise HTTPException(status_code=502, detail=data["error"])
        content = data.get("markdown") if output_format == "markdown" else data.get("text")
        media_type = "text/markdown; charset=utf-8" if output_format == "markdown" else "text/plain; charset=utf-8"
        return PlainTextResponse(content or "", media_type=media_type)

    return JSONResponse(data)


def _extract_crawl_kwargs(state: _ServerState, payload: Dict[str, Any]) -> Dict[str, Any]:
    url = payload.get("url")
    if not isinstance(url, str) or not url.strip():
        raise HTTPException(status_code=400, detail="'url' is required and must be a string")

    cfg = _merge_request_config(state.base_config, payload, allow_cdp=state.allow_request_cdp)
    raw_limit = payload.get("crawl_limit", cfg.crawl_limit)
    try:
        crawl_limit = max(1, min(int(raw_limit), state.max_crawl_limit))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="crawl_limit must be an integer") from exc

    raw_conc = payload.get("max_concurrency", cfg.max_concurrency)
    try:
        max_concurrency = max(1, min(int(raw_conc), 20))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="max_concurrency must be an integer") from exc

    return {
        "base_url": url.strip(),
        "include_parent_url": payload.get("include_parent_url"),
        "include_subdomains": payload.get("include_subdomains"),
        "include_keyword": payload.get("include_keyword"),
        "exclude_keyword": payload.get("exclude_keyword"),
        "include_path": payload.get("include_path"),
        "exclude_path": payload.get("exclude_path"),
        "max_depth": payload.get("max_depth"),
        "crawl_limit": crawl_limit,
        "max_concurrency": max_concurrency,
        "max_retries": payload.get("max_retries"),
        "retry_backoff": payload.get("retry_backoff"),
        "request_delay": payload.get("request_delay"),
        "wait": payload.get("wait"),
        "proxy": payload.get("proxy"),
        "max_characters": payload.get("max_characters"),
        "fetch_mode": payload.get("fetch_mode") or cfg.fetch_mode,
        "output_format": (payload.get("output_format") or "markdown").lower(),
        "cdp_url": payload.get("cdp_url") if state.allow_request_cdp else None,
        "config": cfg,
        "browser_manager": state.browser_manager,
    }


@app.post("/crawl", dependencies=[Depends(_verify_auth)])
async def crawl_post(request: Request):
    state: _ServerState = request.app.state.llm_reader
    payload = await _parse_json_dict(request)
    kwargs = _extract_crawl_kwargs(state, payload)

    if state.base_config.block_private_ips:
        try:
            await validate_url_ssrf_async(kwargs["base_url"], allow_private=False)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"SSRF blocked: {exc}") from exc

    outcome = await crawl_url(**kwargs)
    return JSONResponse(outcome)


@app.post("/crawl/stream", dependencies=[Depends(_verify_auth)])
async def crawl_stream_post(request: Request):
    state: _ServerState = request.app.state.llm_reader
    payload = await _parse_json_dict(request)
    kwargs = _extract_crawl_kwargs(state, payload)

    if state.base_config.block_private_ips:
        try:
            await validate_url_ssrf_async(kwargs["base_url"], allow_private=False)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"SSRF blocked: {exc}") from exc

    queue: asyncio.Queue[Optional[Dict[str, Any]]] = asyncio.Queue()

    async def on_page(item: Dict[str, Any]) -> None:
        await queue.put({"type": "page", **item})

    async def on_error(item: Dict[str, Any]) -> None:
        await queue.put({"type": "error", **item})

    async def _run_crawl() -> None:
        try:
            res = await crawl_url(**kwargs, on_page=on_page, on_error=on_error)
            await queue.put(
                {
                    "type": "done",
                    "total_pages": len(res.get("results", [])),
                    "total_failed": len(res.get("failed_urls", [])),
                }
            )
        except Exception as exc:
            await queue.put({"type": "error", "url": kwargs["base_url"], "error": str(exc)})
        finally:
            await queue.put(None)

    task = asyncio.create_task(_run_crawl())

    async def event_generator():
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield json.dumps(item, ensure_ascii=False) + "\n"
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(
        event_generator(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the llm-reader self-hosted FastAPI server.")
    parser.add_argument("--host", default=os.getenv("LLM_READER_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=_env_int("LLM_READER_PORT", 8000))
    parser.add_argument("--workers", type=int, default=_env_int("LLM_READER_WORKERS", 1))
    parser.add_argument("--reload", action="store_true", help="Enable auto-reload for development")
    args = parser.parse_args()

    is_public_bind = args.host not in ("127.0.0.1", "localhost", "::1")
    has_api_key = bool(os.getenv("LLM_READER_API_KEY", "").strip())
    allow_unauth = _env_bool("LLM_READER_ALLOW_UNAUTHENTICATED", True)

    if is_public_bind and not has_api_key:
        if not allow_unauth:
            raise SystemExit(
                "Refusing to bind to non-loopback address without LLM_READER_API_KEY "
                "(LLM_READER_ALLOW_UNAUTHENTICATED=false)."
            )
        print(
            "Warning: Binding to non-loopback address without LLM_READER_API_KEY. "
            "Set LLM_READER_API_KEY=<secret> to require Bearer token authentication."
        )

    import uvicorn

    uvicorn.run(
        "url_to_llm_text.server:app",
        host=args.host,
        port=args.port,
        workers=1 if args.reload else max(1, args.workers),
        reload=args.reload,
    )


if __name__ == "__main__":  # pragma: no cover
    main()
