"""MCP server exposing rolling-window analytics over Wikipedia's live edit stream."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from pydantic import Field

from .events import parse
from .sources import live_events, replay_events
from .store import WindowStore

log = logging.getLogger(__name__)

INSTRUCTIONS = """\
WikiPulse watches the Wikimedia recent-changes stream (every edit on every Wikimedia wiki,
~30-50 events/second) and keeps a rolling in-memory window. Use it to answer questions about
what is being edited *right now*: trending or spiking articles (a strong signal for breaking
news), edit wars, newly created articles and per-wiki activity. All times are UTC and relative
to `as_of`, the timestamp of the newest event the server has seen. Wiki ids look like
`enwiki`, `dewiki`, `eswiki`, `wikidatawiki`, `commonswiki`. Titles use spaces, not underscores.
Call `stream_status` first if you need to know how much history is available."""

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)

Minutes = Annotated[float, Field(gt=0, le=60, description="Look-back window in minutes (max 60).")]
Wiki = Annotated[str | None, Field(description="Restrict to one wiki id, e.g. 'enwiki'. Omit for all wikis.")]
Limit = Annotated[int, Field(ge=1, le=50, description="Maximum rows to return.")]
IncludeBots = Annotated[bool, Field(description="Include edits flagged as bot edits.")]


def build_server(store: WindowStore, events: AsyncIterator[dict[str, Any]] | None = None) -> MCPServer:
    """Create the MCP server. If `events` is given it is ingested in the background while serving."""

    @contextlib.asynccontextmanager
    async def lifespan(_: MCPServer) -> AsyncIterator[dict[str, Any]]:
        task = asyncio.create_task(_ingest(store, events)) if events is not None else None
        try:
            yield {"store": store}
        finally:
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    mcp = MCPServer("wikipulse", instructions=INSTRUCTIONS, version="0.1.0", lifespan=lifespan)

    @mcp.tool(annotations=READ_ONLY)
    def stream_status() -> dict[str, Any]:
        """Health and coverage of the stream window: source, newest event time (`as_of`), how many
        minutes of history are held, throughput and lag."""
        return store.status()

    @mcp.tool(annotations=READ_ONLY)
    def trending_pages(
        window_minutes: Minutes = 10,
        wiki: Wiki = None,
        wikipedia_only: Annotated[bool, Field(description="Only count Wikipedia language editions.")] = True,
        include_bots: IncludeBots = False,
        limit: Limit = 10,
        rank_by: Annotated[
            Literal["edits", "editors"],
            Field(description="'edits' ranks by edit count; 'editors' by distinct editors (better news signal)."),
        ] = "edits",
    ) -> dict[str, Any]:
        """Most-edited articles (main namespace) in the window, ranked by edit count (or distinct
        editors). Each row has edits, distinct_editors, reverts, bytes changed and the last comment.
        A single editor making many small edits is common, so check distinct_editors."""
        return store.trending_pages(window_minutes, wiki, wikipedia_only, include_bots, limit, rank_by)

    @mcp.tool(annotations=READ_ONLY)
    def spiking_pages(
        window_minutes: Minutes = 5,
        baseline_minutes: Annotated[float, Field(gt=0, le=55, description="Preceding baseline period.")] = 15,
        wiki: Wiki = None,
        min_edits: Annotated[int, Field(ge=1, description="Ignore pages with fewer recent edits.")] = 3,
        min_editors: Annotated[
            int, Field(ge=1, description="Ignore pages edited by fewer distinct people (filters solo bursts).")
        ] = 2,
        limit: Limit = 10,
    ) -> dict[str, Any]:
        """Articles whose edit rate in the recent window jumped versus the baseline period just
        before it (spike_score = (recent+1)/(expected+1)). Best single signal for breaking news.
        Human edits only; Wikipedia editions only unless `wiki` is set."""
        return store.spiking_pages(window_minutes, baseline_minutes, wiki, min_edits, limit, min_editors)

    @mcp.tool(annotations=READ_ONLY)
    def edit_wars(
        window_minutes: Minutes = 30,
        wiki: Wiki = None,
        min_reverts: Annotated[int, Field(ge=1, description="Minimum revert-like edits.")] = 2,
        limit: Limit = 10,
    ) -> dict[str, Any]:
        """Articles with repeated reverts (edit summary mentions revert/undo/rv/rollback) by two or
        more human editors in the window."""
        return store.edit_wars(window_minutes, wiki, min_reverts, limit)

    @mcp.tool(annotations=READ_ONLY)
    def new_pages(
        window_minutes: Minutes = 10,
        wiki: Wiki = None,
        include_bots: IncludeBots = False,
        limit: Limit = 20,
    ) -> dict[str, Any]:
        """Newly created articles in the window, newest first, with the total count."""
        return store.new_pages(window_minutes, wiki, include_bots, limit)

    @mcp.tool(annotations=READ_ONLY)
    def page_activity(
        title: Annotated[str, Field(min_length=1, description="Exact page title, e.g. 'Taylor Swift'.")],
        wiki: Annotated[str, Field(description="Wiki id, e.g. 'enwiki'.")] = "enwiki",
        window_minutes: Minutes = 60,
    ) -> dict[str, Any]:
        """Every change to one page in the window (all namespaces, bots included): summary stats
        and the 10 most recent changes."""
        return store.page_activity(title.replace("_", " "), wiki, window_minutes)

    @mcp.tool(annotations=READ_ONLY)
    def wiki_activity(window_minutes: Minutes = 5, limit: Limit = 10) -> dict[str, Any]:
        """Busiest wikis in the window: events, events/minute, bot share, distinct users and new
        articles. Counts every change type and namespace."""
        return store.wiki_activity(window_minutes, limit)

    return mcp


async def _ingest(store: WindowStore, events: AsyncIterator[dict[str, Any]]) -> None:
    store.connected = True
    try:
        async for raw in events:
            change = parse(raw)
            if change:
                store.add(change)
    except Exception:
        log.exception("ingestion stopped")
        raise
    finally:
        store.connected = False


def load_fixture(store: WindowStore, path: str) -> None:
    """Synchronously fill `store` from a fixture (used for instant replay and tests)."""
    from .sources import read_fixture

    for raw in read_fixture(path):
        change = parse(raw)
        if change:
            store.add(change)


def serve(
    transport: str = "stdio",
    host: str = "127.0.0.1",
    port: int = 8000,
    replay: str | None = None,
    speed: float = 0.0,
    retention_minutes: float = 60.0,
) -> None:
    store = WindowStore(retention_minutes, source=f"replay:{replay}" if replay else "live")
    if replay and speed == 0:
        load_fixture(store, replay)
        events = None
    else:
        events = replay_events(replay, speed) if replay else live_events()
    mcp = build_server(store, events)
    if transport == "stdio":
        mcp.run("stdio")
    else:
        security = None
        if host not in ("127.0.0.1", "localhost", "::1"):
            # Containers bind 0.0.0.0 and are reached by service name; keep DNS-rebinding protection on
            # and allow those names. Extra hosts: WIKIPULSE_ALLOWED_HOSTS="myhost:*,other:8000".
            extra = [h.strip() for h in os.environ.get("WIKIPULSE_ALLOWED_HOSTS", "").split(",") if h.strip()]
            local = ["localhost", "127.0.0.1", "[::1]"]
            security = TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=[f"{h}{p}" for h in [*local, "wikipulse", "replay"] for p in ("", ":*")] + extra,
                allowed_origins=[f"http://{h}{p}" for h in local for p in ("", ":*")],
            )
        mcp.run("streamable-http", host=host, port=port, transport_security=security)
