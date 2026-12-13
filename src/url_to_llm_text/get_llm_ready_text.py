# SPDX-License-Identifier: MIT

import asyncio
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from url_to_llm_text.config import ReadResult, ScraperConfig, load_config
from url_to_llm_text.get_html_text import BrowserManager, fetch_page_details
from url_to_llm_text.get_llm_input_text import (
    extract_title,
    get_processed_text,
    get_processed_text_and_links,
)


async def url_to_llm_text(
    url: str,
    wait: Optional[float] = None,
    user_agent: Optional[str] = None,
    html_parser: Optional[str] = None,
    keep_images: Optional[bool] = None,
    remove_svg_image: Optional[bool] = None,
    remove_gif_image: Optional[bool] = None,
    remove_image_types: Optional[List[str]] = None,
    keep_webpage_links: Optional[bool] = None,
    remove_script_tag: Optional[bool] = None,
    remove_style_tag: Optional[bool] = None,
    remove_tags: Optional[List[str]] = None,
    remove_header_footer: Optional[bool] = None,
    proxy: Optional[Union[str, Dict[str, Any], List[Union[str, Dict[str, Any]]]]] = None,
    max_characters: Optional[int] = None,
    config: Optional[Union[ScraperConfig, Dict[str, Any], str]] = None,
    fetch_mode: Optional[str] = None,
    output_format: Optional[str] = None,
    markdown_citations: Optional[bool] = None,
    sanitize_for_llm: Optional[bool] = None,
    cdp_url: Optional[str] = None,
    html_fetcher: Optional[Union[str, Callable[..., Any]]] = None,
    external_fetch_mode: Optional[str] = None,
    use_shared_browser: Optional[bool] = None,
    browser_manager: Optional[BrowserManager] = None,
) -> str:
    """
    Main function to scrape a URL and return clean LLM-friendly text or Markdown.

    Args:
        url (str): The target URL.
        wait (float, optional): Extra wait seconds. Defaults to config.
        user_agent (str, optional): Custom user-agent string. Defaults to config.
        html_parser (str, optional): Parser to use (e.g., 'lxml'). Defaults to config.
        keep_images (bool, optional): Keep image links. Defaults to config.
        remove_svg_image (bool, optional): Remove SVG image links. Defaults to config.
        remove_gif_image (bool, optional): Remove GIF image links. Defaults to config.
        remove_image_types (list, optional): List of image file extensions to remove.
        keep_webpage_links (bool, optional): Keep hyperlinks. Defaults to config.
        remove_script_tag (bool, optional): Remove <script> tags. Defaults to config.
        remove_style_tag (bool, optional): Remove <style> tags. Defaults to config.
        remove_tags (list, optional): List of additional HTML tags to remove.
        remove_header_footer (bool, optional): Remove <header>, <footer>, <nav>, <aside>. Defaults to config.
        proxy (str, dict, or list, optional): Proxy URL, dict, or list of proxies for rotation.
        max_characters (int, optional): Max character count in output (default unlimited).
        config (ScraperConfig, dict, or str, optional): Configuration object or path to YAML/JSON.
        fetch_mode (str, optional): 'auto' (HTTP first -> browser fallback), 'http', or 'browser'.
        output_format (str, optional): 'text' (inscriptis layout) or 'markdown'.
        markdown_citations (bool, optional): Convert links to numbered [n] + References in markdown mode.
        sanitize_for_llm (bool, optional): Strip hidden elements & zero-width chars.
        cdp_url (str, optional): Remote CDP WebSocket URL for external headless browsers.
        html_fetcher (callable, optional): Custom sync/async function(url) -> html for external APIs.

    Returns:
        str: LLM-ready processed web page text or Markdown.
    """
    try:
        cfg = load_config(config)

        page_source, _, _, error = await fetch_page_details(
            url=url,
            wait=wait,
            user_agent=user_agent,
            proxy=proxy,
            config=cfg,
            fetch_mode=fetch_mode,
            cdp_url=cdp_url,
            html_fetcher=html_fetcher,
            external_fetch_mode=external_fetch_mode,
            use_shared_browser=use_shared_browser,
            browser_manager=browser_manager,
        )

        if not page_source:
            if error:
                print("Error while scraping url: ", error)
            return ""

        llm_text = await get_processed_text(
            page_source=page_source,
            base_url=url,
            html_parser=html_parser,
            keep_images=keep_images,
            remove_svg_image=remove_svg_image,
            remove_gif_image=remove_gif_image,
            remove_image_types=remove_image_types,
            keep_webpage_links=keep_webpage_links,
            remove_script_tag=remove_script_tag,
            remove_style_tag=remove_style_tag,
            remove_header_footer=remove_header_footer,
            remove_tags=remove_tags,
            max_characters=max_characters,
            output_format=output_format,
            markdown_citations=markdown_citations,
            sanitize_for_llm=sanitize_for_llm,
            config=cfg,
        )

        return llm_text
    except Exception as e:
        print("Error while scraping url: ", str(e))
        return ""


