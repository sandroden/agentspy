---
type: Design Note
title: Traffic ↔ session correlation
description: How the proxy round trips (without a session_id) are assigned to sessions, turns and subagents — the most delicate part of the backend.
resource: server/agentspy_server/correlate.py
tags: [correlation, sessions, subagents]
generated: { by: claude-code/claude-opus-5-5, at: 2026-10-02T00:00:00Z }
---

The traffic that crosses the proxy carries no `session_id`: the
`Correlator` (in-memory state: `session_state`, `fingerprint_to_session`,
`tool_use_to_fingerprint`, `prompt_to_session`) derives it with these
rules, in order of strength:

1. **tool_use_id** — the `PreToolUse` hook carries `session_id` +
   `tool_use_id`; the previous round trip contained the `tool_use` block
   with that id (`toolu_...`) → it binds the API conversation to the hook
   session, absorbing any synthetic session (`reassign_session` +
   broadcast `session_removed`).
2. **UserPromptSubmit** — advances `turn_index += 1` authoritatively;
   from that point `has_hooks=True` and the heuristic on the user text is
   disabled. The prompt is remembered in `prompt_to_session` to bind
   conversations without tool calls.
3. **Conversation fingerprint** — sha256 of (serialized system + first
   user message + `session_key`), with `_strip_volatile` removing the
   `cache_control` markers (they move between round trips). The
   `session_key` is the header declared by the
   [runtime](/design/adapter-layers.md) (`AgentRuntime.session_id_header`;
   for Claude Code `x-claude-code-session-id`, cli >= 2.x, on every
   request, verified present 100% of the time and stable within a
   conversation): without it, two concurrent runs with the same system
   and the same first prompt would collapse into the same synthetic
   session. Same fingerprint → same session even without hooks.
4. **`x-agentspy-tag` header** — assigns the tag (see
   [run tagging](/design/run-tagging.md)).
5. **Subagents** — real schema verified empirically (2026-07-07): the
   hooks generated *inside* a subagent carry `agent_id`/`agent_type` but
   the **parent's** `session_id`; the event goes to the child session
   `sub-<agent_id>` (with `parent_session_id`), while
   `SubagentStart`/`SubagentStop` stay as markers on the parent's
   timeline.
6. **Compaction call** — when Claude Code compacts a conversation
   (auto-compact or `/compact`) it makes ONE call: the same `messages`
   history as the main line, with a summary instruction appended as a
   text block to the last user message, and with the `advisor` tool and
   its section stripped from `system`. `system` changes, so the
   fingerprint changes: left to rule 3 the call opened a synthetic
   `service` child session, and where it landed was incidental (measured,
   4 round trips in 3 sessions: two in a `syn-` child, two on the real
   session only because a `/compact` leaves the user's last prompt in that
   message and the prompt binding fired). Conceptually it is a step of the
   main line — its input is the main history, its output becomes
   `messages[1]` of the next main-line request — so
   `correlate_round_trip` asks the runtime (`AgentRuntime.is_compaction`,
   see [service traffic](/design/service-traffic.md)) and, if the header
   names a session already known via hooks (the same `has_hooks` guard as
   the `syn-` nesting), attributes the round trip to that session, in its
   current turn (the compaction follows the `UserPromptSubmit`, so that is
   its turn). The event is flagged `subkind='compaction'`
   ([schema](/interfaces/sqlite-schema.md)) wherever it lands. The
   round trips recorded before this rule are brought in line by a startup
   migration of the store (same concept, "Compaction-call migration").

   Three choices worth keeping:
   - **Stateless recognition**, from the request alone. A
     `PreCompact` → `SessionStart source=compact` window would be fragile:
     hooks arrive asynchronously, the proxy records a round trip when its
     response *ends* (~100 s later), and a rejected compaction is retried
     (measured: HTTP 400, then 200).
   - **The fingerprint is registered for the real session.** `rehydrate`
     maps every stored round trip's fingerprint to its session anyway, so
     not doing it live would make correlation differ across a restart.
     Measured, that fingerprint is shared by the retries only; after the
     compaction `messages[0]` is the summary, so the main line moves on
     to a new fingerprint and cannot be captured by it.
   - **The pending prompt is not consumed.** The first post-compaction
     round trip is a new conversation by fingerprint and finds its
     session through the prompt binding (rule 2): the compaction call,
     whose last message may hold that same prompt, must leave it there.
     Nor does a compaction ever open a heuristic turn.

