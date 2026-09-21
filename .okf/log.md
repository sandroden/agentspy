# Bundle Update Log

## 2026-09-21
* **Fix**: [collector server](/components/collector-server.md), [correlation](/design/correlation.md) — startup rehydration moved into `_rehydrate_correlator()`: as a local of the `lifespan` generator the snapshot (deserialized payloads of the sessions of the last 48 h) stayed alive for the whole life of the process.
* **Fix**: [SQLite schema](/interfaces/sqlite-schema.md), [ingest API](/interfaces/ingest-api.md), [collector server](/components/collector-server.md) — after an insert the ingest path reads back ONE event (`Store.get_event_summary`) and ONE session (`Store.get_sessions(only=...)`) for the WebSocket broadcast, instead of re-reading (and deserializing) the whole session and aggregating the whole `events` table at every ingested event.
* **Fix**: [frontend](/components/frontend.md) — `loadStatsFor` deduplicates in-flight `/stats` requests per session, and `loadSession` goes through it: a timeline open no longer asks the server for the same (expensive) series two or three times.
* **Update**: [frontend](/components/frontend.md) — dashboard stats loaded lazily and comparison narrowed: `/stats` is fetched only for the featured session and its descendants, and "compare" overlays the last `compareCount` sessions the user visited (default 3, configurable in Customize; `recentSessionIds` in the store, `utils/recentSessions.ts`) instead of every top-level session. The switch moved from the two charts into the view (`showOthers`, `v-model:show-others`), so it is one for both; `ContextChart` gets a legend.
* **Migration**: bundle migrated from OKF v0.1 to **v0.2** with `okf_validate --migrate`: `timestamp` hoisted to `generated: { by, at }` on all 22 concepts (`by: process:okf-migrate`, since the author of pre-v0.2 content is not recoverable — those concepts read as `unverified`), `okf_version` bumped in the root index. Left as they were: the prose `# Citations` sections of [architecture](/architecture.md), [opencode plugin](/components/opencode-plugin.md), [adapter layers](/design/adapter-layers.md) and [decisions](/design/decisions.md) — they cite a removed PLAN.md and conversations, not linkable sources, so there is nothing to lift into `sources`.
* **Fix**: [frontend](/components/frontend.md) — separate explicit session selection from background timeline loading: a WebSocket reconnect no longer replaces the dashboard selection with the last opened timeline. Regression tests also check refreshed events and preservation of the paused playhead.

## 2026-09-20
* **Update**: [frontend](/components/frontend.md) — one session selection common to both views: `openSession` now writes `featuredSessionId` too and the Timeline/Dashboard toggle reads it first, so the two views can no longer drift apart (open A, pick B on the dashboard, land back on A).
* **Update**: [frontend](/components/frontend.md) — dashboard line charts scoped to `descendantsOf(featured)` instead of the whole family from the root ancestor: featuring a sub-agent no longer drags its siblings in, and the scope matches `MetricCards` / `SubagentBars`.

## 2026-09-19
* **Update**: [frontend](/components/frontend.md) — the dashboard's "Context per round trip" chart is scoped to the featured session: it used to draw one line per top-level session in the store (39 dimmed lines on the live DB, invariant across selections, and both axes scaled on them); now the other sessions are opt-in behind a "compare with other sessions" checkbox, as `CumulativeChart` already did, and the scales follow the shown series only.

## 2026-09-18
* **Update**: [Run tagging](/design/run-tagging.md) — `claude-spy --new` (install scripts and [installation docs](../docs/installation.md)) starts the clean arm of a comparison from an empty `CLAUDE_CONFIG_DIR`: no memory, history, user settings, local plugins or user MCP servers, with the credentials copied over and the wizard/trust/marketplace prompts pre-answered. Documented the one leak verified on 2.1.276: under `$HOME` the user `CLAUDE.md` returns as the project file of an ancestor directory.
* **Update**: Prices realigned with the Anthropic list — the tier no longer follows from the family alone, so `pricing.ts` gets a `VERSIONED` list of regexes on the model id ahead of the family table ([token accounting](/design/token-accounting.md), [frontend](/components/frontend.md)). Three corrections: fable/mythos are their own tier ($10/$50, no longer priced as opus), with the cache read at 0.025×input on 5.1 (the only exception to the 0.1× rule) and 0.1× on 5; sonnet 5 drops to $2/$10 (cache read 0.2), while sonnet 4.x keeps $3/$15.

## 2026-07-31
* **Update**: Artifact reader — clicking a row of "what the context carries along" opens the content as it entered the context (markdown rendered via markdown-it, images inline, tools as JSON), read on demand from the new `GET /api/events/{id}/artifact` ([REST API](/interfaces/rest-api.md)); on the runtime side the concrete `extract_artifact_content` next to the light inventory ([adapter layers](/design/adapter-layers.md), [frontend](/components/frontend.md)). The badge keeps the jump to the round trip of first appearance.

