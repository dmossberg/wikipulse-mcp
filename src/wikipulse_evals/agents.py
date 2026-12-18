"""Agents under test and the toolboxes they can be given.

* `mcp` condition: the agent sees exactly the tools the MCP server advertises.
* `web` condition: the agent only has a generic `fetch_url` tool, the way a chat LLM with web
  access would. This is the baseline that shows whether the MCP server is actually needed.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urljoin, urlsplit

import httpx
from mcp import Client

from wikipulse_mcp.events import USER_AGENT

from .contract import result_json
from .suite import AgentTask, extract

MAX_TOOL_RESULT_CHARS = 20_000
ANSWER_RE = re.compile(r"<answer>\s*(\{.*?\})\s*</answer>", re.S)

SYSTEM_MCP = """You are a news-desk analyst. Your tools are connected to a server that is \
watching the live stream of every edit made on Wikipedia and its sister projects. Answer the \
user's question using the tools; call only what you need. Finish with the final answer as JSON \
inside <answer></answer> tags using exactly these keys and types: {schema}. Use null for \
anything you cannot determine from tool output; do not guess."""

SYSTEM_WEB = """You are a news-desk analyst with web access through the fetch_url tool (HTTP \
GET, returns at most 100 KB of the body, 15 second timeout). The current time is {now} UTC. \
Answer the user's question about what is happening on Wikipedia right now; call only what you \
need. Finish with the final answer as JSON inside <answer></answer> tags using exactly these \
keys and types: {schema}. Use null for anything you cannot determine; do not guess."""


SYSTEM_CLAUDE_CODE_WEB = SYSTEM_WEB.replace(
    "fetch_url tool (HTTP GET, returns at most 100 KB of the body, 15 second timeout)", "WebFetch tool"
)


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any]
    is_error: bool
    latency_s: float
    result_chars: int


@dataclass
class AgentRun:
    answer: dict[str, Any] | None = None
    final_text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0
    error: str | None = None
    transcript: list[dict[str, Any]] = field(default_factory=list)


class Toolbox(Protocol):
    system: str

    async def specs(self) -> list[dict[str, Any]]: ...
    async def call(self, name: str, args: dict[str, Any]) -> tuple[str, bool]: ...


class MCPToolbox:
    system = SYSTEM_MCP

    def __init__(self, client: Client, server_config: dict[str, Any] | None = None) -> None:
        self.client = client
        self.server_config = server_config  # how an out-of-process agent (Claude Code) reaches the same server

    async def specs(self) -> list[dict[str, Any]]:
        tools = (await self.client.list_tools()).tools
        return [{"name": t.name, "description": t.description or "", "input_schema": t.input_schema} for t in tools]

    async def call(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        res = await self.client.call_tool(name, args)
        body = result_json(res)
        text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
        return text[:MAX_TOOL_RESULT_CHARS], res.is_error


class WebToolbox:
    system = SYSTEM_WEB
    max_bytes = 100_000
    timeout_s = 15.0

    async def specs(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "fetch_url",
                "description": "HTTP GET a URL and return the status, content type and up to 100 KB of the body.",
                "input_schema": {
                    "type": "object",
                    "properties": {"url": {"type": "string", "description": "Absolute http(s) URL."}},
                    "required": ["url"],
                },
            }
        ]

    async def call(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        if name != "fetch_url":
            return f"unknown tool {name}", True
        chunks: list[bytes] = []
        size = 0
        status, ctype, note = 0, "", ""
        try:
            url = str(args["url"])
            async with (
                asyncio.timeout(self.timeout_s),
                httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, timeout=self.timeout_s) as http,
            ):
                for _ in range(MAX_REDIRECTS + 1):
                    await _require_public(url)
                    async with http.stream("GET", url) as resp:
                        if resp.has_redirect_location:
                            url = urljoin(url, resp.headers["location"])
                            continue
                        status, ctype = resp.status_code, resp.headers.get("content-type", "")
                        async for chunk in resp.aiter_bytes():
                            chunks.append(chunk)
                            size += len(chunk)
                            if size >= self.max_bytes:
                                note = "[truncated at 100 KB]"
                                break
                        break
                else:
                    return f"fetch failed: more than {MAX_REDIRECTS} redirects", True
        except TimeoutError:
            note = "[timed out after 15 s; partial body]"
        except (httpx.HTTPError, KeyError, ValueError, OSError) as exc:
            return f"fetch failed: {exc!r}", True
        body = b"".join(chunks)[: self.max_bytes].decode("utf-8", "replace")
        text = f"status: {status}\ncontent-type: {ctype}\n{note}\n\n{body}"
        return text[:MAX_TOOL_RESULT_CHARS], status >= 400 or status == 0


