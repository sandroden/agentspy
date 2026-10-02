---
type: Database Schema
title: SQLite schema (agentspy.db)
description: Three tables — sessions, events (full JSON payloads, indexed columns) and event_summaries (what the lists read instead of the payload).
resource: server/agentspy_server/store.py
tags: [database, sqlite, schema]
generated: { by: claude-code/claude-opus-5-5, at: 2026-10-02T00:00:00Z }
---

SQLite in WAL mode, a single shared connection with `threading.Lock`;
calls from API/ingest are moved onto threads so as not to block the event
loop. Path from the `AGENTSPY_DB` env.

# Schema

```sql
sessions(id TEXT PK,            -- native session/thread ID or synthetic syn-<fp>
         tag TEXT, title TEXT, model TEXT,
         parent_session_id TEXT, agent_id TEXT,   -- for subagents
         started_at REAL, ended_at REAL, live INTEGER,
         cwd TEXT)                     -- session working dir

events(id INTEGER PK,
       session_id TEXT, kind TEXT,     -- round_trip | hook | mcp
       subkind TEXT,                   -- hook: hook_event_name; mcp: <server>:<method>;
                                       -- round_trip: NULL, 'compaction',
                                       --   'btw', 'suggestion' or 'recap'
       turn_index INTEGER, agent_id TEXT,
       ts_start REAL, ts_end REAL, ttfb_s REAL,
       model TEXT, status INTEGER, stop_reason TEXT,
       input_tokens INT, output_tokens INT,
       cache_read_tokens INT, cache_write_tokens INT,
       cache_write_5m_tokens INT,      -- cache write split by TTL; NULL when
       cache_write_1h_tokens INT,      -- the provider doesn't report the tier
       tool_names TEXT,                -- JSON array
       payload TEXT,                   -- full JSON (request+response)
       dedup_key TEXT)                 -- idempotent natural key (sha256)
-- indexes: (session_id, ts_start), (kind), (turn_index)
-- UNIQUE(dedup_key): idx_events_dedup

event_summaries(event_id INTEGER PK,   -- = events.id
                version INTEGER,       -- SUMMARY_VERSION; negative = unreadable payload
                summary TEXT)          -- JSON, derived from the payload once
```

# Event summaries

The lists (`/events`, `/stats`) and the startup rehydration need a handful
of light fields per event; deriving them used to mean `SELECT *` +
`json.loads` of EVERY payload of the session at every request. On a
session of 277 round trips (637 MB of payloads; one emoji widens a Python
`str` to 4 bytes per character) that was 2.4 GB per read, N concurrent
reads = N copies: the process reached ~10 GB. The payload is now opened
once, when the event is summarized, and afterwards on a click
(`get_event`, `get_artifact_content`), or for the single Responses predecessor
needed by incremental ingest (see below).

- `build_summary(kind, subkind, payload, runtime)` is the ONLY place where
  the fields are derived: `snippet`; for round trips `tool_uses`,
  `input_snippet`, `system_chars`, `tools_chars`, `messages_chars`,
  `artifacts` (inventory, never the content), `advisor` (only when the
  round trip ran one, see below), `btw_question` (only on a side question:
  the question the user typed, 500 chars at most — `input_snippet` there is
  the opening of the whole main conversation), `truncated` (only on a
  stream cut before the end of the message: `{closed_by, blocks}`) and
  `interruption` (only on a request carrying the CLI's interruption marker:
  `{phase, marker, rejected_tool_ids, prompt}` — see
  [service traffic](/design/service-traffic.md), "User interruptions"), plus what the
  [rehydration](/design/correlation.md) needs — `fingerprint` (already
  computed, `null` without a user message) and `tool_use_ids`; for hooks
  `tool_hint` and, on `UserPromptSubmit`, the WHOLE `prompt` (the
  Correlator compares the full text, not a snippet). Nothing that lives in
  a column: `session_id`/`turn_index` change during correlation.
- `insert_event` writes the summary in the same transaction as the event,
  from the dict it already holds. A failure never loses the event: the row
  is marked with the negative version.