7. **Side calls** — three calls read the whole main context and answer
   outside it (`AgentRuntime.side_call_kind`): the **side question**
   (`/btw`, started by the user), the **prompt suggestion** and the
   **recap** (both started by the CLI on its own, see below). The `/btw`
   first: the user asks something on the side while the agent works. Claude Code answers it with ONE call: the main
   history with a reminder appended to the last user message
   (`<system-reminder>This is a side question from the user…` — "a
   separate, lightweight agent", "You have NO tools available") and the
   question. Its input is the whole main context, plus the thread of the
   earlier side questions; its output stays in that thread and **never
   re-enters the main context** — the opposite of a sub-agent. Where it
   used to land depended on the CLI (measured, 6 round trips): cli
   2.1.282 sends the main history unchanged, so the fingerprint found the
   main session and the call read as an ordinary round trip; cli 2.1.219
   rewrote the history (thinking dropped), so it opened a synthetic child
   — **shared** with the suggestions and recaps forked from the same
   rewrite, labelled `suggestions` or `service`.

   The **suggestion** (`[SUGGESTION MODE: Suggest what the user might
   naturally type next…]`) and the **recap** (`The user stepped away and
   is coming back. Recap in under 40 words…`) are the same shape: the
   main history plus the CLI's instruction as the last user message.
   Measured on the live DB (2026-10-02: 19 suggestions, 35 recaps, cli
   2.1.199 → 2.1.282), in contrast with the `/btw`:
   - **no thread**: no suggestion or recap ever carries an earlier side
     call in its history — each one is the main history at that moment
     (the main line's last request + its final answer: N+2 messages)
     plus the instruction;
   - **who and when**: nobody types them. The suggestion fires as the turn
     ends (the `Stop` hook arrives while it runs); the recap ~3 minutes
     after the `Stop` (25 of 28 within 180-220 s), to be shown when the
     user comes back;
   - **the whole request is the main line's**: same `system`, same tools
     (all of them — a `/btw` has none), same `max_tokens` (64000 or
     128000), cache written in the **1-hour** tier like the main line
     (the `/btw` writes 5 minutes), so they read it almost all from cache
     (e.g. rt 4229: 70,482 cache-read tokens, 108 uncached, 103 out);
   - **the answer stays out**: a recap's text never shows up in a later
     main request; a suggestion's text only when the user accepts it, and
     then as the user's own prompt (measured once: rt 2724 → the next
     prompt opens with its text);
   - same anonymous `SubagentStop` right after.

   `correlate_round_trip` asks the runtime (`side_call_kind`, same
   stateless last-user-message rule as the compaction, see
   [service traffic](/design/service-traffic.md)) and, when the header
   names a session known via hooks, attributes the call to it, in its
   current turn, flagged `subkind` = `'btw'` / `'suggestion'` /
   `'recap'`. Unlike the compaction:
   - **the header wins over the fingerprint**, which may already point to
     that shared synthetic child;
   - **the fingerprint is not registered** for the main session: with the
     rewrite it is the side calls' own, and claiming it would make it the
     main line's. `rehydrate` skips the side calls' fingerprints (and
     tool_use ids) for the same reason, so a restart changes nothing.

   Like the compaction it never consumes a pending prompt and never opens
   a heuristic turn. Claude Code then fires a `SubagentStop` with an empty
   `agent_type` (it runs each side call as an anonymous forked agent):
   it stays a plain marker. The round trips recorded before this rule are
   brought in line by a one-shot startup migration
   ([schema](/interfaces/sqlite-schema.md), "Side-call migration").

8. **Round trip overtaken by a prompt** — the proxy records a round trip
   when its stream ENDS. A prompt the user sends while it is still
   streaming (Claude Code cuts the stream: C-x C-s, or Esc and a prompt)
   has advanced `turn_index` by then, so the cut round trip took the turn
   it did not answer — measured, rt 4289 of session 16d74db4 read as
   "round trip 1/2" of turn 5, next to the very prompt that interrupted
   it. `SessionState.prompt_turns` keeps the `(ts, turn)` of the latest
   `UserPromptSubmit` hooks (the hook's own `ts`, now passed to
   `correlate_hook`) and, in a hooked session without native turns, a
   round trip takes the turn open when it **started**
   (`turn_at(timing.ts_start)`). Measured on the live DB (2026-10-02):
   rt 4289 is the only round trip of a hooked session that started
   before its turn's prompt; every other one starts 0.09 s or more after
   it, so the rule moves nothing else. `rehydrate` restores the pairs
   from the snapshot (`ts_start` is a light column) and a startup
   migration fixes the rows recorded before
   ([schema](/interfaces/sqlite-schema.md), "Overtaken round trips").
   What the interruption leaves in the payloads is in
   [service traffic](/design/service-traffic.md), "User interruptions".

# Degradation without hooks

Synthetic sessions `syn-<fingerprint[:12]>` and heuristic turns: a new
turn if the last user message is textual (not a `tool_result`) and the
text differs from the previous one.

# Rehydration at startup

The `Correlator` is in-memory: without rehydration a collector restart
would make `turn_index` start over from 1 (round trips renumbered and
overlapping), the hook-less round trips would create new `syn-` sessions
and the MCP/subagent joins (`tool_use_id`) would be lost. At startup
(`_rehydrate_correlator` in `app.py`, called by the lifespan — a separate
function so that the snapshot is released on return) `Correlator.rehydrate` reconstructs from the store the
essential state of the recently active sessions (window
`AGENTSPY_REHYDRATE_HOURS`, default 48h): the maximum `turn_index` per
session, `has_hooks`, `fingerprint_to_session` and
`tool_use_to_fingerprint`, and the `UserPromptSubmit` prompts. None of it
is recomputed from payloads: `rehydration_snapshot` returns, per event,
the [summary](/interfaces/sqlite-schema.md) persisted at insert —
`fingerprint` (computed then with `fingerprint_inputs`, the same inputs as
live correlation), `tool_use_ids` and the whole `prompt` — so a restart
reads no payload, however large the recent sessions are. The ids are the DEFINITIVE DB ones (post
merge), so the fingerprints already point to the right session. It is
best-effort: on failure it logs and starts empty.

# Known limits

- Fingerprint collisions with identical test prompts: resolved when
  `session_key` is present (header or distinct hook session_ids). Without
  the header *and* without hooks (old cli, no hooks) two identical runs
  stay indistinguishable: the proxy has no information to separate them.
- Out-of-order requests (retry / Claude Code parallelism): ordered by ts
  and out-of-order is tolerated.
- Compaction: the call itself is attributed to the main line (rule 6),
  but re-stitching the *post*-compaction conversation (a new fingerprint)
  still relies on the prompt binding or on the first tool call.
- A **sub-agent compacting its own context** carries the parent's id in
  the session header, like all sub-agent traffic: rule 6 attributes that
  call to the parent's main line. Not solved — telling the two apart
  would need the history compared with the parent's.
- A side call without a hooked parent stays in a synthetic session
  (flagged with its `subkind`, labelled `btw` / `suggestion` / `recap`
  when nested); a reworded marker makes it an ordinary round trip again.
- Without a hooked parent, or if the CLI rewords the summary instruction,
  the compaction call falls back to the previous behaviour: a synthetic
  session — top-level and untitled without a hooked parent (still flagged
  `subkind='compaction'`), the generic `service` child when reworded.

# Codex support

Codex supplies native thread and turn IDs, preferring per-frame metadata over WebSocket handshake headers. These override prompt fingerprints; hook and wire turn IDs are deduplicated, including after rehydration. Child identities remain native thread IDs. See the [Codex runbook](/runbooks/codex.md).

Codex rehydration consumes the persisted `turn_id` with the event's current
`turn_index`, restoring the native-turn map without payload reads. The stored
fingerprint uses native thread identity when available, even when the request
has no user message; otherwise it uses the normalized request view. Hook-only
turns are restored too, so the next wire call for that turn is not counted twice.
