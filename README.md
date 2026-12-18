# WikiPulse MCP

An [MCP](https://modelcontextprotocol.io) server that watches **every edit on every Wikimedia
wiki as it happens** (the public [EventStreams](https://stream.wikimedia.org/?doc) firehose,
~30-50 events/s, no API key) and turns it into breaking-news signals an agent can query:
what's trending, what's suddenly spiking, where edit wars are happening, what was just created.

The repo is mostly about the **harness around it**: deterministic record/replay, an
independent oracle, three layers of evals, a no-MCP baseline, and Docker Compose and CI wiring.

## Why an MCP server, and not just "let the model browse"?

The answers don't exist at any URL. They are **stateful aggregates over an unbounded stream**:

| Question | What it takes |
|---|---|
| "Most-edited articles across all Wikipedias, last 10 min" | Every event from ~900 wikis, grouped and ranked over a sliding window |
| "Which article is spiking vs the previous 15 min?" | 20 minutes of retained history plus a baseline comparison |
| "Is there an edit war right now?" | Revert detection and distinct-editor counts per page over time |

A model with a generic web-fetch tool can't open an infinite SSE stream for minutes. When it tries,
it gets about one second of events before truncation (measured: 14 events from a 20 KB tool-result cap). The
per-wiki MediaWiki `recentchanges` API exists, but it covers one wiki per call, the last few minutes
at best, has no cross-wiki ranking or baseline, and costs tens of paginated calls. The server holds
the rolling window in memory and answers in one call. The `web` condition of the agent evals
measures this instead of just claiming it (see [Results](#results)).

## Tools

Architecture diagrams and design rationale: [docs/DESIGN.md](docs/DESIGN.md).


| Tool | Returns |
|---|---|
| `stream_status` | Source, `as_of` (newest event), minutes of history held, throughput, lag |
| `trending_pages` | Most-edited articles in a window (edits, distinct editors, reverts, bytes) |
| `spiking_pages` | Articles whose edit rate jumped vs a baseline period: the breaking-news signal |
| `edit_wars` | Pages with repeated reverts by 2+ human editors |
| `new_pages` | Newly created articles, newest first |
| `page_activity` | Every change to one page, plus a summary |
| `wiki_activity` | Busiest wikis, events/min, bot share |

All tools are read-only, take validated arguments (bounded windows and limits), return structured
JSON with an `as_of` timestamp, and warn when a window is longer than the history held. The clock
is the stream: "now" is the newest event seen, so a replayed fixture behaves exactly like live data.

```mermaid
flowchart LR
  ES[Wikimedia EventStreams<br/>SSE firehose] -->|live| ING[ingest task]
  FX[(recorded fixture<br/>jsonl.gz)] -->|replay| ING
  ING --> WS[WindowStore<br/>rolling 60 min]
  WS --> MCP[MCP server<br/>stdio / Streamable HTTP]
  MCP --> A[Claude / any MCP client]
  FX --> OR[Oracle<br/>independent re-implementation]
  MCP --> H[Eval harness]
  OR --> H
  H --> R[report.md / summary.json / transcripts]
```

## Quickstart

```bash
uv sync --all-extras

# live server over stdio (for Claude Desktop / Claude Code / Inspector)
uv run wikipulse-mcp serve

# live server over Streamable HTTP
uv run wikipulse-mcp serve --transport streamable-http --port 8000

# record 10 minutes of the stream, then replay it (instantly, or at N x speed)
uv run wikipulse-mcp record fixtures/my.jsonl.gz --minutes 10
uv run wikipulse-mcp serve --replay fixtures/my.jsonl.gz --speed 20
```

Add it to Claude Code:

```bash
claude mcp add wikipulse -- uv run --directory /path/to/wikipulse-mcp wikipulse-mcp serve
# or, against the Compose service:
claude mcp add --transport http wikipulse http://localhost:8000/mcp
```

Give the server a minute to fill its window, then ask *"What's breaking on Wikipedia right now?"*

## Docker Compose

```bash
docker compose up -d                       # live server on http://127.0.0.1:8000/mcp (healthchecked)
mkdir -p results && EVAL_UID=$(id -u) \
  docker compose --profile eval up --build --abort-on-container-exit --exit-code-from evals evals
docker compose --profile record run --rm recorder        # MINUTES=20 FIXTURE=x.jsonl.gz
```

All containers run read-only, as a non-root user, with every capability dropped and
`no-new-privileges` set. In the eval profile, the replay server sits on an `internal` network
with **no internet access**, so a passing run proves the answers came from the fixture and not
from the live web. Only the eval runner gets egress, for the model API.

## The eval harness

```bash
uv run wikipulse-evals run --fixture fixtures/recentchange-sample.jsonl.gz          # no API key needed
ANTHROPIC_API_KEY=... uv run wikipulse-evals run --fixture fixtures/recentchange-sample.jsonl.gz \
    --layers agent --agent anthropic --trials 3
ANTHROPIC_API_KEY=... uv run wikipulse-evals run --capture-minutes 20 \
    --layers agent --agent anthropic --conditions mcp,web                           # fair baseline
# same, billed to a Claude Pro/Max subscription via headless Claude Code (token from `claude setup-token`)
CLAUDE_CODE_OAUTH_TOKEN=... uv run wikipulse-evals run --capture-minutes 20 \
    --layers agent --agent claude-code --model sonnet --conditions mcp,web --trials 3
```

`--agent claude-code` runs each trial as `claude -p`. In the `mcp` condition it gets no built-in tools,
only the WikiPulse server under test. In the `web` condition it gets only Claude Code's `WebFetch`.

`--target` selects the server under test: `stdio` (spawns the real server as a subprocess,
default), `inproc`, or any Streamable HTTP URL. Each run writes `results/<run-id>/` with
`report.md`, `summary.json`, `trials.jsonl` and full per-trial `transcripts/`.

### Layers

| Layer | What it checks | Gate |
|---|---|---|
| **1. Contract** | Server identity and instructions; snake_case names; tool descriptions; every parameter documented; `readOnlyHint`; every tool callable with defaults; structured output with `as_of`; result size under 16 KB (context budget); latency under 2 s; invalid arguments rejected; replay determinism | CI fails on any miss |
| **2. Tool correctness** | Each task in `evals/suite.yaml` calls one tool and compares the projected fields and row order with the **oracle** | CI fails on any miss |
| **3. Agent** | A model gets a natural-language question and the MCP tools, and must finish with `<answer>{json}</answer>`. Graded per field against the oracle, plus trajectory checks (required tools called, tool-call budget) | `--min-pass-rate` |

### Design choices

- **Deterministic replay.** Fixtures are recorded from the live stream. The server's clock is the
  newest event time, so the same fixture always gives the same answers, in CI and on a laptop. The
  harness refuses to run if the server's `as_of` doesn't match the oracle's fixture, which catches
  a server replaying the wrong data.
- **Independent oracle.** [`oracle.py`](src/wikipulse_evals/oracle.py) re-implements the documented
  semantics on raw JSON and doesn't import the server's store. A bug in the server can't also
  hide itself in the expected values.
- **No LLM-as-judge.** Every expected value is computed. Graders are exact (case- and
  underscore-insensitive), numeric with tolerance, or set overlap. They are **tie-aware**: if two
  pages share the top edit count, either one is accepted.
- **Trajectory as well as answer.** A correct answer reached by skipping the right tool, or by
  burning 10 calls, still fails. `pass@k` and `pass^k` (all k trials pass) are reported separately,
  because reliability is a different question from capability.
- **Baseline condition.** `--conditions mcp,web` runs the same tasks with only a generic
  `fetch_url` tool (100 KB / 15 s, like a chat model's browser). Use `--capture-minutes` so the
  baseline is asked about the live present, not a historical fixture.
- **Harness self-test.** The `scripted` agent replays each task's reference calls through the real
  MCP transport. CI exercises the whole agent layer with no API key. A mutation test
  (`tests/test_harness.py`) breaks the revert detector and asserts that the harness catches it.

### Adding a task

```yaml
- id: top_enwiki_article
  prompt: Which English Wikipedia article has had the most human edits in the last 10 minutes?
  answer: {title: string, edits: integer}
  refs:
    top: {tool: trending_pages, args: {window_minutes: 10, wiki: enwiki, limit: 5}}
  expect:
    title: {ref: top, path: "pages[0].title", ties_on: edits}
    edits: {ref: top, path: "pages[0].edits", grade: numeric}
  required_tools: [trending_pages]
  max_tool_calls: 3
```

## Results

Bundled fixture: `fixtures/recentchange-sample.jsonl.gz`, 20 minutes of the live stream
(41,170 events, recorded 2026-12-18 09:56-10:16 UTC, 2.2 MB).

| Layer | Result |
|---|---|
| 1. Contract | 71/71 checks pass (stdio and Streamable HTTP in Compose) |
| 2. Tool correctness vs oracle | 11/11 tasks pass |
| 3. Agent, `scripted` self-test | 10/10 tasks pass |

### Claude with WikiPulse vs Claude with the web

Claude Sonnet ran through headless Claude Code, 10 tasks × 3 trials per condition, on a fresh 20-minute
capture (`fixtures/live-20261218-1115.jsonl.gz`, 42,343 events, as of 11:35 UTC). The web condition was
asked about the live present right after the capture ended. Full report:
[`docs/results/2026-12-18-claude-code-sonnet.md`](docs/results/2026-12-18-claude-code-sonnet.md).

| Condition | Pass rate | Mean tool calls | p50 / p95 latency |
|---|---|---|---|
| **MCP** (WikiPulse tools only) | **90%** (27/30), 100% after the task fix below | 1.0 | 4.9 s / 5.6 s |
| **Web** (`WebFetch` only) | **10%** (3/30) | 1.6 | 37 s / 230 s |

- Web passed only `top_enwiki_article`, which a single English-Wikipedia `recentchanges` API query
  can answer. Every cross-wiki, collaborative-editing, edit-war, bot-share and history question failed.
- All 3 MCP failures came from one flawed task, `unknown_page`. Claude answered "0 edits", and
  the task expected `null`. The task now asks whether the page was edited (expected: `false`).
  A rerun of that task on the same fixture passed 3/3 in both conditions.
- MCP answers took one tool call and about 5 s. The web agent sometimes spent minutes paging the
  MediaWiki API and still saw only one wiki and part of the baseline window.

Same question, both conditions:

> *Which Wikipedia article's edit rate has jumped the most in the last 5 minutes compared with the 15 minutes before that?*

- **MCP:** one `spiking_pages(window_minutes=5, baseline_minutes=15)` call returned
  `enwiki / Carrie Johnson`: 3 edits by 2 editors, 0 in the baseline, spike score 4. Correct.
- **Web:** `WebFetch` on the enwiki `recentchanges` API. Claude reported that it only covered
  English Wikipedia and saw 6.4 of the 15 baseline minutes, then picked "Yair Tzaban" from a
  three-way tie. Wrong, and it says why.

## Layout

```
src/wikipulse_mcp/     server: events, sources (live SSE / replay), store, MCP tools, recorder
src/wikipulse_evals/   harness: suite, oracle, graders, contract checks, agents, runner, report
evals/suite.yaml       tool and agent tasks
fixtures/              recorded stream sample used by CI
tests/                 unit tests, end-to-end harness runs, mutation test
compose.yaml           live server, replay + evals profile, recorder profile
```

## Limitations

- Revert detection is a heuristic over edit summaries. MediaWiki's revert tags aren't in the stream.
- State is in memory and per process: restarting the server empties the window. Retention is
  capped at 60 minutes.
- Titles in different language editions aren't linked (no Wikidata lookups), so a story spiking in
  five languages shows up as five rows.