async def read_url(
    url: str,
    wait: Optional[float] = None,
    user_agent: Optional[str] = None,
    html_parser: Optional[str] = None,
    keep_images: Optional[bool] = None,
    remove_svg_image: Optional[bool] = None,
    remove_gif_image: Optional[bool] = None,
    remove_image_types: Optional[List[str]] = None,
    keep_webpage_links: Optional[bool] = None,
    remove_script_tag: Optional[bool] = None,
    remove_style_tag: Optional[bool] = None,
    remove_tags: Optional[List[str]] = None,
    remove_header_footer: Optional[bool] = None,
    proxy: Optional[Union[str, Dict[str, Any], List[Union[str, Dict[str, Any]]]]] = None,
    max_characters: Optional[int] = None,
    config: Optional[Union[ScraperConfig, Dict[str, Any], str]] = None,
    fetch_mode: Optional[str] = None,
    markdown_citations: Optional[bool] = None,
    sanitize_for_llm: Optional[bool] = None,
    cdp_url: Optional[str] = None,
    html_fetcher: Optional[Union[str, Callable[..., Any]]] = None,
    external_fetch_mode: Optional[str] = None,
    use_shared_browser: Optional[bool] = None,
    browser_manager: Optional[BrowserManager] = None,
    formats: Optional[Tuple[str, ...]] = None,
) -> ReadResult:
    """
    Scrape a URL and return a structured `ReadResult` containing both
    plain `text` and `markdown`, plus `title`, `links`, `status_code`, and `fetch_method`.
    """
    try:
        cfg = load_config(config)
        want_formats = set(formats) if formats else {"text", "markdown"}

        page_source, status_code, fetch_method, error = await fetch_page_details(
            url=url,
            wait=wait,
            user_agent=user_agent,
            proxy=proxy,
            config=cfg,
            fetch_mode=fetch_mode,
            cdp_url=cdp_url,
            html_fetcher=html_fetcher,
            external_fetch_mode=external_fetch_mode,
            use_shared_browser=use_shared_browser,
            browser_manager=browser_manager,
        )

        if not page_source:
            return ReadResult(
                url=url,
                status_code=status_code,
                fetch_method=fetch_method,
                error=error or "Empty page source",
            )

        title = await asyncio.to_thread(extract_title, page_source, html_parser or cfg.html_parser)

        text_out = ""
        links: List[str] = []
        if "text" in want_formats:
            text_out, links = await get_processed_text_and_links(
                page_source=page_source,
                base_url=url,
                html_parser=html_parser,
                keep_images=keep_images,
                remove_svg_image=remove_svg_image,
                remove_gif_image=remove_gif_image,
                remove_image_types=remove_image_types,
                keep_webpage_links=keep_webpage_links,
                remove_script_tag=remove_script_tag,
                remove_style_tag=remove_style_tag,
                remove_tags=remove_tags,
                remove_header_footer=remove_header_footer,
                max_characters=max_characters,
                output_format="text",
                sanitize_for_llm=sanitize_for_llm,
                config=cfg,
            )

        md_out = ""
        if "markdown" in want_formats:
            if "text" in want_formats:
                md_out = await get_processed_text(
                    page_source=page_source,
                    base_url=url,
                    html_parser=html_parser,
                    keep_images=keep_images,
                    remove_svg_image=remove_svg_image,
                    remove_gif_image=remove_gif_image,
                    remove_image_types=remove_image_types,
                    keep_webpage_links=keep_webpage_links,
                    remove_script_tag=remove_script_tag,
                    remove_style_tag=remove_style_tag,
                    remove_tags=remove_tags,
                    remove_header_footer=remove_header_footer,
                    max_characters=max_characters,
                    output_format="markdown",
                    markdown_citations=markdown_citations,
                    sanitize_for_llm=sanitize_for_llm,
                    config=cfg,
                )
            else:
                md_out, links = await get_processed_text_and_links(
                    page_source=page_source,
                    base_url=url,
                    html_parser=html_parser,
                    keep_images=keep_images,
                    remove_svg_image=remove_svg_image,
                    remove_gif_image=remove_gif_image,
                    remove_image_types=remove_image_types,
                    keep_webpage_links=keep_webpage_links,
                    remove_script_tag=remove_script_tag,
                    remove_style_tag=remove_style_tag,
                    remove_tags=remove_tags,
                    remove_header_footer=remove_header_footer,
                    max_characters=max_characters,
                    output_format="markdown",
                    markdown_citations=markdown_citations,
                    sanitize_for_llm=sanitize_for_llm,
                    config=cfg,
                )

        return ReadResult(
            url=url,
            title=title,
            text=text_out,
            markdown=md_out,
            links=links,
            status_code=status_code,
            fetch_method=fetch_method,
            error=error,
        )
    except Exception as e:
        return ReadResult(url=url, error=str(e))
