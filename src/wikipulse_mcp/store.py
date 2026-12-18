"""Rolling in-memory window over recent changes, plus the analytics the tools expose.

The clock is the stream itself: "now" is the timestamp of the newest event seen. That makes
live and replayed runs behave identically and keeps eval results deterministic.
"""

from __future__ import annotations

import time
from collections import Counter, defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from .events import Change, iso

ARTICLE_TYPES = ("edit", "new")


@dataclass
class _PageStats:
    wiki: str
    title: str
    edits: int = 0
    editors: set[str] = field(default_factory=set)
    bytes_changed: int = 0
    net_bytes: int = 0
    reverts: int = 0
    reverters: set[str] = field(default_factory=set)
    first_ts: float = 0.0
    last_ts: float = 0.0
    last_comment: str = ""

    def add(self, c: Change) -> None:
        if self.edits == 0:
            self.first_ts = c.ts
        self.edits += 1
        self.editors.add(c.user)
        self.bytes_changed += abs(c.byte_delta)
        self.net_bytes += c.byte_delta
        self.reverts += c.is_revert
        if c.is_revert:
            self.reverters.add(c.user)
        if c.ts >= self.last_ts:
            self.last_ts = c.ts
            self.last_comment = c.comment[:200]

    def as_dict(self) -> dict[str, Any]:
        return {
            "wiki": self.wiki,
            "title": self.title,
            "edits": self.edits,
            "distinct_editors": len(self.editors),
            "reverts": self.reverts,
            "reverters": len(self.reverters),
            "bytes_changed": self.bytes_changed,
            "net_bytes": self.net_bytes,
            "first_edit": iso(self.first_ts),
            "last_edit": iso(self.last_ts),
            "last_comment": self.last_comment,
        }


def _rank_key(p: _PageStats) -> tuple:
    return (-p.edits, -len(p.editors), p.wiki, p.title)


def _editor_rank_key(p: _PageStats) -> tuple:
    return (-len(p.editors), -p.edits, p.wiki, p.title)


