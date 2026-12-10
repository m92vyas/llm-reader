# SPDX-License-Identifier: MIT

import argparse
import asyncio
import sys
from importlib.metadata import PackageNotFoundError, version as pkg_version
from typing import List, Optional


def _get_version() -> str:
    for dist_name in ("llm-reader-ai", "llm-reader"):
        try:
            return pkg_version(dist_name)
        except PackageNotFoundError:
            continue
    return "1.2.0"


def main(argv: Optional[List[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        prog="llm-reader-ai",
        description="Convert any webpage URL into clean, LLM-ready text or Markdown.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {_get_version()}",
    )

    subparsers = parser.add_subparsers(dest="command")

    # `llm-reader-ai mcp`
    mcp_parser = subparsers.add_parser(
        "mcp",
        help="Run the Model Context Protocol (MCP) server (stdio by default).",
    )
    mcp_parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http", "sse"),
        default="stdio",
        help="MCP transport protocol (default: stdio).",
    )
    mcp_parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host for HTTP/SSE transports (default: 127.0.0.1).",
    )
    mcp_parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Bind port for HTTP/SSE transports (default: 8000).",
    )

    # `llm-reader-ai server`
    subparsers.add_parser(
        "server",
        help="Run the self-hosted FastAPI + Uvicorn HTTP server (passes remaining flags through).",
        add_help=False,
    )

    # `llm-reader-ai read <url>`
    read_parser = subparsers.add_parser(
        "read",
        help="Read a single URL from the command line and print LLM-ready output.",
    )
    read_parser.add_argument("url", help="Target http:// or https:// URL.")
    read_parser.add_argument(
        "--format",
        dest="output_format",
        choices=("markdown", "text"),
        default="markdown",
        help="Output format (default: markdown).",
    )
    read_parser.add_argument(
        "--fetch-mode",
        choices=("auto", "http", "browser"),
        default="auto",
        help="Fetch strategy (default: auto).",
    )
    read_parser.add_argument(
        "--max-chars",
        type=int,
        default=None,
        help="Truncate output to N characters.",
    )

    args, remaining = parser.parse_known_args(argv)

    if args.command == "mcp":
        from url_to_llm_text.mcp_server import run_mcp_server

        run_mcp_server(transport=args.transport, host=args.host, port=args.port)
        return

    if args.command == "server":
        from url_to_llm_text.server import main as server_main

        sys.argv = [sys.argv[0], *remaining]
        server_main()
        return

    if args.command == "read":
        from url_to_llm_text.get_llm_ready_text import read_url

        result = asyncio.run(
            read_url(
                url=args.url,
                fetch_mode=args.fetch_mode,
                max_characters=args.max_chars,
                formats=(args.output_format,),
            )
        )
        if result.error and not (result.markdown or result.text):
            print(f"Error: {result.error}", file=sys.stderr)
            sys.exit(1)
        out = result.markdown if args.output_format == "markdown" else result.text
        print(out or result.markdown or result.text or "")
        return

    parser.print_help()


if __name__ == "__main__":
    main()
