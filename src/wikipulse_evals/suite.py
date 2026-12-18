"""Eval-suite definitions (loaded from YAML) and path extraction helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_SEG = re.compile(r"([A-Za-z_][\w]*)|\[(\d+)\]|\[:(\d+)\]")


def extract(obj: Any, path: str) -> Any:
    """Tiny path language: `pages[0].title`, `pages[:3].title`, `total_edits`. Missing -> None."""
    cur: Any = obj
    fan_out = False
    for part in path.split("."):
        for name, idx, head in _SEG.findall(part):
            if cur is None:
                return None
            if name:
                cur = [c.get(name) for c in cur] if fan_out else cur.get(name)
            elif idx:
                i = int(idx)
                cur = cur[i] if isinstance(cur, list) and i < len(cur) else None
            else:
                cur, fan_out = cur[: int(head)], True
    return cur


@dataclass
class Ref:
    tool: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolTask:
    id: str
    tool: str
    args: dict[str, Any]
    fields: list[str] = field(default_factory=list)
    rows: str | None = None
    row_keys: list[str] = field(default_factory=list)


@dataclass
class Expect:
    ref: str
    path: str
    grade: str = "exact"  # exact | numeric | set
    tol: float = 0.0
    min_overlap: float = 1.0
    ties_on: str | None = None


@dataclass
class AgentTask:
    id: str
    prompt: str
    answer: dict[str, str]
    refs: dict[str, Ref]
    expect: dict[str, Expect]
    required_tools: list[str] = field(default_factory=list)
    max_tool_calls: int = 8
    tags: list[str] = field(default_factory=list)


@dataclass
class Suite:
    name: str
    tool_tasks: list[ToolTask]
    agent_tasks: list[AgentTask]


def load_suite(path: str | Path) -> Suite:
    data = yaml.safe_load(Path(path).read_text())
    tool_tasks = []
    for t in data.get("tool_tasks", []):
        rows = t.get("rows") or {}
        tool_tasks.append(
            ToolTask(
                id=t["id"],
                tool=t["tool"],
                args=t.get("args", {}),
                fields=t.get("fields", []),
                rows=rows.get("path"),
                row_keys=rows.get("keys", []),
            )
        )
    agent_tasks = []
    for t in data.get("agent_tasks", []):
        agent_tasks.append(
            AgentTask(
                id=t["id"],
                prompt=t["prompt"].strip(),
                answer=t["answer"],
                refs={k: Ref(**v) for k, v in t["refs"].items()},
                expect={k: Expect(**v) for k, v in t["expect"].items()},
                required_tools=t.get("required_tools", []),
                max_tool_calls=t.get("max_tool_calls", 8),
                tags=t.get("tags", []),
            )
        )
    return Suite(data.get("name", Path(path).stem), tool_tasks, agent_tasks)
