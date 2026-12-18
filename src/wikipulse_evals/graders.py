"""Deterministic graders: no LLM-as-judge, every expected value comes from the oracle."""

from __future__ import annotations

import json
from typing import Any

from .suite import AgentTask, Expect, ToolTask, extract


def _norm(v: Any) -> Any:
    if isinstance(v, bool):  # keep False/True distinct from 0/1
        return ("bool", v)
    if isinstance(v, str):
        return v.strip().casefold().replace("_", " ")
    if isinstance(v, (dict, list)):
        return ("json", json.dumps(v, sort_keys=True))
    return v


def _project(rows: list[dict[str, Any]] | None, keys: list[str]) -> list[dict[str, Any]]:
    return [{k: r.get(k) for k in keys} for r in rows or []]


def grade_tool(task: ToolTask, actual: dict[str, Any], expected: dict[str, Any]) -> tuple[bool, list[str]]:
    problems = []
    for f in task.fields:
        if actual.get(f) != expected.get(f):
            problems.append(f"{f}: got {actual.get(f)!r}, expected {expected.get(f)!r}")
    if task.rows:
        got = _project(extract(actual, task.rows), task.row_keys)
        want = _project(extract(expected, task.rows), task.row_keys)
        if got != want:
            for i, (g, w) in enumerate(zip(got, want, strict=False)):
                if g != w:
                    problems.append(f"{task.rows}[{i}]: got {g}, expected {w}")
                    break
            if len(got) != len(want):
                problems.append(f"{task.rows}: got {len(got)} rows, expected {len(want)}")
    return not problems, problems


def expected_values(exp: Expect, ref_result: dict[str, Any]) -> tuple[Any, list[Any]]:
    """Return (canonical expected value, all acceptable values for tie-aware exact grading)."""
    value = extract(ref_result, exp.path)
    accepted = [value]
    if exp.ties_on and exp.grade == "exact":
        lst_path, _, leaf = exp.path.partition("[0].")
        top = extract(ref_result, f"{lst_path}[0]")
        if top is not None:
            pool = ref_result.get("_all", extract(ref_result, lst_path)) or []
            accepted = [r.get(leaf) for r in pool if r.get(exp.ties_on) == top.get(exp.ties_on)]
    return value, accepted


def grade_field(exp: Expect, got: Any, value: Any, accepted: list[Any]) -> tuple[bool, str]:
    if exp.grade == "numeric":
        if value is None or got is None:
            return got == value, f"got {got!r}, expected {value!r}"
        try:
            ok = abs(float(got) - float(value)) <= exp.tol
        except (TypeError, ValueError):
            ok = False
        return ok, f"got {got!r}, expected {value!r} ±{exp.tol}"
    if exp.grade == "set":
        want = {_norm(v) for v in value or []}
        have = {_norm(v) for v in got or []} if isinstance(got, list) else set()
        overlap = len(want & have) / len(want) if want else float(not have)
        return (
            overlap >= exp.min_overlap,
            f"overlap {overlap:.2f} (need {exp.min_overlap}); got {got!r}, expected {value!r}",
        )
    ok = _norm(got) in {_norm(a) for a in accepted}
    shown = accepted if len(accepted) > 1 else value
    return ok, f"got {got!r}, expected {shown!r}"


def grade_agent(
    task: AgentTask,
    answer: dict[str, Any] | None,
    refs: dict[str, dict[str, Any]],
    tools_called: list[str],
    check_trajectory: bool = True,
) -> dict[str, Any]:
    fields = {}
    for name, exp in task.expect.items():
        value, accepted = expected_values(exp, refs[exp.ref])
        got = answer.get(name) if isinstance(answer, dict) else None
        ok, detail = grade_field(exp, got, value, accepted)
        fields[name] = {"pass": ok, "detail": detail}
    answer_ok = answer is not None and all(f["pass"] for f in fields.values())
    missing = [t for t in task.required_tools if t not in tools_called] if check_trajectory else []
    over_budget = check_trajectory and len(tools_called) > task.max_tool_calls
    trajectory_ok = not missing and not over_budget
    return {
        "pass": answer_ok and trajectory_ok,
        "answer_ok": answer_ok,
        "trajectory_ok": trajectory_ok,
        "fields": fields,
        "missing_tools": missing,
        "over_budget": over_budget,
    }
