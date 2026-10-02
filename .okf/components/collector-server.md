---
type: Service
title: Collector server (agentspy_server)
description: Single Starlette+uvicorn process assembling proxy, ingest, SQLite store, REST/WS API and static UI on port 8082.
resource: server/agentspy_server
tags: [backend, python, starlette, uv]
generated: { by: claude-code/claude-opus-5-5, at: 2026-10-02T00:00:00Z }
---

Python package `agentspy_server` (uv project, hatchling, Python ≥3.11).
Entry point: `agentspy = "agentspy_server.app:main"`. It is the core of
the [architecture](/architecture.md).

# Startup

```bash
cd server && uv run agentspy     # listens on 127.0.0.1:8082
```

Environment variables: `AGENTSPY_PORT` (default 8082), `AGENTSPY_DB`
(default `./agentspy.db`), `AGENTSPY_UPSTREAM` (default
`https://api.anthropic.com`), `AGENTSPY_REHYDRATE_HOURS` (default 48 —
the Correlator's rehydration window at startup, see
[correlation](/design/correlation.md)), `AGENTSPY_PROVIDER` (default
`anthropic`) and `AGENTSPY_RUNTIME` (default `claude-code`) — see
[adapter layers](/design/adapter-layers.md).

# Modules

| Module | Role |
|--------|------|
| `app.py` | Starlette assembly: `create_app(db_path, upstream)` for isolated instances (tests), `main()` reads env and launches uvicorn. `_handle_round_trip()` connects proxy → correlate → store → WS. Serves `/ui/*` from `frontend/dist` with SPA fallback; catch-all → proxy. |
| `proxy.py` | `ProxyForwarder.forward()`: pure provider-agnostic transport — streaming forward, redaction of sensitive headers, timing, record emission. Body analysis and SSE reconstruction delegated to the provider. A stream the upstream did not end is marked `response.closed_by` = `client` (the client went away: an interruption) or `upstream_error`. |
| `providers/` | [Provider layer](/design/adapter-layers.md): `base.py` (`ProviderAdapter`, `StreamCollector`) + `anthropic.py` (`SSECollector`, `analyze_request_body`, usage normalization, `advisor_summary`: the advisor call made inside a round trip). Registry via `get_provider()`. |
| `runtimes/` | [Agent runtime layer](/design/adapter-layers.md): `base.py` (`AgentRuntime`) + `claude_code.py` (hook vocabulary, session header, tool hints, slash-commands) + `claude_code_artifacts.py` (formerly `context_artifacts.py`; labels each CLAUDE.md — and AGENTS.md, which Claude Code reads where there is no CLAUDE.md — organization / global / project from the scope the marker's description names, the path only as fallback; the `Contents of` marker is matched on a line of its own and its path may contain spaces, as the macOS managed policy under `Application Support` does). Registry via `get_runtime()`. |
| `correlate.py` | Assigns round trips to sessions/turns/subagents — the most delicate part; the Claude Code vocabulary comes from the runtime. A round trip takes the turn open when it started, not when it was recorded (rule 8). See [correlation](/design/correlation.md). |
| `ingest.py` | `POST /ingest/hook` and `POST /ingest/mcp`. See [ingest API](/interfaces/ingest-api.md). |
| `store.py` | SQLite WAL, single locked connection, calls dispatched to threads; snippet/hint via runtime, advisor record via provider (`Store(db, runtime, provider)`; `create_app` builds the provider first and hands the same instance to store and proxy). The per-round-trip stats carry the HTTP `status` (a light column), so the UI can tell a failed call from an empty context, and the `advisor` record (from the summary). See [schema](/interfaces/sqlite-schema.md). |
| `backfill.py` | `agentspy-backfill [--db PATH]`: builds the missing/outdated [event summaries](/interfaces/sqlite-schema.md) of a whole DB (otherwise built lazily on first read). `--check` only reports (read-only, silent when nothing is stale): `just up` runs it after the start, so whoever upgrades from a version without summaries gets the count and the command. |
| `api.py` | Read-only REST. See [REST API](/interfaces/rest-api.md). |
| `ws.py` | `ConnectionManager` for broadcast. See [WebSocket](/interfaces/websocket.md). |

Only true model calls (`ProviderAdapter.is_model_call`: body with
`messages` + path ending in `/messages`) are correlated and persisted
(HEAD, `/v1/models`, `count_tokens` are discarded).

`_handle_round_trip()` stores the `subkind` the Correlator returns: `None`
for an ordinary round trip, `compaction` for the call that summarizes the
conversation, which the [correlation](/design/correlation.md) attributes
to the session it compacts (`AgentRuntime.is_compaction`, False for a
runtime that does not know the notion), `btw` / `suggestion` / `recap`
for a side call, attributed to the session it reads
(`AgentRuntime.side_call_kind`). The per-round-trip stats expose
it, like `status`, from a light column. The two traces of a user
interruption (`truncated`, `interruption`) travel in the summary instead
(see [service traffic](/design/service-traffic.md)).

Startup rehydration lives in `_rehydrate_correlator()`, a function of its
own and not inline in `lifespan`: a local of the `lifespan` generator
(suspended on its `yield` while the server runs) is never released. The
snapshot is light anyway: it carries the persisted summaries, no payload.

Memory rule of the read side: a payload is opened when the event is
summarized and on a click, never to build a list. See
[event summaries](/interfaces/sqlite-schema.md).

After every insert (`_handle_round_trip()`, `/ingest/hook`, `/ingest/mcp`)
the WebSocket broadcast reads back ONE event (`Store.get_event_summary`)
and ONE session (`Store.get_sessions(only=...)`): cost independent of the
length of the session.

Record emission toward `_handle_round_trip()` is best-effort and off the
critical path: on the non-streaming path it is fire-and-forget
(`asyncio.create_task`), on the SSE branch it is awaited but guarded by
try/except. A store error (DB locked, disk full) is logged and does not
turn a successful round trip into a 500.

# Dependencies

`starlette>=0.37`, `uvicorn>=0.30`, `httpx>=0.27`, `websockets>=12`
(required: without it, uvicorn rejects the `/ws` upgrade with a 404).
Dev: `pytest`, `pytest-asyncio` (asyncio_mode=auto).

# Tests

```bash
cd server && uv run pytest    # 40+ tests: store, proxy, api, correlate
```

# Codex support

The openai-responses provider supports HTTP/SSE plus a Responses WebSocket relay separate from UI /ws. Completed and interrupted captures survive stream cancellation. Predecessor lookup in SQLite supports incremental context reconstruction after restart. See the [Codex runbook](/runbooks/codex.md).

Responses incremental ingestion additionally reads one indexed predecessor
payload through `Store.response_record`; it does not scan round-trip payloads.
The summary keeps the native turn identity for lightweight rehydration (new
fields on Codex records only, no `SUMMARY_VERSION` bump).
