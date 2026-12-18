"""Reference answers computed straight from a fixture file.

Deliberately independent of `wikipulse_mcp.store`: it re-implements the documented semantics
(window = (as_of - N min, as_of], article = namespace 0 and type edit/new, ranking = edits desc,
distinct editors desc, wiki, title) on raw JSON so a bug in the server cannot hide itself.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from wikipulse_mcp.sources import read_fixture

_REVERT = re.compile(r"\b(revert(ed|ing)?|undid|undo|rvv?|rollback)\b|reverted edits", re.I)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class Oracle:
    def __init__(self, fixture: str | Path, retention_minutes: float = 60.0) -> None:
        rows = []
        for e in read_fixture(fixture):
            if "wiki" not in e or "title" not in e:
                continue
            ts = datetime.fromisoformat(e["dt"].replace("Z", "+00:00")).timestamp() if e.get("dt") else e["timestamp"]
            length = e.get("length") or {}
            rows.append(
                {
                    "ts": ts,
                    "wiki": e["wiki"],
                    "wikipedia": e.get("server_name", "").endswith(".wikipedia.org"),
                    "title": e["title"],
                    "type": e.get("type", "edit"),
                    "bot": bool(e.get("bot")),
                    "user": e.get("user", ""),
                    "ns": int(e.get("namespace", 0)),
                    "delta": (length.get("new") or 0) - (length.get("old") or 0),
                    "revert": bool(_REVERT.search(e.get("comment") or "")),
                }
            )
        self.as_of = max(r["ts"] for r in rows)
        self.rows = [r for r in rows if r["ts"] >= self.as_of - retention_minutes * 60]

    # helpers --------------------------------------------------------------------------------
    def _window(self, minutes, offset=0.0, *, wiki=None, wikipedia_only=False, bots=False, articles=True):
        hi = self.as_of - offset * 60
        lo = hi - minutes * 60
        return [
            r
            for r in self.rows
            if lo < r["ts"] <= hi
            and (wiki is None or r["wiki"] == wiki)
            and (not wikipedia_only or r["wikipedia"])
            and (bots or not r["bot"])
            and (not articles or (r["ns"] == 0 and r["type"] in ("edit", "new")))
        ]

    @staticmethod
    def _group(rows):
        g: dict[tuple, dict[str, Any]] = {}
        for r in rows:
            p = g.setdefault(
                (r["wiki"], r["title"]),
                {
                    "wiki": r["wiki"],
                    "title": r["title"],
                    "edits": 0,
                    "_users": set(),
                    "_reverters": set(),
                    "reverts": 0,
                    "bytes_changed": 0,
                    "net_bytes": 0,
                },
            )
            p["edits"] += 1
            p["_users"].add(r["user"])
            p["reverts"] += r["revert"]
            if r["revert"]:
                p["_reverters"].add(r["user"])
            p["bytes_changed"] += abs(r["delta"])
            p["net_bytes"] += r["delta"]
        for p in g.values():
            p["distinct_editors"] = len(p.pop("_users"))
            p["reverters"] = len(p.pop("_reverters"))
        return g

    @staticmethod
    def _rank(p):
        return (-p["edits"], -p["distinct_editors"], p["wiki"], p["title"])

    # reference answers (same names/args as the MCP tools) -----------------------------------
    def stream_status(self) -> dict[str, Any]:
        return {
            "as_of": _iso(self.as_of),
            "events_in_window": len(self.rows),
            "coverage_minutes": round((self.as_of - min(r["ts"] for r in self.rows)) / 60, 1),
        }

    def trending_pages(
        self, window_minutes=10, wiki=None, wikipedia_only=True, include_bots=False, limit=10, rank_by="edits"
    ):
        rows = self._window(window_minutes, wiki=wiki, wikipedia_only=wikipedia_only, bots=include_bots)
        pages = list(self._group(rows).values())
        if rank_by == "editors":
            pages.sort(key=lambda p: (-p["distinct_editors"], -p["edits"], p["wiki"], p["title"]))
        else:
            pages.sort(key=self._rank)
        return {"total_edits": len(rows), "pages": pages[:limit], "_all": pages}

    def spiking_pages(self, window_minutes=5, baseline_minutes=15, wiki=None, min_edits=3, min_editors=2, limit=10):
        wp = wiki is None
        recent = self._group(self._window(window_minutes, wiki=wiki, wikipedia_only=wp))
        base = self._group(self._window(baseline_minutes, window_minutes, wiki=wiki, wikipedia_only=wp))
        out = []
        for k, p in recent.items():
            if p["edits"] < min_edits or p["distinct_editors"] < min_editors:
                continue
            b = base.get(k, {}).get("edits", 0)
            score = (p["edits"] + 1) / (b * window_minutes / baseline_minutes + 1)
            if score <= 1:
                continue
            out.append({**p, "baseline_edits": b, "spike_score": round(score, 2), "_score": score})
        out.sort(key=lambda p: (-p["_score"], *self._rank(p)))
        return {"pages": out[:limit], "_all": out}

    def edit_wars(self, window_minutes=30, wiki=None, min_reverts=2, limit=10):
        pages = [
            p
            for p in self._group(self._window(window_minutes, wiki=wiki)).values()
            if p["reverts"] >= min_reverts and p["reverters"] >= 2
        ]
        pages.sort(key=lambda p: (-p["reverts"], *self._rank(p)))
        return {"pages": pages[:limit], "_all": pages}

    def new_pages(self, window_minutes=10, wiki=None, include_bots=False, limit=20):
        rows = [
            r
            for r in self._window(window_minutes, wiki=wiki, wikipedia_only=wiki is None, bots=include_bots)
            if r["type"] == "new"
        ]
        rows.sort(key=lambda r: (-r["ts"], r["wiki"], r["title"]))
        return {"total": len(rows), "pages": [{"wiki": r["wiki"], "title": r["title"]} for r in rows[:limit]]}

    def page_activity(self, title, wiki="enwiki", window_minutes=60):
        rows = [r for r in self._window(window_minutes, wiki=wiki, bots=True, articles=False) if r["title"] == title]
        g = self._group([r for r in rows if r["type"] in ("edit", "new")]).get((wiki, title))
        return {"found": g is not None, "summary": g}

    def wiki_activity(self, window_minutes=5, limit=10):
        rows = self._window(window_minutes, bots=True, articles=False)
        per: dict[str, dict[str, Any]] = defaultdict(lambda: {"events": 0, "bots": 0, "users": set()})
        for r in rows:
            w = per[r["wiki"]]
            w["events"] += 1
            w["bots"] += r["bot"]
            w["users"].add(r["user"])
        ranked = sorted(per.items(), key=lambda kv: (-kv[1]["events"], kv[0]))
        wikis = [
            {
                "wiki": k,
                "events": v["events"],
                "bot_share": round(v["bots"] / v["events"], 3),
                "distinct_users": len(v["users"]),
            }
            for k, v in ranked
        ]
        return {"total_events": len(rows), "wikis": wikis[:limit], "_all": wikis}

    def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return getattr(self, name)(**args)
