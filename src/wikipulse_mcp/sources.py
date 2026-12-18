"""Event sources: the live Wikimedia SSE stream, or a recorded JSONL fixture."""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
from httpx_sse import aconnect_sse

from .events import STREAM_URL, USER_AGENT, event_ts, slim

log = logging.getLogger(__name__)


async def live_events(url: str = STREAM_URL) -> AsyncIterator[dict[str, Any]]:
    """Yield slimmed events from the live stream forever, resuming with Last-Event-ID."""
    last_id: str | None = None
    backoff = 1.0
    timeout = httpx.Timeout(10.0, read=60.0)
    while True:
        headers = {"User-Agent": USER_AGENT, "Accept": "text/event-stream"}
        if last_id:
            headers["Last-Event-ID"] = last_id
        try:
            async with (
                httpx.AsyncClient(timeout=timeout) as client,
                aconnect_sse(client, "GET", url, headers=headers) as source,
            ):
                source.response.raise_for_status()
                backoff = 1.0
                async for sse in source.aiter_sse():
                    if sse.event != "message" or not sse.data:
                        continue
                    last_id = sse.id or last_id
                    event = slim(json.loads(sse.data))
                    if event:
                        yield event
        except (httpx.HTTPError, json.JSONDecodeError) as exc:
            log.warning("stream error (%s); reconnecting in %.0fs", exc, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60.0)


def _open(path: Path):
    return gzip.open(path, "rt", encoding="utf-8") if path.suffix == ".gz" else path.open(encoding="utf-8")


def read_fixture(path: str | Path) -> Iterator[dict[str, Any]]:
    with _open(Path(path)) as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


async def replay_events(path: str | Path, speed: float = 0.0) -> AsyncIterator[dict[str, Any]]:
    """Yield fixture events. speed=0 loads instantly; speed=N replays at N x real time."""
    loop = asyncio.get_running_loop()
    start: tuple[float, float] | None = None  # (first stream ts, wall clock at start)
    for i, event in enumerate(read_fixture(path)):
        ts = event_ts(event) if speed > 0 else None
        if ts is not None:
            if start is None:
                start = (ts, loop.time())
            delay = start[1] + (ts - start[0]) / speed - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
        elif i % 2000 == 0:
            await asyncio.sleep(0)
        yield event