## 2026-07-30
* **Update**: Timeline metrics follow the playhead — while paused the session cards (and a new compact `tok · $cost (+step)` readout in the sticky player bar) describe the run up to the player's position, with the contribution of the round trip under the cursor; the "incl. sub-agents" row stays on the final totals ([frontend](/components/frontend.md), [decisions](/design/decisions.md)). New `utils/playhead.ts`, `utils/usage.ts`, `composables/useSessionStats.ts`; playhead getters (`playerSteps`, `playerPosition`, `cursorEvent`) moved into the store.

## 2026-07-28
* **Update**: Cache-write TTL split (5m / 1h) promoted from the payload to the `cache_write_5m_tokens` / `cache_write_1h_tokens` columns, with an additive migration + backfill on existing round trips ([SQLite schema](/interfaces/sqlite-schema.md), [adapter layers](/design/adapter-layers.md)). Per-tier pricing (1h = 2×input, 5m = 1.25×) and the tier series in the dashboard/context-fill charts ([token accounting](/design/token-accounting.md)).

## 2026-07-25
* **Update**: `kimi` family (Moonshot) in the frontend — pink color, 256k window for K2 / 1M for K3, Moonshot kimi-k3 list prices in `pricing.ts` ([token accounting](/design/token-accounting.md), [frontend](/components/frontend.md)). Two new rows in the [agent × provider matrix](/runbooks/agent-provider-matrix.md) (Claude Code / opencode + Kimi via Moonshot, upstream `https://api.moonshot.ai/anthropic`, port 8084, status "to validate") plus a dedicated section; new "Kimi via Moonshot" section in [`docs/providers-and-gateways.md`](../docs/providers-and-gateways.md).
* **Update**: Bundle translated to English (full `.okf/` translation). `README-it.md` and `PLAN.md` removed from the repo; user-facing documentation restructured under `docs/` (slim README + thematic pages). Decisions previously kept in PLAN.md are preserved in [decisions](/design/decisions.md) and [architecture](/architecture.md).

## 2026-07-17
* **Creation**: [opencode plugin](/components/opencode-plugin.md) — second `AgentRuntime` (`runtimes/opencode.py` + `opencode_artifacts.py` + JS plugin), validated E2E: correlation to a single session, `callID` == `toolu_…`, artifacts split out of the system into a single block. Updated [adapter layers](/design/adapter-layers.md).
* **Creation**: [Agent × provider matrix](/runbooks/agent-provider-matrix.md) — the Claude Code/opencode × Anthropic/GLM-via-OpenRouter variants, with validation status and the OpenRouter emulation quirks (usage in the delta, `cost` field).
* **Update**: [Token accounting](/design/token-accounting.md) and [frontend](/components/frontend.md) — `glm` family (color, 200k/1M window, OpenRouter rates); collector: prompt usage accepted from `message_delta` only when `message_start` does not report it.

## 2026-07-16
* **Creation**: [Adapter layers — provider and agent runtime](/design/adapter-layers.md) — the backend's Anthropic/Claude Code knowledge confined to the specializable packages `providers/` and `runtimes/`; the persisted neutral model = the Anthropic shape. Updated [architecture](/architecture.md), [collector server](/components/collector-server.md), [correlation](/design/correlation.md), [skill recognition](/design/skill-recognition.md).
* **Deletion**: Standalone proxy (`agentspy_proxy.py` and its concept) — prototype removed from the repo; the [JSONL format](/interfaces/jsonl-log-format.md) stays documented as historical (the logs in `logs/` still serve as test fixtures).

## 2026-07-08
* **Update**: [frontend](/components/frontend.md) — dashboard polish: clicking on the charts opens the detail in place, session list and quick start box removed (the latter behind the "?" button in the sidebar footer), Claude/LLM bubble in the timeline turned green (`--c-llm` token).
* **Creation**: [Skill and slash-command recognition](/design/skill-recognition.md) — 🎓 badge for the `Skill` tool, turn trigger for slash-commands and a chip in the detail that measures the injected SKILL.md; updated [frontend](/components/frontend.md) (`utils/command.ts`, Skill icon, extended SystemReminderText).

## 2026-07-07
* **Update**: [Frontend](/components/frontend.md) — names of the two views (Charts = graphical dashboard, Timeline = interaction flow) and the sidebar button turned into a bidirectional toggle between the two; also documented the round-trip badge in the sidebar.
* **Initialization**: Created the OKF bundle by deriving it from README.md, PLAN.md and the source code.
* **Creation**: [Architecture](/architecture.md) with the three observation channels.
* **Creation**: Components — [collector server](/components/collector-server.md), [hook script](/components/hook-script.md), [MCP wrapper](/components/mcp-wrapper.md), [frontend](/components/frontend.md), standalone proxy (removed 2026-07-16), [seed demo](/components/seed-demo.md).
* **Creation**: Interfaces — [REST API](/interfaces/rest-api.md), [WebSocket](/interfaces/websocket.md), [ingest API](/interfaces/ingest-api.md), [SQLite schema](/interfaces/sqlite-schema.md), [JSONL format](/interfaces/jsonl-log-format.md).
* **Creation**: Design — [correlation](/design/correlation.md), [run tagging](/design/run-tagging.md), [token accounting](/design/token-accounting.md), [decisions](/design/decisions.md).
* **Creation**: Runbooks — [quickstart](/runbooks/quickstart.md), [development and testing](/runbooks/development.md).
