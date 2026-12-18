"""Normalisation of Wikimedia `mediawiki.recentchange` events."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

STREAM_URL = "https://stream.wikimedia.org/v2/stream/recentchange"
USER_AGENT = "wikipulse-mcp/0.1 (https://github.com/dmossberg/wikipulse-mcp)"

# Only the fields the server uses are kept when recording fixtures.
RECORDED_KEYS = (
    "wiki",
    "server_name",
    "title",
    "type",
    "bot",
    "user",
    "namespace",
    "length",
    "revision",
    "comment",
    "timestamp",
)

REVERT_RE = re.compile(
    r"\b(revert(ed|ing)?|undid|undo|rvv?|rollback)\b|reverted edits",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Change:
    ts: float
    wiki: str
    server_name: str
    title: str
    type: str
    bot: bool
    user: str
    namespace: int
    byte_delta: int
    comment: str

    @property
    def is_wikipedia(self) -> bool:
        return self.server_name.endswith(".wikipedia.org")

    @property
    def is_revert(self) -> bool:
        return bool(REVERT_RE.search(self.comment))


def slim(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Reduce a raw stream event to the recorded subset; drop canary/heartbeat events."""
    if raw.get("meta", {}).get("domain") == "canary" or "wiki" not in raw:
        return None
    out = {k: raw[k] for k in RECORDED_KEYS if k in raw}
    out["dt"] = raw.get("meta", {}).get("dt")
    return out


def event_ts(event: dict[str, Any]) -> float | None:
    """Stream time of an event: meta.dt (when it entered the stream), not the edit's own timestamp,
    which can be far in the past for log events."""
    dt = event.get("dt") or event.get("meta", {}).get("dt")
    if dt:
        return datetime.fromisoformat(dt.replace("Z", "+00:00")).timestamp()
    return float(event["timestamp"]) if event.get("timestamp") is not None else None


def parse(event: dict[str, Any]) -> Change | None:
    if "wiki" not in event or "title" not in event:
        return None
    ts = event_ts(event)
    if ts is None:
        return None
    length = event.get("length") or {}
    delta = (length.get("new") or 0) - (length.get("old") or 0)
    return Change(
        ts=ts,
        wiki=event["wiki"],
        server_name=event.get("server_name", ""),
        title=event["title"],
        type=event.get("type", "edit"),
        bot=bool(event.get("bot", False)),
        user=event.get("user", ""),
        namespace=int(event.get("namespace", 0)),
        byte_delta=int(delta),
        comment=event.get("comment") or "",
    )


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
