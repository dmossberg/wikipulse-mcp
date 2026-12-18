"""Layer 1: protocol and tool-design contract checks against a running server."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from mcp import Client

MAX_RESULT_BYTES = 16_000  # keep tool output small enough to be cheap in an LLM context
MAX_LATENCY_S = 2.0
SAMPLE_ARGS = {"page_activity": {"title": "Main Page"}}
INVALID_CALLS = [
    ("trending_pages", {"window_minutes": 0}),
    ("trending_pages", {"limit": 1000}),
    ("page_activity", {"title": ""}),
    ("spiking_pages", {"window_minutes": "five"}),
]


def result_json(result: Any) -> Any:
    if result.structured_content is not None:
        return result.structured_content
    text = "".join(getattr(c, "text", "") for c in result.content)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


async def run_contract(client: Client) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"check": name, "pass": bool(ok), "detail": detail})

    info = client.server_info
    check("server.identifies_itself", info is not None and bool(info.name), repr(info))
    check("server.has_instructions", bool(client.instructions and len(client.instructions) > 100))

    tools = (await client.list_tools()).tools
    check("tools.listed", len(tools) >= 3, f"{len(tools)} tools")
    for t in tools:
        props = t.input_schema.get("properties", {})
        undocumented = [p for p, s in props.items() if not s.get("description")]
        check(f"{t.name}.snake_case_name", bool(re.fullmatch(r"[a-z][a-z0-9_]{2,40}", t.name)))
        check(
            f"{t.name}.description",
            bool(t.description and len(t.description) >= 60),
            f"{len(t.description or '')} chars",
        )
        check(f"{t.name}.params_documented", not undocumented, f"missing: {undocumented}")
        check(f"{t.name}.read_only_annotation", bool(t.annotations and t.annotations.read_only_hint))

        args = SAMPLE_ARGS.get(t.name, {})
        start = time.perf_counter()
        res = await client.call_tool(t.name, args)
        elapsed = time.perf_counter() - start
        body = result_json(res)
        size = len(json.dumps(body))
        check(f"{t.name}.call_ok", not res.is_error, "" if not res.is_error else str(body)[:200])
        check(f"{t.name}.structured_output", isinstance(body, dict))
        check(f"{t.name}.has_as_of", isinstance(body, dict) and "as_of" in body)
        check(f"{t.name}.result_size", size <= MAX_RESULT_BYTES, f"{size} bytes")
        check(f"{t.name}.latency", elapsed <= MAX_LATENCY_S, f"{elapsed:.3f}s")

    for name, args in INVALID_CALLS:
        res = await client.call_tool(name, args)
        check(f"{name}.rejects_{'_'.join(args)}={list(args.values())[0]!r}", res.is_error)

    a = result_json(await client.call_tool("trending_pages", {"window_minutes": 10}))
    b = result_json(await client.call_tool("trending_pages", {"window_minutes": 10}))
    check("trending_pages.deterministic_on_replay", a == b)
    return checks
