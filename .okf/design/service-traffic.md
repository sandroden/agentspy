---
type: Design Note
title: Recognizing CLI service traffic
description: The CLI spends model calls on its own machinery (safety, suggestions, titles, probes); each kind is told apart by discriminants read off the live DB, and named in the session title.
tags: [service, sessions, recognition, teaching]
generated: { by: claude-code/claude-opus-5-5, at: 2026-10-02T00:00:00Z }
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
| `title` | the conversation wrapped in `<session>…</session>` | 8 sessions |
| `agent sdk` | system opens with `You are a Claude agent, built on…Agent SDK` | 16 rt / 8 sessions |
| `quota` | `max_tokens: 1` (the body is literally `"quota"`) | 16 rt / 5 sessions |
| `compaction` | the LAST user message has a text block opening with `CRITICAL: Respond with TEXT ONLY…` and containing `Your task is to create a detailed summary of the conversation so far` | 4 rt / 3 sessions (2026-09-21, 1303 round trips scanned, no other hit) |
| `btw` | the LAST user message has a text block opening with `<system-reminder>This is a side question from the user` | 6 rt / 3 sessions (2026-10-02, 1513 round trips scanned; 2 of them HTTP 400 attempts) |
| `suggestion` | the LAST user message has a text block (or is a string) opening with `[SUGGESTION MODE`; not under the security monitor's system prompt | 19 rt (2026-10-02, 1524 round trips scanned; 4 of them HTTP 400 attempts) |
| `recap` | same, opening with `The user stepped away and is coming back` | 35 rt (same scan; 7 of them HTTP 400 attempts) |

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

# Side calls are not service traffic either

Three calls read the whole main context and answer outside it: the
**side question** (`/btw`), a question the user asks while the agent
keeps working; the **prompt suggestion**, the CLI predicting what the
user will type next; the **recap**, the CLI summarizing where things
stand for a user coming back. Like the compaction they have a recognizer
of their own (`AgentRuntime.side_call_kind` → `'btw'` / `'suggestion'` /
`'recap'`, with `side_question_text` for the `/btw` question and
`side_call_hints` as the store's byte prefilter) and the
[Correlator](/design/correlation.md) attributes the call to the session
it reads, with that `subkind`. The three labels are the same kind of
safety net as `compaction`, and come right after it, before `title`.
They replace the old `suggestions`, which searched the WHOLE history for
the marker: measured, the cli 2.1.219 synthetic children it named held
suggestions, recaps and side questions alike, because all the side calls
forked from the same rewritten history share its fingerprint.

The suggestion and the recap read only the LAST user message too, and
only a block that OPENS with the marker. That rule is what keeps the
**security monitor** out: the transcript it grades is its last user
message, and measured on 136 of its round trips it quotes
`[SUGGESTION MODE` — always mid-block (a tool call editing this very
runtime), never opening one; its system prompt excludes it anyway.

The shape, measured on 6 round trips: the reminder opens its own text block
in the LAST user message (only there counts: from the second side question
on, the earlier ones are replayed in the history). cli 2.1.219 writes the
question after `</system-reminder>` in the same block — sometimes after a
block with the user's previous text — and appends a `role:"system"`
message; cli 2.1.282 sends the question as a block of its own followed by
`Never consult the advisor tool.`. System, tools, model and session header
are the main line's; the cache writes go to the 5-minute tier (the main
line writes 1h). `side_question_text` returns the question without the
reminder, the trailer or other reminders; the summary keeps it as
`btw_question` ([schema](/interfaces/sqlite-schema.md)).

# Calls by data flow: where the advisor sits

What separates service traffic from the conversation is not who makes the
call but where its data comes from and goes to:

