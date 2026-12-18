"""Record the live stream into a gzipped JSONL fixture for deterministic replay."""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import time
from pathlib import Path

from .sources import live_events

log = logging.getLogger(__name__)


async def record(out: str | Path, seconds: float) -> int:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".partial")
    deadline = time.monotonic() + seconds
    count = 0
    with gzip.open(tmp, "wt", encoding="utf-8") as fh:
        stream = live_events()
        try:
            while (remaining := deadline - time.monotonic()) > 0:
                try:
                    event = await asyncio.wait_for(anext(stream), timeout=remaining)
                except TimeoutError:
                    break
                fh.write(json.dumps(event, separators=(",", ":"), ensure_ascii=False) + "\n")
                count += 1
                if count % 5000 == 0:
                    log.info("recorded %d events", count)
        finally:
            await stream.aclose()
    tmp.replace(out)
    return count
