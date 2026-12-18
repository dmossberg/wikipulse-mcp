"""Orchestrates the three eval layers and writes results to disk."""

from __future__ import annotations

import asyncio
import json
import statistics
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .agents import AgentRun, MCPToolbox, WebToolbox, make_agent
from .connect import connect
from .contract import result_json, run_contract
from .graders import grade_agent, grade_tool
from .oracle import Oracle
from .report import write_report
from .suite import AgentTask, Suite, load_suite


@dataclass
class RunConfig:
    suite: str
    fixture: str
    target: str = "stdio"
    layers: list[str] = field(default_factory=lambda: ["contract", "tools", "agent"])
    agent: str = "scripted"
    model: str | None = None
    conditions: list[str] = field(default_factory=lambda: ["mcp"])
    trials: int = 1
    concurrency: int = 4
    out: str = "results"
    tags: list[str] = field(default_factory=list)


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    return values[min(len(values) - 1, int(round(q * (len(values) - 1))))]


async def _tool_layer(client, suite: Suite, oracle: Oracle) -> list[dict[str, Any]]:
    out = []
    for task in suite.tool_tasks:
        res = await client.call_tool(task.tool, task.args)
        actual = result_json(res)
        expected = oracle.call(task.tool, task.args)
        ok, problems = (False, [str(actual)[:300]]) if res.is_error else grade_tool(task, actual, expected)
        out.append({"id": task.id, "tool": task.tool, "args": task.args, "pass": ok, "problems": problems})
    return out


async def _agent_trial(agent, task: AgentTask, toolbox, oracle: Oracle, condition: str, trial: int, sem) -> dict:
    async with sem:
        run: AgentRun = await agent.run(task, toolbox)
    refs = {name: oracle.call(ref.tool, ref.args) for name, ref in task.refs.items()}
    names = [c.name for c in run.tool_calls]
    grade = grade_agent(task, run.answer, refs, names, check_trajectory=condition == "mcp")
    if run.error:
        grade["pass"] = False
    return {
        "task": task.id,
        "condition": condition,
        "trial": trial,
        "agent": agent.name,
        "pass": grade["pass"],
        "grade": grade,
        "answer": run.answer,
        "tool_calls": [asdict(c) for c in run.tool_calls],
        "turns": run.turns,
        "input_tokens": run.input_tokens,
        "output_tokens": run.output_tokens,
        "latency_s": round(run.latency_s, 3),
        "error": run.error,
        "final_text": run.final_text,
        "_transcript": run.transcript,
    }


def summarize_agent(trials: list[dict[str, Any]]) -> dict[str, Any]:
    by_cond: dict[str, Any] = {}
    for cond in sorted({t["condition"] for t in trials}):
        ts = [t for t in trials if t["condition"] == cond]
        tasks: dict[str, list[dict]] = {}
        for t in ts:
            tasks.setdefault(t["task"], []).append(t)
        per_task = {
            tid: {
                "trials": len(rs),
                "passes": sum(r["pass"] for r in rs),
                "pass_rate": sum(r["pass"] for r in rs) / len(rs),
                "pass_at_k": any(r["pass"] for r in rs),
                "pass_hat_k": all(r["pass"] for r in rs),
                "mean_tool_calls": statistics.mean(len(r["tool_calls"]) for r in rs),
                "mean_tokens": statistics.mean(r["input_tokens"] + r["output_tokens"] for r in rs),
                "p50_latency_s": _pct([r["latency_s"] for r in rs], 0.5),
            }
            for tid, rs in tasks.items()
        }
        lat = [t["latency_s"] for t in ts]
        by_cond[cond] = {
            "trials": len(ts),
            "pass_rate": sum(t["pass"] for t in ts) / len(ts),
            "answer_accuracy": sum(t["grade"]["answer_ok"] for t in ts) / len(ts),
            "tasks_pass_at_k": sum(v["pass_at_k"] for v in per_task.values()) / len(per_task),
            "tasks_pass_hat_k": sum(v["pass_hat_k"] for v in per_task.values()) / len(per_task),
            "mean_tool_calls": statistics.mean(len(t["tool_calls"]) for t in ts),
            "tool_errors": sum(c["is_error"] for t in ts for c in t["tool_calls"]),
            "input_tokens": sum(t["input_tokens"] for t in ts),
            "output_tokens": sum(t["output_tokens"] for t in ts),
            "p50_latency_s": _pct(lat, 0.5),
            "p95_latency_s": _pct(lat, 0.95),
            "errors": sum(bool(t["error"]) for t in ts),
            "per_task": per_task,
        }
    return by_cond