| kind | input | output | where it shows |
|---|---|---|---|
| ordinary round trip | the main context | appended to the main context | the session's line |
| service traffic (rows above) | a prompt of the CLI's own | consumed by the CLI | a synthetic child session |
| sub-agent | a task written by the parent | one `tool_result` in the parent | a child session |
| **compaction call** | the WHOLE main context | **replaces** the main context | the session's line, `subkind='compaction'` |
| **advisor call** | the WHOLE main context | **re-enters** the main context as a block | **inside** a round trip of the line |
| **side question (`/btw`)** | the WHOLE main context + the thread of the earlier side questions | **no** — stays in the side thread, never in the main context | the session's line, `subkind='btw'`, but **outside** the main context |
| **prompt suggestion** (started by the CLI) | the WHOLE main context, no thread | **no** — offered in the input box; it enters only if the user sends it, as the user's prompt | the session's line, `subkind='suggestion'`, **outside** the main context |
| **recap** (started by the CLI) | the WHOLE main context, no thread | **no** — shown to the user, never sent back | the session's line, `subkind='recap'`, **outside** the main context |

The advisor is of the compaction's family — whole context in, result back
into the context — but it is not even a request of its own: it is a
**server-side tool** (`tools` entry
`{"type": "advisor_20260301", "name": "advisor", "model": …}`) that the API
runs inside the round trip that called it. Measured on the live DB
(2026-09-21, 22 of 1346 round trips, 16 on top-level sessions and 6 on
sub-agents / synthetic sessions):