- `SUMMARY_VERSION` must be bumped when the derived fields or their rules
  change (artifact recognition included): rows with another version are
  rebuilt (one deliberate exception, the `advisor` record: see "Advisor
  record" below). The version IS the backfill cursor — missing / outdated /
  current / unreadable (`-version`, not retried at every read).
- Backfill (`_summarize_stored`): one payload at a time, read as BLOB
  (`CAST(payload AS BLOB)`), lock released between events, commit every
  50, unreadable payloads counted and marked, never fatal. It runs lazily
  in front of every list read (`_ensure_summaries`, one light query when
  nothing is stale) and for the whole DB with the `agentspy-backfill
  [--db PATH]` command, re-runnable and safe while the server is up.
- `count_stale_summaries(db_path)`: read-only count without the `Store`
  start-up migrations (a DB with no `event_summaries` table counts every
  event) — behind `agentspy-backfill --check`, the upgrade notice of
  `just up`.
- List reads use an explicit column list (`_LIGHT_SELECT`), never
  `payload` and never `SELECT *`; a test with `set_trace_callback` fails
  if a list path or the rehydration names `payload` or uses `*`.

**Why a side table and not an `events.summary` column** (measured on a
copy of the live DB): a column added by `ALTER TABLE` sits AFTER `payload`
in the record, so filling it rewrites the whole row (643 MB of WAL and
4.3 s for one session, vs 0 MB) and every read of it walks the payload's
overflow chain (0.27 s vs 0.002 s). The same effect is still visible on
the two tier columns of a migrated DB: a non-zero `cache_write_1h_tokens`
costs ~0.3 s per aggregation on the big session — I/O inside SQLite, not
Python memory. Not yet addressed.

Measured on the copy (950 MB, 2485 events): backfill 9 s with a peak RSS
of 88 MB and +3 MB of DB; `/events` + `/stats` byte-identical to the
previous implementation on all 98 sessions; server peak ~104 MB after 6+6
concurrent reads of the big session (was ~8 GB).

# `subkind` on round trips

Unused by round trips until the compaction call: `'compaction'` flags the
request with which the runtime summarizes the conversation (see
[correlation](/design/correlation.md), rule 6), `'btw'` the side question
the user asked while the agent worked, `'suggestion'` and `'recap'` the
two side calls the CLI makes on its own (rule 7); every other round trip
keeps `NULL`. It reuses the existing column on purpose — **never add
columns to `events`** (a column added after `payload` sits behind its
overflow chain) — and it is a light column: `/events` and `/stats` expose
it without opening a payload, and the summary shape does not change, so
no `SUMMARY_VERSION` bump. `subkind` is part of the `dedup_key` below: a
compaction call re-ingested through the same code gets the same key.

# Event idempotency

`dedup_key` = `sha256(session_id | kind | subkind | ts_start | ts_end |
payload)` with the payload ALREADY serialized (not re-serialized, so the
backfill key matches the insert key). Only byte-identical events collide;
two distinct but close events (e.g. two `PreToolUse` in the same ms) have
different payloads and stay separate. `insert_event` uses `INSERT OR
IGNORE` and on conflict returns the existing id: re-ingest/re-seed/replay
of the same event do not double-count the aggregated tokens.

The migration (`_migrate_dedup_key_locked`, at store startup) is additive
and idempotent: `ALTER TABLE` guarded by `PRAGMA table_info`, backfill of
the rows with `dedup_key NULL`, `CREATE UNIQUE INDEX IF NOT EXISTS`. Only
if byte-identical rows already duplicated emerge are the copies removed,
keeping the `MIN(id)` (a logged action; on the live DB there are 0).
Verified on a copy of a real DB: no rows removed.

# Cache-TTL migration

`_migrate_cache_tiers_locked` (same startup, same pattern) adds
`cache_write_5m_tokens` / `cache_write_1h_tokens` and backfills them from
`payload -> response.usage.cache_creation`, which has always carried the
tier: nothing is invented, the value was simply not promoted to a column.
Restricted to `kind='round_trip'` with both columns still NULL (idempotent,
negligible on later starts), and guarded by `json_valid(payload)` because
`json_extract` on malformed text raises instead of returning NULL. Measured
on a copy of the live DB (155 MB, 471 round trips): ~2 s, 0 rows where
`cache_write_tokens != 5m + 1h`. NULL is preserved as "tier unknown" —
never flattened to 0 — see [token accounting](/design/token-accounting.md).

# Advisor record: a one-shot re-summarization

The `advisor` record (see [token accounting](/design/token-accounting.md))
is a new summary field that only a handful of round trips have (19 of 1303
on the live DB), and **no light column tells which**: the advisor is a
server-side tool, so it is neither in `tool_names` (client `tool_use`
names only) nor a `subkind`. The two obvious ways were both measured out:
a `SUMMARY_VERSION` bump makes every summary stale and rebuilds them all
from ~1 GB of payloads, and a payload predicate in a candidate query costs
~10 s at every start (see the compaction migration below).

`_migrate_advisor_summaries_locked` (store startup, after the other
migrations) therefore looks at the payloads **once** and records that it
did in `PRAGMA user_version`, until now unused (0): it is from here on the
monotonic *level of the one-shot re-summarizations applied to this DB*
(level 1 = advisor). Level reached → no payload scan ever again.

- The key is written only when there was a call, so the summaries of every
  other round trip are byte-identical to before: that is what makes a
  version bump unnecessary. New captures get the record from
  `build_summary` at ingest, a lazily rebuilt summary likewise.
- The scan: ids of the round trips with a current summary, then one
  `CAST(payload AS BLOB)` at a time and a **byte-substring test in Python**
  (`ProviderAdapter.advisor_hint` = `"advisor_message"`, quotes included)
  before any JSON parsing — never `instr`/`json_valid` in the SQL. The hint
  proves nothing by itself; a hit is re-summarized with `build_summary`,
  where `advisor_summary` has the last word, and the summary is rewritten
  only if it carries the record. With the quotes the hint is sharp: a
  conversation *about* the advisor holds it JSON-escaped (`\"advisor_…`),
  so on the live copy 19 hits = 19 records.
- Measured on a `.backup` copy of the live DB (958 MB, 1303 round trips,
  947 MB of payloads, 2026-09-21): first run **0.87 s** (19
  re-summarized), later runs **~11 ms** (the older-shape check below). The whole `Store()` start went
  from ~1.9 s (the other migrations) to ~2.9 s, once.
- **Records of an older shape are rebuilt at any start.** The record
  gained `snippet` after a first DB had been backfilled; those records ARE
  found on light data — the summaries themselves (`LIKE '%"advisor": {%'`
  + `json_type(summary,'$.advisor.snippet') IS NULL`) — so with the level
  reached the migration rebuilds just them. Measured on a copy of the live
  DB already at level 1 (22 records): 147 ms once, then ~11 ms per start
  (one scan of the summaries, no payload).
- Skipped by a provider with an empty `advisor_hint`; rows with a missing
  or outdated summary are left to the lazy backfill, which builds the
  record anyway.
- Blind spots: `count_stale_summaries` / `agentspy-backfill --check` cannot
  see this kind of staleness (the version did not change); and a round
  trip recorded by an **older** version of the code *after* the level was
  set (an old collector still running next to a newer
  `agentspy-backfill`) keeps a summary without the record.

# Side-call migration

`_migrate_side_calls_locked` (store startup) brings the recorded side
calls — side question (`/btw`), prompt suggestion, recap — in line with
what the [Correlator](/design/correlation.md) now does live (rule 7):
flagged with their `subkind`, on the session they read, a `/btw` with
`btw_question` in its summary. The compaction's way of choosing
candidates on light columns does not work here — from cli 2.1.276 a side
call is an unflagged round trip of a real session like any other, a cli
2.1.219 one hides in a synthetic child labelled `suggestions`, `service`
or `servizio` — so it follows the advisor instead: the payloads are
looked at **once**, and `PRAGMA user_version` level **3** records it.
Level 2 was the same scan for `/btw` alone (earlier code of this
branch): a DB left there is scanned again, its flagged `/btw` rows are
no longer candidates.

- Candidates: every unflagged round trip with a payload, one at a time as
  BLOB, with a byte-substring test (`AgentRuntime.side_call_hints`, any
  of them) before any JSON parsing; `side_call_kind` has the last word.
  The suggestion and recap hints are the markers **opening a JSON
  string** (`": "[SUGGESTION MODE`): quoted inside another string their
  quotes are escaped, so the security monitor's transcripts and the
  conversations about these calls stay out of the parser — measured, 63
  payloads parsed instead of 421 (684 MB). It relies on the store's
  `json.dumps` default separators and on the marker opening its block
  with no leading whitespace, as on every measured call.
- A hit is moved (child of a synthetic session with a parent row) or
  flagged in place by `_attribute_to_main_line_locked`, the part shared
  with the compaction migration — the parent's turn at that `ts_start`,
  the recomputed `dedup_key`, a byte-identical copy removed — then
  re-summarized with `build_summary` if its summary is current (a missing
  or outdated one is left to the lazy backfill, which builds the field
  anyway). Synthetic sessions left empty are deleted
  (`_drop_emptied_synthetic_locked`, shared too).
- Order: after the advisor migration (level 1), so a DB at level 0 does
  not skip the advisor's scan; before the labels, like the compaction. The
  advisor migration writes `max(level, 1)`: the level is monotonic. The
  label backfill now also re-examines sessions titled `suggestions`, the
  label the side calls replaced.
- No `SUMMARY_VERSION` bump: `btw_question` exists only on side
  questions, every other summary is byte-identical.
- Measured on a `.backup` copy of the live DB (1 GB, 1520 unflagged round
  trips, 2026-10-02, at level 1): 7 side questions, 19 suggestions, 35
  recaps; 49 moved to the main session, 12 flagged in place, 13 synthetic
  sessions removed — none is left holding a side call. First start 7.2 s,
  later ones 2.4-3.1 s; later starts read no payload.
- Skipped by a runtime with no `side_call_hints` (opencode, codex).
  Blind spot, as for the advisor: a side call recorded by an older
  collector after the level was set stays unflagged.

# Interruption migration

`_migrate_interruptions_locked` (store startup, right after the side
calls) gives the recorded round trips their `truncated` / `interruption`
summary fields — the advisor's way again: the keys exist only on those
round trips (no `SUMMARY_VERSION` bump) and the payloads are looked at
**once**, `PRAGMA user_version` level **4**. The cut streams are found on
light columns (`status = 200 AND stop_reason IS NULL`); the marker is not,
so every round trip with a current summary is read as BLOB with a byte test
(`AgentRuntime.interruption_hint`, the marker opening a JSON string)
before any JSON parsing; the recognizers have the last word and a row is
rewritten only if it gains a key. Measured on a `.backup` copy of the live
DB (1 GB, 1536 round trips, 2026-10-02): 2 cut streams (4289, 4292), 3
markers (3891, 4285, 4290); ~1.5 s once, nothing afterwards. Skipped
partly by a runtime with no hint (the cut streams are still found). Same
blind spot as the advisor.

# Overtaken round trips: turn fixed on light data

`_migrate_overtaken_round_trips_locked` (store startup, after the
side-call migration) brings the history in line with rule 8 of the
[correlation](/design/correlation.md): a round trip that started before
the first `UserPromptSubmit` of its own turn — a stream the user cut by
sending a prompt, recorded when it ended — takes the turn of the latest
prompt sent before it started. One `UPDATE` with correlated subqueries
on `kind`, `subkind`, `turn_index`, `ts_start` (columns before
`payload`): no payload, no `user_version` level — a fixed row no longer
matches. Skipped by a runtime with native turns (Codex) or without a
prompt hook. Measured on a `.backup` copy of the live DB (1 GB,
2026-10-02): 1 row fixed (rt 4289, turn 5 → 4), ~0.13 s per start
afterwards.

# Organization CLAUDE.md: relabel on light data

The CLAUDE.md artifacts in the summaries used to be labelled from the path
alone ("under `~/.claude/`" = global, anything else = project), so the
organization-managed `/etc/claude-code/CLAUDE.md` showed as
"CLAUDE.md (project)". The label now comes from the description Claude
Code writes in the marker (`organization-managed policy instructions`).
`_migrate_policy_claude_md_locked` (store startup, after the advisor one)
finds the stale rows **on the summaries** — ONE artifact labelled
`CLAUDE.md (project)` whose own `description` says `organization`
(`json_each` over `$.artifacts`, behind a `LIKE` prefilter), i.e. what the
current labelling can no longer produce — and re-summarizes only those from
their payload with `build_summary`. No `SUMMARY_VERSION` bump and no
`user_version` level: a fixed row stops matching, so it is idempotent. The
test must stay per artifact: the first version matched the two words
anywhere in the summary, so a round trip loading BOTH a real project
CLAUDE.md and the policy one matched forever and was re-summarized at every
start (34 round trips on a copy of the live DB, 2026-10-02; 0 with the
per-artifact test, summaries identical). Measured on a copy of the live DB
(1 GB, 2026-09-25): 1 row fixed; ~12 ms per start afterwards.

# Compaction-call migration

`_migrate_compaction_calls_locked` (same startup, same pattern, run
**before** the service-label one so the sessions it empties are not
relabelled first) brings the history in line with what the
[Correlator](/design/correlation.md) now does live: a compaction call
recorded in a synthetic `service`/`servizio` child is moved to its parent
(`session_id`, `subkind='compaction'`, `turn_index` = the latest turn the
parent had reached at that `ts_start` — the `PreCompact`'s own turn), the
calls that already sat on the real session are flagged in place, and the
synthetic sessions left with no events (and no children) are deleted.
`event_summaries` is keyed by `event_id`, so a moved event keeps its
summary and nothing is orphaned.

- **`dedup_key` is recomputed** for every touched row: the key includes
  `session_id` and `subkind`, and a re-ingest of the same call through
  today's correlation must collide with the migrated row instead of
  duplicating it. If the new key already exists the candidate is that very
  duplicate: it is removed with its summary, logged as a warning (0 on the
  live copy).
- **Candidates are chosen on light columns only**: (A) unflagged round
  trips of `syn-` sessions that have a parent and a generic title
  (`service`, `servizio`, or `compaction`), (B) unflagged round trips of a
  session between a `PreCompact` hook and the following `SessionStart`
  (or 900 s). Only those payloads are then read, one at a time, with a
  substring test (`AgentRuntime.compaction_hint`) before any JSON parsing;
  `is_compaction` has the last word. A first version put `json_valid` /
  `instr(payload, …)` in the candidate query: SQLite drove it from
  `idx_events_kind` and evaluated them on **every** round trip before the
  joins — measured ~10 s at every start, idempotent runs included.
- Measured on a `.backup` copy of the live DB (954 MB, 2485 events,
  2026-09-21): first run **0.40 s** — 2 calls moved (events 1911, 2395),
  2 flagged in place (3539 HTTP 400 and its retry 3540), 2 `syn-` sessions
  removed, 0 duplicates; second and third run **0.13–0.16 s**, nothing
  touched. What is left to re-examine at each start is the unrecognized
  generic service traffic (11 round trips, ~12 MB), as for the labels.
- Skipped entirely by a runtime with no `compaction_hint` (opencode).
- Not covered: a compaction call in a synthetic session **without** a
  parent (no hooks at the time) stays where it is, unflagged.

# Key Store methods

- `upsert_session` — merges `started_at=min`/`ended_at=max`, COALESCE on
  the other fields.
- `reassign_session` — moves the events from a synthetic session to the
  real one and absorbs its metadata (the [correlation](/design/correlation.md)
  merge).
- `get_sessions(only=None)` — own usage aggregates + including recursive
  descendants; counts the turns with `turn_index >= 1`. The advisor
  records are summed apart (`advisor`, `advisor_incl_children`, grouped by
  advisor model) with `json_extract` on the summaries — never the payload
  — behind a `LIKE '%"advisor": {%'` prefilter; measured on the 958 MB
  copy: ~10 ms for all sessions, ~3 ms with `only` on the biggest one
  (the unary `+e.kind` keeps SQLite on the session index). With `only=<id>`
  it returns that session alone and aggregates `events` only for it and
  its descendants: it is the form used by the ingest path.
- `get_event_summary(event_id)` — the lightweight summary of ONE event
  (`WHERE id=?`), same shape as the items of `get_session_events`, read
  from the summary just written. The ingest path uses it for the
  WebSocket broadcast instead of re-reading the whole session.
- `get_session_events` / `get_session_stats` — light columns + summary,
  never the payload; `get_event` / `get_artifact_content` — the payload,
  on a click. They feed the [REST API](/interfaces/rest-api.md). The stats
  items carry the `status` column too: a failed call (HTTP >= 400) has
  NULL token columns, and the status is what tells it from an empty context.
- `delete_sessions` also removes the summaries of the deleted events.

The DB and the logs stay outside the repository.

# Responses context lookup

Codex keeps its original request and response in `payload`, plus a
`request.normalized` display view. `build_summary` uses that view for snippets
and artifact inventories. The summary gains native `turn_id` for round
trips/hooks, native-identity fingerprints, and `provider` / `response_id` for
captured Responses records — without a `SUMMARY_VERSION` bump: no Anthropic
record has those fields (596 of 600 sampled summaries of the live DB rebuilt
byte-identical, the rest differing only by the older advisor migration), and
Codex records live in a DB of their own. Use the matching runtime/provider for
that DB.

`idx_summaries_response` indexes the provider and response ID JSON fields in
`event_summaries`, followed by descending event ID. `response_record(id)`
resolves the newest matching Responses record through that index, then reads
only its payload. This is an intentional ingest-side exception to the
click-only read path: an incremental `previous_response_id` needs its captured
predecessor, including after a restart. It never searches JSON inside unrelated
payloads. Deleted events lose their summaries through the existing explicit
cleanup, so their lookup entries disappear too.

The reconstructed full context is still persisted per round trip: this reduces
read amplification, not the accumulated size of captured histories. See the
[Codex runbook](/runbooks/codex.md).
