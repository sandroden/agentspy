---
type: Runbook
title: Codex and OpenAI Responses
description: Capture Codex wire traffic and lifecycle with a separate provider/runtime instance.
tags: [codex, openai, responses, proxy, hooks]
generated:
  by: codex/gpt-6
  at: 2026-09-22T00:00:00Z
sources:
  - resource: server/agentspy_server/providers/openai_responses.py
  - resource: server/agentspy_server/runtimes/codex.py
  - resource: server/agentspy_server/responses_ws.py
  - resource: docs/codex.md
---

# Configuration

Use `AGENTSPY_PROVIDER=openai-responses`, `AGENTSPY_RUNTIME=codex`, a separate
DB and port (8085 in the guide). Upstream is `https://api.openai.com` for an
API key or `https://chatgpt.com` for Codex's ChatGPT login. The launcher
`scripts/codex-spy` sets the appropriate path and authentication mode without
editing user config. HTTP/SSE is default; `--spy-websocket` enables WebSockets.
Full commands and hook installation are in `docs/codex.md`.

# Identity and context

The runtime prefers per-request `client_metadata` thread/turn IDs to handshake
headers, essential when a WebSocket spans turns. Native thread IDs prevent
identical prompts or compacted histories from joining unrelated sessions.
Hook turn IDs and proxy turn IDs share a deduplication map. Native child IDs
are linked through lifecycle hooks. Unknown identity falls back to existing
[correlation](/design/correlation.md) heuristics.

Requests retain raw `body`, with a separate `normalized` display view.
`previous_response_id` resolves through persisted Responses records; missing
predecessors or conversation state remain explicitly partial. This is an
observed-context reconstruction, not a claim to know server-hidden context.
Tool calls/results, images and readable reasoning summaries map into existing
content blocks. Unknown items and encrypted reasoning remain opaque.

Observed with a ChatGPT login (CLI 0.155.1, `gpt-6-astra`, live capture of
2026-09-22): the body has NO `tools` nor `instructions` field. The tools come as
an `additional_tools` input item (role `developer`), grouped in namespaces; the
instructions as `developer` messages ahead of the conversation (base prompt,
`<skills_instructions>`, `<permissions instructions>`, `<collaboration_mode>`,
`<multi_agent_role>`...); the user's words after a user message made only of
injected blocks (`<recommended_plugins>`, `<environment_context>`). The
normalized view maps them to `tools` (flattened, `namespace` kept as a field),
`system` (leading developer messages only, and never in an incremental request,
which inherits system and tools from its predecessor) and `messages`; an
all-text tool output becomes a string. Without this the context composition was
all "messages" (system 0, tools null) — about 30.7k + 33.5k characters out of
~66k on a first request. One artifact per instruction block, named after its
opening tag. The simulated upstream of the tests used the documented API shape
(`instructions` / `tools` fields), which is why only a live capture showed it.

# Accounting and transport

New input = reported input minus cached input. Output already includes
reasoning. No cache-write TTL is invented. Costs use the OpenAI list by model id
(API-equivalent also with a ChatGPT login); a model outside the list is `n/a`,
and an unknown context window draws no limit line. See
[token accounting](/design/token-accounting.md).

HTTP/SSE and WebSocket frames are forwarded unchanged. A WebSocket produces
one record per response.create generation, keyed by stream_id when supplied.
Disconnects preserve partial outputs; persistence survives pump cancellation.
The UI's `/ws` route remains distinct from the model relay.

# Verification and boundaries

Tests cover provider decoding, raw preservation, usage, restart reconstruction,
thread isolation, hook deduplication and HTTP/WebSocket transports. An optional
installed-CLI test uses a local fake upstream (Codex 0.155.1). A separate live ChatGPT smoke check on 2026-09-21 verified basic
authentication, text and usage capture over HTTP and WebSocket with gpt-6-astra. Chat Completions, Realtime and transcript ingestion are
outside this implementation. Prompt markers and parent/child links need hooks.

WebSocket warmup requests (`generate: false`) use separate service identities,
but remain in the predecessor store. Successful Responses streams without a
Content-Type header are recognized from the request (observed on ChatGPT).

# Integration with persisted summaries

After the memory changes, summaries use the normalized request view and retain
native turn IDs. Rehydration reads those summaries; predecessor resolution uses
an index on the summary's provider/response ID and opens a single payload.
`SUMMARY_VERSION` is NOT bumped: the new fields exist only on Codex records,
which live in their own DB, so a bump would rebuild every Claude Code summary
to an identical result. An explicit backfill must use `AGENTSPY_RUNTIME=codex` and
`AGENTSPY_PROVIDER=openai-responses`, with the Codex DB path.

Advisor/compaction visualization and navigation from main are preserved.
Unknown prices propagate through advisor and session totals as `n/a`; an empty
usage costs $0 whatever the model.