- the response carries `server_tool_use` (name `advisor`, **input `{}`** —
  there is no question, the whole transcript is forwarded) followed by
  `advisor_tool_result`, whose `content` (an object, in some payloads a
  JSON string) is `advisor_result` with a readable `text`, or
  `advisor_redacted_result` with an `encrypted_content` blob (see "The
  advice may come back encrypted" below);
- the blocks of the same response BEFORE the call are the last thing the
  advisor finds in the transcript — the de-facto question: in 15 of the 22
  Claude writes nothing readable first (no block, or only an empty
  `thinking`), in the others a sentence like "Ho la mappa completa. Chiedo
  un parere prima di fissare l'approccio."; the blocks AFTER the result
  (text, `tool_use`) show what Claude did with the advice;
- `usage.iterations` reads `message → advisor_message → message`, where
  every other round trip has a single `message`; the advisor iteration
  names its `model` and reads the context **uncached**
  (`cache_read_input_tokens` = 0 in all 22; e.g. 97,763 and 285,460 input
  tokens);
- no hook fires and Claude Code sends no `tool_result`: nothing but the
  payload shows it.

## The advice may come back encrypted

Measured on the same 22 round trips:

| advisor model | CLI | result | round trips |
|---|---|---|---|
| `claude-opus-4-8` | claude-cli/2.1.199 | `advisor_result`, plain text | 5 |
| `claude-opus-5` | claude-cli/2.1.219 | `advisor_redacted_result` | 14 |
| `claude-fable-5-1` (tool entry with `defer_loading: true`) | claude-cli/2.1.278 | `advisor_redacted_result` | 3 |

It is the **API** that returns the advisor's text as an opaque
`encrypted_content` blob — not agentspy, and nothing else in the round
trip is encrypted. Claude Code cannot read it either: it sends the block
back unchanged in the following requests, where only the model can read
it. It is the same family as redacted thinking: in all 22 responses every
`thinking` block arrives with an empty text and only a signature. What
decides between clear and encrypted is **not established**: advisor model
and CLI version are confounded (each model was seen with one CLI version
only), and the `redact-thinking-2026-02-12` beta header is present in all
three groups, so it is not that header. The UI says exactly this and no
more: the sub-card reads "advice not readable — the API returns it
encrypted, like thinking", the advisor-pass detail carries the full
explanation and shows what Claude did right after the advice, the only
readable trace of it.

So there is nothing to correlate: recognition is
`ProviderAdapter.advisor_summary` ([adapter layers](/design/adapter-layers.md)),
the record travels in the event summary
([SQLite schema](/interfaces/sqlite-schema.md)) and its weight is a matter
of [token accounting](/design/token-accounting.md). The compaction call is
the one request that drops the advisor tool and its `system` section
([correlation](/design/correlation.md), rule 6).

# User interruptions: no call of their own, two traces

The user can interrupt Claude while it works — Esc, or a prompt sent while
it is busy (C-x C-s in Claude Code). It is not a call: the model API never
hears of it when it happens. Measured on the live DB (2026-10-02, 1536
round trips, 3 interruptions: two in session 16d74db4 with cli 2.1.287, one
in 9ea54ee7 with cli 2.1.278), it leaves two traces:

- **The cut stream** — interrupted while Claude was *writing*: Claude Code
  closes the SSE stream. The round trip ends HTTP 200 with no stop reason
  and no error: rt 4289 got one `content_block_delta` of an empty thinking
  block, 3.3 s; its `output_tokens` 8 is the count `message_start`
  announces, not a final one (that comes with `message_delta`, which never
  came) — what was billed is not known. What it **read** is real (82.2k,
  cache included). Nothing of the partial answer survives: the next
  request (4290) has the same 22 messages as 4289, plus the new user
  blocks; the cut assistant turn is simply not there.
  `ProviderAdapter.stream_truncated` recognizes it (`summary.truncated`,
  with the types of the blocks the stream had started). The other cut
  stream of the DB is suggestion 4292, closed before `message_start`
  (`usage: {}`, see the side calls).
- **The marker** — the NEXT request carries a text block of the CLI's own
  in its LAST user message, after the tool results and before the new
  prompt: `[Request interrupted by user]` (Claude was writing: rt 4290,
  3891) or `[Request interrupted by user for tool use]` (a tool was
  running: rt 4285). In the tool case the tool's `tool_result` is the
  rejection — `is_error`, "The user doesn't want to proceed with this tool
  use. The tool use was rejected…" — and no output of the command reaches
  the model (whether the command had already done something is not in the
  payload: `PreToolUse` 4281 came 6 s before the prompt, no
  `PostToolUse` is recorded). The marker and the prompt are **one user
  message appended to the existing context**, not a new conversation: same
  `messages`, same fingerprint, cache read as usual (80.2k on 4285).
  `AgentRuntime.interruption` recognizes it (`summary.interruption`:
  `phase` tool / generation, the rejected `tool_use_id`s, the prompt typed
  after the marker).

Who cut a stream: an old record cannot say — HTTP 200, no stop reason, no
error is all there is. The proxy now records it (`response.closed_by`):
`client` when the client went away mid-stream (Claude Code on an
interruption; Codex too, right after `response.completed`, a complete
stream), `upstream_error` on a network error from upstream; absent when the
upstream ended the stream. A call still in progress is never confused with
a cut one: the proxy records a round trip when its stream ends, so it is
not in the DB yet. Esc **without** a new prompt: the cut stream is
recorded, the marker waits for the next prompt, however late — rt 3891
carries it with "puoi procedere", sent 1 h 48 min after the last recorded
step (the cut round trip itself is missing there: none was recorded
between 22:04 and 23:52, cause not established). An Esc during a tool with
no prompt after it leaves no trace in the traffic: the rejection travels
with the next prompt, if one comes.

A prompt sent while the stream runs opens the next turn before the stream
is recorded: the cut round trip keeps the turn it answered (rule 8 of the
[correlation](/design/correlation.md)).

# Why the generic label survives

Title generation is indistinguishable from a real conversation by its
system prompt (`You are Claude Code…`) and is recognized only by a marker
in the messages (the side calls too, but by the last message only). That marker **is not on every
round trip**: measured 11 out of 13 on a session then labelled `suggestions`. Two consequences:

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
The side calls are moved the same way, also before the labels
(`_migrate_side_calls_locked`); the sessions still titled `suggestions`
afterwards are re-examined like the generic ones.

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
