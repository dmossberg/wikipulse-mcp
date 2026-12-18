# WikiPulse MCP: high-level design

## 1. Problem and goals

Agents can browse the web, but they can't *watch* it. Wikimedia publishes every edit on every wiki
(~900 wikis, ~30-50 events/s) as an unbounded Server-Sent Events stream. Questions like "what's
spiking right now?" need minutes of retained, aggregated history that no URL returns.

| Goal | How |
|---|---|
| Give an agent rolling, cross-wiki edit analytics in one tool call | Long-running ingest into an in-memory window, read-only MCP tools on top |
| Make answers verifiable | Stream time as the clock, record/replay fixtures, independent oracle |
| Measure the agent, not just the server | Three eval layers, deterministic graders, MCP-vs-web baseline |
| Run anywhere | Same image for stdio, Streamable HTTP, Compose and CI |

Non-goals: persistence across restarts, history longer than 60 minutes, cross-language entity linking,
write operations.

## 2. System context

```mermaid
flowchart LR
  subgraph Wikimedia
    ES["EventStreams<br/>/v2/stream/recentchange<br/>(SSE, public, no auth)"]
  end
  subgraph Clients["MCP clients"]
    CC[Claude Code / Desktop<br/>stdio]
    CA[Claude.ai connector<br/>Streamable HTTP]
    EV[Eval harness]
  end
  WP[["WikiPulse MCP server"]]
  ES -- "SSE, Last-Event-ID resume" --> WP
  CC <-- "MCP tools" --> WP
  CA <-- "MCP tools" --> WP
  EV <-- "MCP tools" --> WP
```

## 3. Server architecture

```mermaid
flowchart TB
  subgraph Sources["sources.py"]
    LIVE["live_events()<br/>httpx-sse, reconnect + backoff,<br/>Last-Event-ID"]
    REPLAY["replay_events(path, speed)<br/>jsonl / jsonl.gz, paced on stream time"]
  end
  REC["recorder.py<br/>live -> fixture.jsonl.gz<br/>(.partial, atomic rename)"]
  LIVE --> REC
  LIVE -->|raw dict| ING
  REPLAY -->|raw dict| ING
  ING["_ingest task<br/>(started in MCP lifespan)"] -->|"events.parse() -> Change"| STORE
  subgraph STORE["WindowStore (store.py)"]
    DQ["deque[Change]<br/>ordered by stream time"]
    CLK["now = newest event ts"]
    EVICT["evict ts < now - retention (60 min)"]
    AGG["aggregations:<br/>select() filter -> _PageStats -> rank"]
  end
  MCP["MCPServer (server.py)<br/>7 read-only tools:<br/>stream_status, trending_pages,<br/>spiking_pages, edit_wars, new_pages,<br/>page_activity, wiki_activity"]
  AGG --> MCP
  MCP --> TR{"transport"}
  TR -->|stdio| C1[local client]
  TR -->|"Streamable HTTP :8000/mcp<br/>DNS-rebinding allowlist"| C2[remote client]
```

### Components

| Module | Responsibility |
|---|---|
| `events.py` | `slim()` keeps only the fields the store needs; `parse()` turns a raw event into a `Change` (stream time from `meta.dt`, byte delta, bot flag, revert detection via `REVERT_RE` on the edit summary) |
| `sources.py` | Async iterators of raw events: the live SSE stream, or a recorded fixture (instant or N x real time) |
| `recorder.py` | Captures the live stream to a gzip JSONL fixture for deterministic evals |
| `store.py` | `WindowStore`: the rolling window and every aggregation. Pure Python, no I/O, unit-testable |
| `server.py` | Builds the `MCPServer`, starts ingest in the lifespan, declares typed, bounded tool parameters, picks the transport |

### Key design decisions

1. **Stream time is the clock.** `now` is the newest `meta.dt` seen, never wall-clock time. Windows
   are `(now - N min, now]`, so a fixture replayed a month later gives byte-identical answers. Every
   response carries `as_of` so the agent can say *when* its answer applies.
2. **Pre-filtered window, on-demand aggregation.** The store keeps raw `Change`s (roughly 100-200k at 60
   minutes) and aggregates per call. Calls take milliseconds at this size, and new tools need no new
   indexes.
3. **Small, honest outputs.** Results are capped (`limit` ≤ 50), budgeted at 16 KB, and say what they
   don't know: a `warning` when history is shorter than the requested window (including a spike's
   baseline period).
4. **Agent-oriented semantics.** Bots and non-article namespaces are excluded by default. Spikes need 2+
   distinct editors and a rising rate. Edit wars need reverts by 2+ distinct people. Ties are broken
   deterministically.
5. **Read-only and closed-world.** Every tool sets `readOnlyHint=true` and `openWorldHint=false`. The
   only outbound connection is the server's own subscription to Wikimedia.

### Tool call sequence

