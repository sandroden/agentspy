---
type: API
title: REST API (/api/*)
description: Read-only REST endpoints used by the frontend for replay and lazy detail.
resource: server/agentspy_server/api.py
tags: [api, rest, backend]
generated: { by: claude-code/claude-opus-5-5, at: 2026-10-02T00:00:00Z }
---

Served by the [collector server](/components/collector-server.md) on
`http://127.0.0.1:8082`.

# Endpoints

| Endpoint | Response |
|----------|----------|
| `GET /api/sessions` | Session list with aggregates: own tokens **and** including subagents, duration, turn count, round trips, live, tag. The advisor calls are summed apart — `advisor` / `advisor_incl_children`: `[{model, calls, input_tokens, cache_read_tokens, output_tokens}]`, one entry per advisor model, `[]` when none — because they are billed but are not in `usage`. |
| `GET /api/sessions/{id}/events` | Lightweight event summaries (without payload), ordered by `ts_start`. Served from the persisted [event summaries](/interfaces/sqlite-schema.md): the payloads are not read. |
| `GET /api/events/{id}` | Full event row with the complete payload (lazy-loaded on click). 404 if absent. |
| `GET /api/events/{id}/artifact?key=<kind>\|<path>` | Content of a single context artifact of that round trip (`{kind, label, path, media_type, format, content, images, chars}`), read on demand. 400 without `key`, 404 if the artifact is not in that body. |
| `GET /api/sessions/{id}/stats` | Per-round-trip series (real tokens + HTTP `status` + `subkind` — null, `compaction` for the call that summarizes the conversation, a point the charts draw differently, or `btw` / `suggestion` / `recap` for a side call, which is not a point of the main line — + char estimates of system/tools/messages + `artifacts` inventory + `advisor`, `btw_question`, `truncated` and `interruption`, see below) for the context-fill. A failed call (`status` >= 400) has null tokens: the charts draw it as an error mark, not as 0 tokens. Same source as `/events`: persisted summaries, no payload. The response shapes did not change with the summaries. |

# Event summary

```
{id, kind, subkind, session_id, turn_index, agent_id,
 ts_start, duration_s, ttfb_s, model, status, stop_reason,
 usage{...}, tool_names, snippet, input_snippet, advisor, btw_question,
 tool_use_ids, truncated, interruption}
```

`truncated` and `interruption` (on the event summaries and on the `/stats`
items) are `null`, or the two traces of a user interruption (see
[service traffic](/design/service-traffic.md), "User interruptions"):
`truncated` = `{closed_by, blocks}` on a round trip whose stream was cut
before the end of the message (`closed_by`: `client`, `upstream_error` or
`null` = not recorded), `interruption` = `{phase, marker,
rejected_tool_ids, prompt}` on the request that carries the CLI's marker.
`tool_use_ids` (event summaries only) lists the ids of the tool calls of
the response, in order: `rejected_tool_ids` points into the previous round
trip's list.

`btw_question` (on the event summaries and on the `/stats` items) is
`null`, or — on a side question (`subkind='btw'`, see
[correlation](/design/correlation.md)) — the question the user typed.

`advisor` (on the event summaries and on the `/stats` items) is `null`, or
the advisor call made **inside** that round trip:
`{model, calls, input_tokens, cache_read_tokens, output_tokens, result, snippet}`
with `result` = `readable` | `redacted` | `null` and `snippet` = the
opening (240 chars, whitespace collapsed) of a readable advice, `""`
otherwise. Its tokens are in no
`usage` field — those describe the main model's context — see
[token accounting](/design/token-accounting.md). It comes from the
persisted summary: no payload is read. `GET /api/events/{id}` does not
carry it: the detail has the payload, `usage.iterations` included.

The data comes from the [SQLite schema](/interfaces/sqlite-schema.md);
the equivalent live channel is the [WebSocket](/interfaces/websocket.md).