class WindowStore:
    def __init__(self, retention_minutes: float = 60.0, source: str = "live") -> None:
        self.retention_s = retention_minutes * 60
        self.source = source
        self.events: deque[Change] = deque()
        self.ingested = 0
        self.connected = False
        self.started_wall = time.time()
        self.now = 0.0

    # ingestion -----------------------------------------------------------------------------
    def add(self, c: Change) -> None:
        self.ingested += 1
        if c.ts > self.now:
            self.now = c.ts
        self.events.append(c)
        cutoff = self.now - self.retention_s
        while self.events and self.events[0].ts < cutoff:
            self.events.popleft()

    def extend(self, changes: Iterable[Change]) -> None:
        for c in changes:
            self.add(c)

    # selection -----------------------------------------------------------------------------
    def select(
        self,
        minutes: float,
        *,
        wiki: str | None = None,
        wikipedia_only: bool = False,
        include_bots: bool = False,
        articles_only: bool = True,
        end_offset_minutes: float = 0.0,
    ) -> list[Change]:
        end = self.now - end_offset_minutes * 60
        start = end - minutes * 60
        out = []
        for c in self.events:
            if not (start < c.ts <= end):
                continue
            if wiki and c.wiki != wiki:
                continue
            if wikipedia_only and not c.is_wikipedia:
                continue
            if not include_bots and c.bot:
                continue
            if articles_only and (c.namespace != 0 or c.type not in ARTICLE_TYPES):
                continue
            out.append(c)
        return out

    @staticmethod
    def _pages(changes: Iterable[Change]) -> dict[tuple[str, str], _PageStats]:
        pages: dict[tuple[str, str], _PageStats] = {}
        for c in changes:
            key = (c.wiki, c.title)
            if key not in pages:
                pages[key] = _PageStats(c.wiki, c.title)
            pages[key].add(c)
        return pages

    def _envelope(self, minutes: float, needs_minutes: float | None = None, **extra: Any) -> dict[str, Any]:
        env: dict[str, Any] = {"as_of": iso(self.now) if self.now else None, "window_minutes": minutes}
        coverage = (self.now - self.events[0].ts) / 60 if self.events else 0.0
        if coverage + 0.5 < (needs_minutes or minutes):
            env["warning"] = f"only {coverage:.1f} minutes of history available; results cover less than the window"
        return {**env, **extra}

    # analytics -----------------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        oldest = self.events[0].ts if self.events else None
        last_minute = sum(1 for c in self.events if c.ts > self.now - 60)
        return {
            "source": self.source,
            "connected": self.connected,
            "as_of": iso(self.now) if self.now else None,
            "events_ingested": self.ingested,
            "events_in_window": len(self.events),
            "oldest_event": iso(oldest) if oldest else None,
            "coverage_minutes": round((self.now - oldest) / 60, 1) if oldest else 0.0,
            "retention_minutes": self.retention_s / 60,
            "events_per_second_last_minute": round(last_minute / 60, 2),
            "lag_seconds": round(time.time() - self.now, 1) if self.source == "live" and self.now else None,
        }

    def trending_pages(
        self,
        minutes: float,
        wiki: str | None,
        wikipedia_only: bool,
        include_bots: bool,
        limit: int,
        rank_by: str = "edits",
    ) -> dict[str, Any]:
        changes = self.select(minutes, wiki=wiki, wikipedia_only=wikipedia_only, include_bots=include_bots)
        key = _editor_rank_key if rank_by == "editors" else _rank_key
        pages = sorted(self._pages(changes).values(), key=key)
        return self._envelope(minutes, total_edits=len(changes), pages=[p.as_dict() for p in pages[:limit]])

    def page_activity(self, title: str, wiki: str, minutes: float) -> dict[str, Any]:
        changes = [
            c for c in self.select(minutes, wiki=wiki, include_bots=True, articles_only=False) if c.title == title
        ]
        stats = self._pages([c for c in changes if c.type in ARTICLE_TYPES]).get((wiki, title))
        recent = [
            {
                "time": iso(c.ts),
                "type": c.type,
                "user": c.user,
                "bot": c.bot,
                "byte_delta": c.byte_delta,
                "revert": c.is_revert,
                "comment": c.comment[:200],
            }
            for c in sorted(changes, key=lambda c: c.ts, reverse=True)[:10]
        ]
        return self._envelope(
            minutes,
            wiki=wiki,
            title=title,
            found=stats is not None,
            summary=stats.as_dict() if stats else None,
            recent_changes=recent,
        )

    def edit_wars(self, minutes: float, wiki: str | None, min_reverts: int, limit: int) -> dict[str, Any]:
        pages = self._pages(self.select(minutes, wiki=wiki, include_bots=False))
        wars = [p for p in pages.values() if p.reverts >= min_reverts and len(p.reverters) >= 2]
        wars.sort(key=lambda p: (-p.reverts, *_rank_key(p)))
        return self._envelope(minutes, min_reverts=min_reverts, pages=[p.as_dict() for p in wars[:limit]])

    def spiking_pages(
        self,
        minutes: float,
        baseline_minutes: float,
        wiki: str | None,
        min_edits: int,
        limit: int,
        min_editors: int = 1,
    ) -> dict[str, Any]:
        recent = self._pages(self.select(minutes, wiki=wiki, wikipedia_only=wiki is None))
        base = self._pages(
            self.select(baseline_minutes, wiki=wiki, wikipedia_only=wiki is None, end_offset_minutes=minutes)
        )
        rows = []
        for key, p in recent.items():
            if p.edits < min_edits or len(p.editors) < min_editors:
                continue
            baseline_edits = base[key].edits if key in base else 0
            expected = baseline_edits * minutes / baseline_minutes
            score = (p.edits + 1) / (expected + 1)
            if score <= 1:
                continue
            rows.append((score, p, baseline_edits))
        rows.sort(key=lambda r: (-r[0], *_rank_key(r[1])))
        return self._envelope(
            minutes,
            needs_minutes=minutes + baseline_minutes,
            baseline_minutes=baseline_minutes,
            pages=[{**p.as_dict(), "baseline_edits": b, "spike_score": round(s, 2)} for s, p, b in rows[:limit]],
        )

    def new_pages(self, minutes: float, wiki: str | None, include_bots: bool, limit: int) -> dict[str, Any]:
        created = [
            c
            for c in self.select(minutes, wiki=wiki, wikipedia_only=wiki is None, include_bots=include_bots)
            if c.type == "new"
        ]
        created.sort(key=lambda c: (-c.ts, c.wiki, c.title))
        return self._envelope(
            minutes,
            total=len(created),
            pages=[
                {
                    "wiki": c.wiki,
                    "title": c.title,
                    "created": iso(c.ts),
                    "user": c.user,
                    "bytes": c.byte_delta,
                    "comment": c.comment[:200],
                }
                for c in created[:limit]
            ],
        )

    def wiki_activity(self, minutes: float, limit: int) -> dict[str, Any]:
        changes = self.select(minutes, include_bots=True, articles_only=False)
        per: dict[str, Counter] = defaultdict(Counter)
        editors: dict[str, set[str]] = defaultdict(set)
        for c in changes:
            per[c.wiki]["events"] += 1
            per[c.wiki]["bot_events"] += c.bot
            per[c.wiki]["new_pages"] += c.type == "new" and c.namespace == 0
            editors[c.wiki].add(c.user)
        ranked = sorted(per.items(), key=lambda kv: (-kv[1]["events"], kv[0]))
        covered = min(minutes, (self.now - self.events[0].ts) / 60) if self.events else minutes
        covered = max(covered, 1 / 60)
        return self._envelope(
            minutes,
            total_events=len(changes),
            wikis=[
                {
                    "wiki": w,
                    "events": n["events"],
                    "events_per_minute": round(n["events"] / covered, 2),
                    "bot_share": round(n["bot_events"] / n["events"], 3),
                    "distinct_users": len(editors[w]),
                    "new_articles": n["new_pages"],
                }
                for w, n in ranked[:limit]
            ],
        )
