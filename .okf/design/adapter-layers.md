---
type: Design
title: Adapter layers — provider and agent runtime
description: Two axes of specialization (providers/ for the LLM protocol, runtimes/ for the coding-agent conventions) behind which all of the backend's Anthropic/Claude Code knowledge is confined.
tags: [design, extensibility, provider, runtime]
generated: { by: claude-code/claude-opus-5-5, at: 2026-10-02T00:00:00Z }
sources:
  - resource: "server/agentspy_server/providers/base.py"
  - resource: "server/agentspy_server/runtimes/base.py"
---

The backend's coupling to "Claude Code talking to Anthropic" lives on two
independent axes, each confined in a specializable package with a
registry + environment variable:

| Layer | Package | Isolates | Selection |
|-------|---------|----------|-----------|
| Provider | `server/agentspy_server/providers/` | the LLM API's wire protocol: what a model call is, body analysis, reconstruction from the SSE stream, usage field names | `AGENTSPY_PROVIDER` (default `anthropic`) |
| Agent runtime | `server/agentspy_server/runtimes/` | the coding-agent conventions: session header, hook names, MCP bridge, real last user message, tool hints, slash-command snippet, context artifacts | `AGENTSPY_RUNTIME` (default `claude-code`) |

Supporting **opencode with Anthropic models** = a new `AgentRuntime` —
done: `runtimes/opencode.py` + [ingest plugin](/components/opencode-plugin.md),
validated E2E on 2026-07-16. Supporting **Codex/OpenAI Responses** is implemented by
`openai_responses.py` + `runtimes/codex.py`; see the
[Codex runbook](/runbooks/codex.md). The
concrete combinations are in the
[agent × provider matrix](/runbooks/agent-provider-matrix.md).

# The neutral model is the Anthropic shape

Key decision: the internal model that is persisted and rendered — content
blocks `text|thinking|tool_use|tool_result|image`, usage with neutral
names (`input_tokens`, `output_tokens`, `cache_read_tokens`,
`cache_write_tokens` plus the TTL split `cache_write_5m_tokens` /
`cache_write_1h_tokens`, null when the provider doesn't report it) in the
DB columns — is deliberately **derived from
Anthropic's Messages API**. Consequences:

- for Anthropic the translation is ~identity → the DBs already captured
  stay valid with no migration;
- the frontend dispatches on `block.type` and neutral usage columns;
  providers translate outputs at ingest and readers select a normalized
  request view when available;
- the raw request body stays persisted as it was passed over the wire: it
  is the educational material, it is not normalized away.

# Interfaces

`ProviderAdapter` (providers/base.py): `is_model_call(path, body)`,
`analyze_request(body)`, `stream_collector()`, `json_response_summary(body)`,
`normalize_usage(usage)`. The `ProxyForwarder` stays pure
provider-agnostic transport; the emitted record carries the `provider`
field. One concrete question a provider may ignore:
`advisor_summary(response)` (default `None`) with its prefilter
`advisor_hint` (default `""`) — did the API run a server-side advisor
inside this round trip? It is wire shape (`usage.iterations`, the
`server_tool_use` / `advisor_tool_result` blocks), hence provider and not
runtime knowledge; the `Store` takes a `provider` next to its `runtime`
and asks it in `build_summary`. See
[token accounting](/design/token-accounting.md). Another:
`stream_truncated(response)` (default `None`) — did the stream end before
the message did (HTTP 200, no stop reason, no error)? The proxy records
who closed it (`response.closed_by`: `client` / `upstream_error`) and the
provider reads it back; see [service traffic](/design/service-traffic.md),
"User interruptions".

`AgentRuntime` (runtimes/base.py): a declarative vocabulary
(`session_id_header`, `hook_user_prompt`, `hook_pre/post_tool_use`,
`hook_subagent_start/stop`, `hook_stop`, `hook_session_start`,
`hook_pre_compact`, `compaction_hint`, `side_call_hints`, `mcp_tool_use_id_key`,
`system_reminder_prefix`) + derived helpers (`is_session_end`,
`is_subagent_hook`, `is_tool_call_hook`, `tool_use_id_from_mcp_meta`,
`is_system_reminder`) + abstract parsers (`last_user_message`,
`tool_hint`, `command_snippet`, `extract_artifacts`) + one concrete
parser with a default, `extract_artifact_content(body, key)` (the content
of a single artifact, for the reader in the UI: returns `None` — "not
available" — for a runtime that does not implement it). Two more
concrete questions a runtime may ignore: `service_label(body)` (which CLI
machinery a request belongs to, default `None`) and `is_compaction(body)`
(is this the call that summarizes the conversation? default `False`),
`side_call_kind(body)` (is this a side call — `'btw'`, `'suggestion'`,
`'recap'` — that reads the main context and answers outside it? default
`None`), with `is_side_question(body)` derived from it and
`side_question_text(body)` (which question the user typed in a `/btw`,
default `None`), and `interruption(body)` with its prefilter
`interruption_hint` (the trace of a user interruption in the last user
message — the CLI's marker, the rejected tools, the new prompt — default
`None`) —
see [service traffic](/design/service-traffic.md). The Claude Code
artifact inventory (formerly `context_artifacts.py`) is now
`runtimes/claude_code_artifacts.py`, an implementation detail of
`ClaudeCodeRuntime`.

The split between inventory and content is deliberate:
`extract_artifacts` runs for **every** round trip of a session (events and
stats) and must stay light — identity + size only; the content, which can
be a whole file or a base64 image, is re-read from the body only when the
user opens it (`GET /api/events/{id}/artifact`).

# Runtime layer boundaries

- The **hook payload field names** (`session_id`, `prompt`,
  `tool_use_id`, `tool_name`, `agent_id`…) do NOT go through the runtime:
  they are the neutral format of the [ingest API](/interfaces/ingest-api.md).
  For an agent whose native events have a different shape, the
  translation is the job of the agent-side hook script/plugin, not the
  server.
- The *generic* [correlation](/design/correlation.md) heuristics (sha256
  fingerprint, synthetic sessions, structural turn detection) stay in the
  `Correlator`; the runtime can also provide authoritative session/turn identities.
- The **frontend** is not (yet) parameterized: model families, context
  windows, pricing, tool icons are extensible tables in
  `frontend/src/utils/` — extensible, but outside these layers.

# Responses integration

`ProviderAdapter.prepare_record(record, lookup)` adds `request.normalized`
and `context_analysis` before correlation; raw `request.body` stays intact.
Readers use `request_view` with a legacy raw-body fallback. The frontend now
uses the normalized view for request rendering and snippets.
`AgentRuntime.request_identity` optionally supplies authoritative session/turn
IDs; `child_session_id` and `native_child_sessions` allow native child identities.
The original fingerprint heuristics remain the fallback.

OpenAI models have a family color and tool icons. Unknown costs and context
limits are unavailable rather than inherited from Claude defaults.
