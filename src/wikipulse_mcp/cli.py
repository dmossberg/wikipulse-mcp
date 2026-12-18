from __future__ import annotations

import argparse
import asyncio
import logging
import sys


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="wikipulse-mcp", description="Wikipedia live-edit MCP server")
    sub = parser.add_subparsers(dest="cmd", required=True)

    serve = sub.add_parser("serve", help="run the MCP server")
    serve.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--replay", metavar="FIXTURE", help="replay a recorded fixture instead of the live stream")
    serve.add_argument("--speed", type=float, default=0.0, help="replay speed multiplier (0 = load instantly)")
    serve.add_argument("--retention-minutes", type=float, default=60.0)

    rec = sub.add_parser("record", help="record the live stream to a fixture")
    rec.add_argument("out")
    rec.add_argument("--minutes", type=float, default=10.0)

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.cmd == "record":
        from .recorder import record

        n = asyncio.run(record(args.out, args.minutes * 60))
        logging.getLogger("wikipulse").info("wrote %d events to %s", n, args.out)
        return

    from .server import serve as run_server

    run_server(
        transport=args.transport,
        host=args.host,
        port=args.port,
        replay=args.replay,
        speed=args.speed,
        retention_minutes=args.retention_minutes,
    )