MAX_REDIRECTS = 5


async def _require_public(url: str) -> None:
    """The web baseline may only reach the public internet, never loopback, private or metadata hosts."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("only absolute http(s) URLs are allowed")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    infos = await asyncio.get_running_loop().getaddrinfo(parts.hostname, port)
    for *_, addr in infos:
        if not ipaddress.ip_address(addr[0]).is_global:
            raise ValueError(f"{parts.hostname} resolves to non-public address {addr[0]}")


def _schema(task: AgentTask) -> str:
    return json.dumps(task.answer)


def parse_answer(text: str) -> dict[str, Any] | None:
    matches = ANSWER_RE.findall(text)
    if not matches:
        return None
    try:
        data = json.loads(matches[-1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


class Agent(Protocol):
    name: str

    async def run(self, task: AgentTask, toolbox: Toolbox) -> AgentRun: ...


class ScriptedAgent:
    """Perfect-policy agent: replays each task's reference calls through the real MCP connection.

    It needs no API key, so CI can exercise the full agent-layer plumbing (transport, tool
    results, answer extraction, grading). It is a harness self-test, not a model eval.
    """

    name = "scripted"

    async def run(self, task: AgentTask, toolbox: Toolbox) -> AgentRun:
        out = AgentRun()
        start = time.perf_counter()
        results: dict[str, Any] = {}
        for ref_name, ref in task.refs.items():
            t0 = time.perf_counter()
            text, is_error = await toolbox.call(ref.tool, ref.args)
            out.tool_calls.append(ToolCall(ref.tool, ref.args, is_error, time.perf_counter() - t0, len(text)))
            results[ref_name] = json.loads(text) if not is_error else {}
        out.answer = {k: extract(results[e.ref], e.path) for k, e in task.expect.items()}
        out.final_text = f"<answer>{json.dumps(out.answer)}</answer>"
        out.turns = 1
        out.latency_s = time.perf_counter() - start
        return out


class AnthropicAgent:
    def __init__(self, model: str, max_turns: int = 12, max_tokens: int = 2048) -> None:
        from anthropic import AsyncAnthropic

        self.client = AsyncAnthropic(max_retries=5)
        self.model = model
        self.max_turns = max_turns
        self.max_tokens = max_tokens
        self.name = f"anthropic:{model}"

    async def run(self, task: AgentTask, toolbox: Toolbox) -> AgentRun:
        out = AgentRun()
        start = time.perf_counter()
        system = toolbox.system.format(schema=_schema(task), now=datetime.now(UTC).isoformat(timespec="seconds"))
        tools = await toolbox.specs()
        messages: list[dict[str, Any]] = [{"role": "user", "content": task.prompt}]
        try:
            for _ in range(self.max_turns):
                out.turns += 1
                resp = await self.client.messages.create(
                    model=self.model, max_tokens=self.max_tokens, system=system, tools=tools, messages=messages
                )
                out.input_tokens += resp.usage.input_tokens
                out.output_tokens += resp.usage.output_tokens
                content = [b.model_dump(mode="json", exclude_none=True) for b in resp.content]
                messages.append({"role": "assistant", "content": content})
                uses = [b for b in resp.content if b.type == "tool_use"]
                if not uses:
                    break
                results = []
                for use in uses:
                    t0 = time.perf_counter()
                    text, is_error = await toolbox.call(use.name, dict(use.input))
                    out.tool_calls.append(
                        ToolCall(use.name, dict(use.input), is_error, time.perf_counter() - t0, len(text))
                    )
                    results.append(
                        {"type": "tool_result", "tool_use_id": use.id, "content": text, "is_error": is_error}
                    )
                messages.append({"role": "user", "content": results})
            final = messages[-1]
            if final["role"] == "assistant":
                out.final_text = "".join(b.get("text", "") for b in final["content"] if b.get("type") == "text")
            out.answer = parse_answer(out.final_text)
        except Exception as exc:  # recorded as a failed trial, not a harness crash
            out.error = f"{type(exc).__name__}: {exc}"
        out.latency_s = time.perf_counter() - start
        out.transcript = [{"role": "system", "content": system}, *messages]
        return out


class ClaudeCodeAgent:
    """Headless Claude Code (`claude -p`), billed to a Pro/Max subscription via CLAUDE_CODE_OAUTH_TOKEN.

    mcp condition: no built-in tools, only the WikiPulse server under test (same fixture or URL).
    web condition: only Claude Code's WebFetch tool. Both use the harness's system prompt.
    """

    PREFIX = "mcp__wikipulse__"

    def __init__(self, model: str, max_turns: int = 12, timeout_s: float = 600) -> None:
        if not shutil.which("claude"):
            raise SystemExit("claude CLI not found: npm i -g @anthropic-ai/claude-code")
        self.model, self.max_turns, self.timeout_s = model, max_turns, timeout_s
        self.name = f"claude-code:{model}"

    def _args(self, task: AgentTask, toolbox: Toolbox, cwd: str) -> tuple[list[str], str]:
        now = datetime.now(UTC).isoformat(timespec="seconds")
        args = ["claude", "-p", task.prompt, "--output-format", "stream-json", "--verbose", "--model", self.model]
        args += ["--max-turns", str(self.max_turns), "--no-session-persistence", "--setting-sources", ""]
        if isinstance(toolbox, MCPToolbox):
            if not toolbox.server_config:
                raise ValueError("claude-code needs --target stdio or an HTTP URL, not inproc")
            cfg = Path(cwd) / "mcp.json"
            cfg.write_text(json.dumps({"mcpServers": {"wikipulse": toolbox.server_config}}))
            system = SYSTEM_MCP.format(schema=_schema(task))
            args += ["--tools", "", "--mcp-config", str(cfg), "--strict-mcp-config", "--allowedTools", "mcp__wikipulse"]
        else:
            system = SYSTEM_CLAUDE_CODE_WEB.format(schema=_schema(task), now=now)
            args += ["--tools", "WebFetch", "--allowedTools", "WebFetch", "--strict-mcp-config"]
        return [*args, "--system-prompt", system], system

    async def run(self, task: AgentTask, toolbox: Toolbox) -> AgentRun:
        out = AgentRun()
        start = time.perf_counter()
        events: list[dict[str, Any]] = []
        try:
            with tempfile.TemporaryDirectory() as cwd:
                args, system = self._args(task, toolbox, cwd)
                out.transcript.append({"role": "system", "content": system})
                env = dict(os.environ)
                if env.get("CLAUDE_CODE_OAUTH_TOKEN"):
                    env.pop("ANTHROPIC_API_KEY", None)  # Claude Code would prefer the API key over the subscription
                proc = await asyncio.create_subprocess_exec(
                    *args,
                    cwd=cwd,
                    env=env,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    stdout, stderr = await asyncio.wait_for(proc.communicate(), self.timeout_s)
                except TimeoutError:
                    proc.kill()
                    raise
            for line in stdout.decode().splitlines():
                if line.strip().startswith("{"):
                    events.append(json.loads(line))
            self._parse(events, out)
            if proc.returncode and not out.final_text:
                out.error = f"claude exited {proc.returncode}: {stderr.decode()[-500:]}"
        except Exception as exc:  # recorded as a failed trial, not a harness crash
            out.error = f"{type(exc).__name__}: {exc}"
        out.transcript += events
        out.latency_s = time.perf_counter() - start
        return out

    def _parse(self, events: list[dict[str, Any]], out: AgentRun) -> None:
        calls: dict[str, ToolCall] = {}
        for ev in events:
            content = (ev.get("message") or {}).get("content")
            if ev.get("type") == "assistant" and isinstance(content, list):
                for block in content:
                    if block.get("type") == "tool_use":
                        name = block["name"].removeprefix(self.PREFIX)
                        calls[block["id"]] = ToolCall(name, block.get("input") or {}, False, 0.0, 0)
                        out.tool_calls.append(calls[block["id"]])
            elif ev.get("type") == "user" and isinstance(content, list):
                for block in content:
                    if block.get("type") == "tool_result" and block.get("tool_use_id") in calls:
                        call = calls[block["tool_use_id"]]
                        call.is_error = bool(block.get("is_error"))
                        call.result_chars = len(json.dumps(block.get("content")))
            elif ev.get("type") == "result":
                usage = ev.get("usage") or {}
                out.input_tokens = sum(
                    usage.get(k, 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
                )
                out.output_tokens = usage.get("output_tokens", 0)
                out.turns = ev.get("num_turns", 0)
                out.final_text = ev.get("result") or ""
                if ev.get("is_error"):
                    out.error = f"claude result error: {ev.get('subtype')}"
        out.answer = parse_answer(out.final_text)


def make_agent(kind: str, model: str | None) -> Agent:
    if kind == "scripted":
        return ScriptedAgent()
    if kind == "anthropic":
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise SystemExit("ANTHROPIC_API_KEY is not set")
        return AnthropicAgent(model or os.environ.get("WIKIPULSE_MODEL") or "claude-sonnet-4-6")
    if kind == "claude-code":
        if not (os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")):
            raise SystemExit("set CLAUDE_CODE_OAUTH_TOKEN (claude setup-token) or ANTHROPIC_API_KEY")
        return ClaudeCodeAgent(model or os.environ.get("WIKIPULSE_MODEL") or "sonnet")
    raise SystemExit(f"unknown agent {kind}")