def _server_config(cfg: RunConfig) -> dict[str, Any] | None:
    """MCP client config that reaches the same server under test from another process."""
    if cfg.target.startswith("http"):
        return {"type": "http", "url": cfg.target}
    if cfg.target == "stdio":
        return {
            "command": sys.executable,
            "args": ["-m", "wikipulse_mcp", "serve", "--replay", str(Path(cfg.fixture).resolve())],
        }
    return None


async def run_evals(cfg: RunConfig) -> dict[str, Any]:
    suite = load_suite(cfg.suite)
    if cfg.tags:
        suite.agent_tasks = [t for t in suite.agent_tasks if set(t.tags) & set(cfg.tags)]
    oracle = Oracle(cfg.fixture)
    run_id = time.strftime("%Y%m%d-%H%M%S")
    run_dir = Path(cfg.out) / run_id
    (run_dir / "transcripts").mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    results: dict[str, Any] = {"run_id": run_id, "suite": suite.name, "config": asdict(cfg)}

    async with connect(cfg.target, cfg.fixture) as client:
        status = result_json(await client.call_tool("stream_status", {}))
        results["server_status"] = status
        expected_as_of = oracle.stream_status()["as_of"]
        if status.get("as_of") != expected_as_of:
            raise SystemExit(
                f"server as_of {status.get('as_of')} != fixture as_of {expected_as_of}: "
                "the server is not replaying the same fixture the oracle reads"
            )
        if "contract" in cfg.layers:
            results["contract"] = await run_contract(client)
        if "tools" in cfg.layers:
            results["tools"] = await _tool_layer(client, suite, oracle)
        if "agent" in cfg.layers:
            agent = make_agent(cfg.agent, cfg.model)
            sem = asyncio.Semaphore(cfg.concurrency)
            jobs = []
            for cond in cfg.conditions:
                toolbox = MCPToolbox(client, _server_config(cfg)) if cond == "mcp" else WebToolbox()
                for task in suite.agent_tasks:
                    for trial in range(cfg.trials):
                        jobs.append(_agent_trial(agent, task, toolbox, oracle, cond, trial, sem))
            trials = await asyncio.gather(*jobs)
            with (run_dir / "trials.jsonl").open("w") as fh:
                for t in trials:
                    transcript = t.pop("_transcript")
                    if transcript:
                        name = f"{t['condition']}__{t['task']}__{t['trial']}.json"
                        (run_dir / "transcripts" / name).write_text(json.dumps(transcript, indent=1, default=str))
                    fh.write(json.dumps(t, default=str) + "\n")
            results["agent"] = {"agent": agent.name, "summary": summarize_agent(trials), "trials": trials}

    results["elapsed_s"] = round(time.perf_counter() - started, 1)
    results["gates"] = {
        "contract": all(c["pass"] for c in results.get("contract", [])),
        "tools": all(t["pass"] for t in results.get("tools", [])),
    }
    (run_dir / "summary.json").write_text(
        json.dumps(
            {k: v for k, v in results.items() if k != "agent"}
            | (
                {"agent": {"agent": results["agent"]["agent"], "summary": results["agent"]["summary"]}}
                if "agent" in results
                else {}
            ),
            indent=2,
            default=str,
        )
    )
    write_report(results, run_dir / "report.md")
    results["run_dir"] = str(run_dir)
    return results
