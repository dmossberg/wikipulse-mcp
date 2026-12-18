"""Ways to reach the server under test: in-process, stdio subprocess, or Streamable HTTP URL."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from mcp import Client
from mcp.client.stdio import StdioServerParameters


@asynccontextmanager
async def connect(target: str, fixture: str | None) -> AsyncIterator[Client]:
    if target == "inproc":
        from wikipulse_mcp.server import build_server, load_fixture
        from wikipulse_mcp.store import WindowStore

        store = WindowStore(source=f"replay:{fixture}")
        load_fixture(store, fixture)
        server = build_server(store)
    elif target == "stdio":
        if not fixture:
            raise ValueError("stdio target needs a fixture to replay")
        server = StdioServerParameters(
            command=sys.executable, args=["-m", "wikipulse_mcp", "serve", "--replay", fixture]
        )
    else:
        server = target
    async with Client(server, read_timeout_seconds=60) as client:
        yield client
