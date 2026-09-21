---
type: Design Note
title: Recognizing CLI service traffic
description: The CLI spends model calls on its own machinery (safety, suggestions, titles, probes); each kind is told apart by discriminants read off the live DB, and named in the session title.
tags: [service, sessions, recognition, teaching]
generated: { by: claude-code/claude-fable-5-1, at: 2026-09-21T00:00:00Z }
---

A synthetic session bound to a real parent is not a conversation: it is the
CLI spending model calls on itself. Until now they all showed up as `service`
in the sidebar, which hid the fact that they do very different jobs — one
watches the agent, another suggests what to type, another just probes. The
request already says which is which: the runtime knows the prompts
([adapter layers](/design/adapter-layers.md)).

# Discriminants

Measured on the live DB (624 round trips), never guessed. Encoded in
`ClaudeCodeRuntime.service_label`:

| label | discriminant | measured |
|---|---|---|
| `security 1` | system opens with `You are a security monitor…` + `stop_sequences: ["</severity>"]` | 94 rt / 5 sessions |
| `security 2` | same prompt + `stop_sequences: ["</block>"]` | 85 rt / 3 sessions |
| `security monitor` | same prompt, no stop sequence (variant not forced into either stage) | 1 rt |
| `suggestions` | `[SUGGESTION MODE` opening a message block | 34 rt / 18 sessions |
| `title` | the conversation wrapped in `<session>…</session>` | 8 sessions |
| `agent sdk` | system opens with `You are a Claude agent, built on…Agent SDK` | 16 rt / 8 sessions |
| `quota` | `max_tokens: 1` (the body is literally `"quota"`) | 16 rt / 5 sessions |
| `compaction` | the LAST user message has a text block opening with `CRITICAL: Respond with TEXT ONLY…` and containing `Your task is to create a detailed summary of the conversation so far` | 4 rt / 3 sessions (2026-09-21, 1303 round trips scanned, no other hit) |

The two safety stages are the prompt's own vocabulary, not our naming: *"Stage
1 does NOT apply user intent or ALLOW exceptions — stage 2 will handle
those."* Stage 1 grades harm and answers `<severity>N</severity>` on a 0-100
scale where 50 is the block threshold; `max_tokens: 64` with the stop sequence
gives round trips of 9 output tokens.

The system prompt is matched **block by block**, not on the concatenation:
Claude Code sends `system` as a list whose first block is the billing header,
so the prompt that identifies the traffic is never at offset 0.

# Compaction is not service traffic

The last row is the odd one: the compaction call is a step of the main
conversation, not machinery running beside it. `is_compaction` is a
recognizer of its own (`AgentRuntime.is_compaction`, False by default for
the other runtimes) and its first consumer is the
[Correlator](/design/correlation.md), which attributes the call to the
session it compacts and flags it `subkind='compaction'`. In
`service_label` the label is a safety net, not a path ingest normally
takes: a title is only given to a synthetic session nested under a hooked
parent, and that is exactly the case the Correlator now routes to the
parent. Live it takes an edge case (a call recorded while its parent was
not yet known via hooks, nested when its retry arrives); otherwise it is
the label backfill that writes it, on calls recorded before the rule.

It reads the **last** user message only, and only a block that *opens*
with the instruction (both phrases required: the opening line alone is
shared with other "no tools" prompts). After a compaction the instruction
is gone from the history, but a conversation *about* compaction — or a
user pasting the prompt — carries the same sentences elsewhere. For the
same reason it comes **before** `suggestions` and `title` in
`service_label`: their markers are searched in the whole history, which a
compaction call carries in full.

# Why the generic label survives

Two kinds are indistinguishable from a real conversation by their system
prompt (`You are Claude Code…`) — suggestions and title generation — and are
recognized only by a marker in the messages. That marker **is not on every
round trip**: measured 11 out of 13 on a suggestions session. Two consequences:

- `upsert_session(title_weak=True)` — the generic label fills the field but
  never overwrites a sharper one already found. Without it the first
  unrecognizable round trip would drag the session back to `service`.
- The backfill scans a session's round trips **in chronological order** and
  the first label found wins; stopping at the first round trip would give an
  order-dependent result.

The same problem shows up **inside** the safety family: `security monitor` (no
stop sequence) says which family the traffic belongs to, not which stage, and
it coexists with the sharper variant in the same session — measured on
`syn-866e1c0072ca`: 43 round trips at `</block>` plus one with no stop
sequence. It is therefore declared in `generic_service_labels`: weak like the
fallback, so it fills the field but is superseded by the stage. Ingest and
backfill apply the same rule, so a session gets the same name whether it was
labelled live or relabelled later.

What stays unrecognized stays unrecognized on purpose: a synthetic session not
yet bound to its parent carries a normal conversation, byte for byte
(measured: payloads of 400-800 KB opening with `<system-reminder>`). Inventing
a label for it would be worse than the generic one.

# Backfill

`_migrate_service_labels_locked` at store startup, same pattern as the other
two migrations ([SQLite schema](/interfaces/sqlite-schema.md)): additive,
idempotent, guarded by `json_valid(payload)`, restricted to sessions still
carrying a generic title. Generic means `service` **or** `servizio`: the label
was written in Italian before the UI was translated and a live DB holds both.

The compaction calls are not relabelled but **moved**: a migration of
their own (`_migrate_compaction_calls_locked`, see
[SQLite schema](/interfaces/sqlite-schema.md)) runs first and puts them on
the session they compact, deleting the synthetic session it empties. The
`compaction` label is therefore left to the calls that cannot be moved
(the parent is not a row of `sessions`) and to the live edge case above.

Measured on a copy of a real DB (155 MB, 2026-07-28): 0.6 s, 12 of 15 service
sessions relabelled (8 `title`, 3 `security 2`, 1 `quota`), the other 3
left generic because they are the unrecognizable case above. Sessions with a
real title (`Explore`, tags) are not touched. The cost of later starts is
proportional to what is left unrecognized, not to the DB.

# Limits

- Recognition is by prefix on the prompts and by marker: a rewording of the
  opening words of a service prompt makes the traffic fall back to `service`
  (degradation, not an error).
- The compaction recognizer depends on the wording of the summary
  instruction (measured on cli 2.1.x): reworded, the call goes back to a
  generic `service` synthetic session, as before.
- The `sub-agent` badge in the UI is `!!parent_session_id`, so it still covers
  both real Task subagents and these synthetic sessions — a separate concern
  from the label, see the TTL note in
  [token accounting](/design/token-accounting.md).
