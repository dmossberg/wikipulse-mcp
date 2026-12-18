"""Markdown report for a run."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _mark(ok: bool) -> str:
    return "PASS" if ok else "FAIL"


def write_report(results: dict[str, Any], path: Path) -> str:
    cfg = results["config"]
    st = results.get("server_status", {})
    lines = [
        f"# WikiPulse eval run `{results['run_id']}`",
        "",
        f"- Suite: `{results['suite']}`; target: `{cfg['target']}`; fixture: `{cfg['fixture']}`",
        f"- Stream window: {st.get('coverage_minutes')} min of history, {st.get('events_in_window')} events, "
        f"as_of {st.get('as_of')}",
        f"- Elapsed: {results.get('elapsed_s')} s",
        "",
    ]
    if "contract" in results:
        c = results["contract"]
        failed = [x for x in c if not x["pass"]]
        lines += [f"## Layer 1: protocol contract: {len(c) - len(failed)}/{len(c)} checks pass", ""]
        for x in failed:
            lines.append(f"- FAIL `{x['check']}` {x['detail']}")
        lines.append("")
    if "tools" in results:
        t = results["tools"]
        passed = sum(x["pass"] for x in t)
        lines += [
            f"## Layer 2: tool correctness vs oracle: {passed}/{len(t)} tasks pass",
            "",
            "| Task | Tool | Result | Detail |",
            "|---|---|---|---|",
        ]
        for x in t:
            lines.append(f"| {x['id']} | `{x['tool']}` | {_mark(x['pass'])} | {'; '.join(x['problems'])[:160]} |")
        lines.append("")
    if "agent" in results:
        a = results["agent"]
        summ = a["summary"]
        lines += [
            f"## Layer 3: agent evals ({a['agent']}, {cfg['trials']} trial(s) per task)",
            "",
            "| Condition | Pass rate | Answer accuracy | Tasks pass@k | Tasks pass^k | Mean tool calls | "
            "Tool errors | Tokens in/out | p50 / p95 latency |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for cond, s in summ.items():
            lines.append(
                f"| {cond} | {s['pass_rate']:.0%} | {s['answer_accuracy']:.0%} | {s['tasks_pass_at_k']:.0%} | "
                f"{s['tasks_pass_hat_k']:.0%} | {s['mean_tool_calls']:.1f} | {s['tool_errors']} | "
                f"{s['input_tokens']:,}/{s['output_tokens']:,} | "
                f"{s['p50_latency_s']:.1f}s / {s['p95_latency_s']:.1f}s |"
            )
        lines += ["", "### Per task", "", "| Task | " + " | ".join(summ) + " |", "|---|" + "---|" * len(summ)]
        task_ids = list(dict.fromkeys(t["task"] for t in a["trials"]))
        for tid in task_ids:
            cells = []
            for cond in summ:
                pt = summ[cond]["per_task"].get(tid)
                cells.append(f"{pt['passes']}/{pt['trials']} ({pt['mean_tool_calls']:.1f} calls)" if pt else "-")
            lines.append(f"| {tid} | " + " | ".join(cells) + " |")
        fails = [t for t in a["trials"] if not t["pass"]]
        if fails:
            lines += ["", "### Failures", ""]
            for t in fails[:40]:
                why = "; ".join(f"{k}: {v['detail']}" for k, v in t["grade"]["fields"].items() if not v["pass"])
                if t["grade"]["missing_tools"]:
                    why += f"; missing tools {t['grade']['missing_tools']}"
                if t["grade"]["over_budget"]:
                    why += "; over tool-call budget"
                if t["error"]:
                    why += f"; error {t['error']}"
                lines.append(f"- `{t['condition']}/{t['task']}#{t['trial']}`: {why.strip('; ')[:300]}")
        lines.append("")
    text = "\n".join(lines)
    path.write_text(text)
    return text
