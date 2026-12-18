from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path


def _csv(s: str) -> list[str]:
    return [x for x in s.split(",") if x]


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="wikipulse-evals", description="Eval harness for the WikiPulse MCP server")
    sub = p.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="run the eval suite")
    run.add_argument("--suite", default="evals/suite.yaml")
    run.add_argument("--fixture", help="recorded stream the server replays and the oracle reads")
    run.add_argument(
        "--capture-minutes",
        type=float,
        help="record a fresh fixture from the live stream first (needed for a fair web baseline)",
    )
    run.add_argument("--target", default="stdio", help="'stdio', 'inproc' or a Streamable HTTP URL")
    run.add_argument("--layers", type=_csv, default=["contract", "tools", "agent"])
    run.add_argument("--agent", choices=["scripted", "anthropic", "claude-code"], default="scripted")
    run.add_argument("--model")
    run.add_argument("--conditions", type=_csv, default=["mcp"], help="mcp,web")
    run.add_argument("--trials", type=int, default=1)
    run.add_argument("--concurrency", type=int, default=4)
    run.add_argument("--tags", type=_csv, default=[])
    run.add_argument("--out", default="results")
    run.add_argument("--min-pass-rate", type=float, default=0.0, help="fail if the mcp agent pass rate is lower")

    ping = sub.add_parser("ping", help="exit 0 once an MCP server answers stream_status")
    ping.add_argument("url")

    args = p.parse_args(argv)
    if args.cmd == "ping":
        sys.exit(asyncio.run(_ping(args.url)))

    from .runner import RunConfig, run_evals

    fixture = args.fixture
    if args.capture_minutes:
        from wikipulse_mcp.recorder import record

        fixture = str(
            Path(args.out)
            / "captures"
            / f"capture-{time.strftime('%Y%m%d-%H%M%S')}-{int(args.capture_minutes)}m.jsonl.gz"
        )
        print(f"capturing {args.capture_minutes} min of live stream to {fixture} ...", file=sys.stderr)
        asyncio.run(record(fixture, args.capture_minutes * 60))
    if not fixture:
        p.error("--fixture or --capture-minutes is required")

    cfg = RunConfig(
        suite=args.suite,
        fixture=fixture,
        target=args.target,
        layers=args.layers,
        agent=args.agent,
        model=args.model,
        conditions=args.conditions,
        trials=args.trials,
        concurrency=args.concurrency,
        out=args.out,
        tags=args.tags,
    )
    results = asyncio.run(run_evals(cfg))
    print((Path(results["run_dir"]) / "report.md").read_text())
    print(f"results: {results['run_dir']}", file=sys.stderr)

    ok = all(results["gates"].values())
    mcp = results.get("agent", {}).get("summary", {}).get("mcp")
    if mcp and mcp["pass_rate"] < args.min_pass_rate:
        print(f"mcp agent pass rate {mcp['pass_rate']:.0%} < {args.min_pass_rate:.0%}", file=sys.stderr)
        ok = False
    sys.exit(0 if ok else 1)


async def _ping(url: str) -> int:
    from mcp import Client

    try:
        async with Client(url) as client:
            res = await client.call_tool("stream_status", {})
            return 0 if not res.is_error else 1
    except Exception as exc:  # noqa: BLE001
        print(f"ping failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    main()