```mermaid
sequenceDiagram
  autonumber
  participant W as Wikimedia SSE
  participant I as _ingest task
  participant S as WindowStore
  participant M as MCPServer
  participant A as Agent (Claude)
  loop continuously
    W-->>I: event (≈ every 25 ms)
    I->>S: add(parse(event))
    S->>S: now = max(now, ts), evict old
  end
  A->>M: tools/call spiking_pages {window_minutes: 5}
  M->>M: validate args (pydantic bounds)
  M->>S: spiking_pages(5, 15, ...)
  S->>S: select recent + baseline, group, score, rank
  S-->>M: {as_of, window_minutes, pages[...], warning?}
  M-->>A: structuredContent + text JSON
```

## 4. Evaluation harness architecture

```mermaid
flowchart TB
  FX[("fixture.jsonl.gz<br/>recorded live stream")]
  SUITE["evals/suite.yaml<br/>tool tasks + agent tasks"]
  subgraph SUT["Server under test"]
    direction LR
    INP[inproc] ~~~ STD[stdio subprocess] ~~~ HTTP[Streamable HTTP URL]
  end
  FX -->|"--replay"| SUT
  FX --> ORA["Oracle (oracle.py)<br/>independent re-implementation<br/>reads raw JSON, never imports WindowStore"]
  RUN["runner.py"] -->|"stream_status.as_of == oracle.as_of?<br/>(else abort)"| SUT
  SUITE --> RUN
  RUN --> L1["Layer 1: contract.py<br/>schema, docs, annotations,<br/>size, latency, bad input, determinism"]
  RUN --> L2["Layer 2: tool tasks<br/>call tool -> project fields -> compare"]
  RUN --> L3["Layer 3: agent tasks"]
  ORA --> L2
  ORA --> GR
  subgraph L3box["Layer 3 conditions"]
    MCPC["mcp: MCPToolbox<br/>(tools from list_tools)"]
    WEBC["web: WebToolbox<br/>fetch_url only, public IPs,<br/>100 KB / 15 s"]
  end
  L3 --> L3box
  AG["Agent<br/>scripted (no key) | anthropic (Messages API)"] --> L3box
  L3box -->|"answer JSON + trajectory"| GR["graders.py<br/>exact / numeric / set, tie-aware,<br/>required tools, call budget"]
  L1 --> OUT
  L2 --> OUT
  GR --> OUT["results/run-id/<br/>report.md, summary.json,<br/>trials.jsonl, transcripts/"]
  OUT --> GATE{"CI gates:<br/>contract & tools all pass,<br/>agent pass rate ≥ --min-pass-rate"}
```

Why each piece exists:

- **Oracle independence.** If expected values came from the server's own code, a bug would be
  graded as correct. The oracle shares only the fixture and the documented semantics. The mutation
  test in `tests/test_harness.py` breaks the server's revert detector and asserts that the harness fails.
- **`as_of` handshake.** The harness refuses to grade a server that isn't replaying the same fixture.
- **Deterministic graders, no LLM judge.** Every expected value is computed, so scores are
  reproducible and cheap. Tie-awareness accepts any of the equally ranked rows.
- **Trajectory checks.** A right answer reached without the right tool, or over the call budget, fails.
- **Baseline condition.** The same tasks with only `fetch_url` show what the MCP adds. With
  `--capture-minutes` the baseline is asked about the live present, so the comparison is fair.
- **Scripted agent.** It replays each task's reference calls through the real transport, so CI tests
  the whole agent path without an API key.

## 5. Deployment

```mermaid
flowchart TB
  subgraph host["Docker host (compose.yaml)"]
    direction LR
    subgraph def["default network"]
      WPL["wikipulse<br/>live server<br/>127.0.0.1:8000 -> :8000<br/>healthcheck"]
      RECS["recorder<br/>(profile: record)"]
      EVS["evals<br/>(profile: eval)"]
    end
    subgraph evalnet["evalnet (internal, no egress)"]
      RPL["replay<br/>fixture server :8000"]
    end
  end
  subgraph inet["Internet"]
    direction LR
    WM[("stream.wikimedia.org")]
    ANT[("api.anthropic.com")]
  end
  EVS -->|"MCP over HTTP"| RPL
  WPL -->|"SSE"| WM
  RECS -->|"SSE"| WM
  EVS -.->|"optional, model API"| ANT
```

- One image for every role: non-root `app` user, read-only root filesystem, `cap_drop: ALL`,
  `no-new-privileges`, tmpfs `/tmp`.
- The replay server has **no internet access**, so a passing eval proves its answers came from the fixture.
- CI (`.github/workflows/ci.yml`) runs pytest + ruff, the stdio harness, the Compose harness, and a
  manual-dispatch Anthropic job using `ANTHROPIC_API_KEY`.
- Remote use (e.g. a Claude.ai connector) needs one always-on replica behind HTTPS, with
  `WIKIPULSE_ALLOWED_HOSTS` set to the public hostname. State lives in memory, so don't scale to zero or run
  multiple replicas.

## 6. Limits and next steps

| Limit | Possible next step |
|---|---|
| State lost on restart; 60-minute cap | Periodic snapshot of the deque, or Redis sorted sets |
| Revert detection is a regex over edit summaries | Use `mediawiki.revision-tags-change` or the revision API for `mw-reverted` tags |
| Same story in five languages is five rows | Resolve titles to Wikidata QIDs and group |
| One process per window | Shard by wiki if throughput grows; the store API stays the same |
| No auth on HTTP | Bearer token or OAuth for public deployments |
