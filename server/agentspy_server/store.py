"""SQLite (WAL) persistence for sessions and events.

A single shared connection, protected by a lock: the expected write scenarios
(proxy + hooks + mcp of a single educational work session) do not justify a pool
or a dedicated scheduler. The lock also serializes reads for simplicity: the
traffic volume is that of a single developer at work, not a multi-user service.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

from .correlate import COMPACTION_SUBKIND, SIDE_CALL_SUBKINDS, fingerprint, fingerprint_inputs
from .providers import ProviderAdapter, get_provider
from .request_view import request_view
from .runtimes import AgentRuntime, get_runtime

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    tag TEXT,
    title TEXT,
    model TEXT,
    parent_session_id TEXT,
    agent_id TEXT,
    started_at REAL,
    ended_at REAL,
    live INTEGER,
    cwd TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT,
    kind TEXT,
    subkind TEXT,
    turn_index INTEGER,
    agent_id TEXT,
    ts_start REAL,
    ts_end REAL,
    ttfb_s REAL,
    model TEXT,
    status INTEGER,
    stop_reason TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_read_tokens INTEGER,
    cache_write_tokens INTEGER,
    -- split of cache_write by cache TTL (5 minutes / 1 hour): NULL if the
    -- provider does not expose it, so "unknown tier" != "0 tokens in that tier"
    cache_write_5m_tokens INTEGER,
    cache_write_1h_tokens INTEGER,
    tool_names TEXT,
    payload TEXT,
    dedup_key TEXT
);

-- Lightweight summary of an event, derived from its payload ONCE (at insert,
-- or by the backfill for older rows): the lists (/events, /stats) and the
-- startup rehydration read this and never the payload. A side table and not a
-- column of `events`: a column added after `payload` sits behind its overflow
-- chain (every read walks the whole payload) and filling it rewrites the row.
CREATE TABLE IF NOT EXISTS event_summaries (
    event_id INTEGER PRIMARY KEY,
    -- SUMMARY_VERSION of the code that built it; negative = the payload could
    -- not be summarized (kept so that it is not retried at every read)
    version INTEGER NOT NULL,
    summary TEXT
);

CREATE INDEX IF NOT EXISTS idx_events_session_ts ON events(session_id, ts_start);
CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind);
CREATE INDEX IF NOT EXISTS idx_events_turn ON events(turn_index);
-- Index only the lightweight summaries, never the payload overflow pages.
CREATE INDEX IF NOT EXISTS idx_summaries_response ON event_summaries(
    json_extract(summary, '$.provider'), json_extract(summary, '$.response_id'), event_id DESC
);
"""


def _dedup_key(
    session_id: str | None,
    kind: str,
    subkind: str | None,
    ts_start: float | None,
    ts_end: float | None,
    payload_text: str | None,
) -> str:
    """Idempotent natural key of an event: only BYTE-IDENTICAL events collide.
    It includes the ALREADY serialized payload text (not re-serialized, so the
    key computed at backfill matches the one from the insert). Two legitimately
    distinct but close events (e.g. two PreToolUse in the same ms) differ in the
    payload (tool_use_id/tool_input) → different keys."""
    parts = [
        str(session_id),
        str(kind),
        str(subkind),
        repr(ts_start),
        repr(ts_end),
        payload_text or "",
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def default_db_path() -> str:
    return os.environ.get("AGENTSPY_DB", "./agentspy.db")


def _snippet_from_payload(kind: str, subkind: str | None, payload: dict | None) -> str:
    """Extracts a short representative text for the event lists (best-effort)."""
    if not payload:
        return ""
    try:
        if kind == "round_trip":
            message = (payload.get("response") or {}).get("message") or {}
            for block in message.get("content") or []:
                if block.get("type") == "text" and block.get("text"):
                    return block["text"][:160]
                if block.get("type") == "tool_use":
                    return f"tool_use: {block.get('name')}"
            body = request_view(payload)
            messages = body.get("messages") or []
            if messages:
                content = messages[-1].get("content")
                if isinstance(content, str):
                    return content[:160]
            return ""
        if kind == "hook":
            # real hook schema: UserPromptSubmit carries "prompt",
            # Pre/PostToolUse carry "tool_name"
            prompt = payload.get("prompt")
            if isinstance(prompt, str) and prompt:
                return prompt[:160]
            tool_name = payload.get("tool_name")
            if isinstance(tool_name, str) and tool_name:
                return tool_name
            return subkind or ""
        if kind == "mcp":
            return subkind or ""
    except Exception:
        return ""
    return ""


def _input_snippet_from_payload(kind: str, payload: dict | None, runtime: AgentRuntime) -> str:
    """Text of the *first* user message of a round trip's request: for a subagent
    it is the task the parent delegated to it; for service traffic it is the
    initial input. Different from `_snippet_from_payload`, which for round trips
    returns the *response* (or the last message). Skips the `<system-reminder>`
    blocks injected by Claude Code. Best-effort, "" if absent."""
    if not payload or kind != "round_trip":
        return ""
    try:
        body = request_view(payload)
        for message in body.get("messages") or []:
            if message.get("role") != "user":
                continue
            content = message.get("content")
            if isinstance(content, str):
                return content.strip()[:160]
            injected = False
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "text":
                        continue
                    text = (block.get("text") or "").strip()
                    if not text or runtime.is_system_reminder(text):
                        injected = injected or bool(text)
                        continue
                    return runtime.command_snippet(text) or text[:160]
            if injected:
                continue  # a message of injected blocks only (Codex preamble): the prompt follows
            return ""  # first user message found but with no useful text
    except Exception:
        return ""
    return ""


def _tool_uses_from_payload(payload: dict | None, runtime: AgentRuntime) -> list[dict[str, str]]:
    """{name, hint} pairs from the tool_use blocks of a round trip's response."""
    if not payload:
        return []
    try:
        message = (payload.get("response") or {}).get("message") or {}
        out = []
        for block in message.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                name = block.get("name") or "?"
                out.append({"name": name, "hint": runtime.tool_hint(name, block.get("input"))})
        return out
    except Exception:
        return []


# Version of the shape/rules of `build_summary`. Bump it when the derived fields
# change (new field, different snippet/artifact rules): rows with another
# version are rebuilt from the payload, lazily on read or by `agentspy-backfill`.
# NOT bumped for the `advisor` record, on purpose: the key is only there when
# the round trip made an advisor call, so every other summary is byte-identical
# to before, and rebuilding ~1 GB of payloads for a handful of rows was not
# worth it — see ``Store._migrate_advisor_summaries_locked``, a one-shot scan.
SUMMARY_VERSION = 1

# The columns the lists need: an explicit list, never `payload` and never
# `SELECT *` on the list paths. Known residue: on a DB that got the two tier
# columns by ALTER TABLE they sit AFTER `payload` in the record, so reading a
# non-zero tier still walks the payload overflow pages inside SQLite (I/O and
# ~0.3 s on a 600 MB session, no Python memory). A fresh DB has them before.
_LIGHT_COLUMNS = (
    "id", "session_id", "kind", "subkind", "turn_index", "agent_id", "ts_start", "ts_end",
    "ttfb_s", "model", "status", "stop_reason", "input_tokens", "output_tokens",
    "cache_read_tokens", "cache_write_tokens", "cache_write_5m_tokens",
    "cache_write_1h_tokens", "tool_names",
)
_LIGHT_SELECT = (
    "SELECT " + ", ".join(f"e.{c}" for c in _LIGHT_COLUMNS) + ", s.summary AS summary"
    " FROM events e LEFT JOIN event_summaries s ON s.event_id = e.id"
)
# the summed fields of an advisor record (see ``ProviderAdapter.advisor_summary``)
_ADVISOR_SUMS = ("calls", "input_tokens", "cache_read_tokens", "output_tokens")
_STALE = "(s.version IS NULL OR s.version NOT IN (?, ?))"
_STALE_PARAMS = (SUMMARY_VERSION, -SUMMARY_VERSION)


def build_summary(
    kind: str,
    subkind: str | None,
    payload: dict | None,
    runtime: AgentRuntime,
    provider: ProviderAdapter | None = None,
) -> dict[str, Any]:
    """Everything the lists and the rehydration need from a payload, and nothing
    that lives in a column (``session_id``/``turn_index`` change during
    correlation — syn → real merge — and stay columns).

    The ONLY place where these fields are derived: used by ``insert_event`` and
    by the backfill, so a row summarized live and one summarized later agree."""
    if not isinstance(payload, dict):
        payload = None
    summary: dict[str, Any] = {"snippet": _snippet_from_payload(kind, subkind, payload)}
    if kind == "round_trip":
        request = (payload or {}).get("request") or {}
        analysis = request.get("analysis") or {}
        summary["tool_uses"] = _tool_uses_from_payload(payload, runtime)
        summary["input_snippet"] = _input_snippet_from_payload(kind, payload, runtime)
        summary["system_chars"] = analysis.get("system_chars")
        summary["tools_chars"] = (analysis.get("tools") or {}).get("chars")
        summary["messages_chars"] = (analysis.get("messages") or {}).get("chars")
        # Educational inventory of the items that entered the context
        # (identity + size, never the content).
        summary["artifacts"] = runtime.extract_artifacts(request_view(payload))
        # Correlator rehydration: the fingerprint is stored already computed
        # (same inputs as live correlation), null without a user message or native identity.
        system, first_user, session_key, _ = fingerprint_inputs(
            payload or {}, runtime.session_id_header
        )
        identity = runtime.request_identity(payload or {}) or {}
        direct_id = identity.get("session_id")
        summary["fingerprint"] = (
            fingerprint(None, None, direct_id) if direct_id else
            fingerprint(system, first_user, session_key) if first_user is not None else None
        )
        if identity.get("turn_id"):
            summary["turn_id"] = identity["turn_id"]
        if (payload or {}).get("provider") == "openai-responses":
            summary["provider"] = "openai-responses"
            summary["response_id"] = (((payload or {}).get("response") or {}).get("message") or {}).get("id")
        message = ((payload or {}).get("response") or {}).get("message") or {}
        summary["tool_use_ids"] = [
            b["id"]
            for b in message.get("content", []) or []
            if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id")
        ]
        # A server-side advisor call made inside this round trip: its tokens are
        # in no column (those describe the main model's context). The key is
        # there only when there was one, so the summaries of every other round
        # trip are unchanged — see ``_migrate_advisor_summaries_locked``.
        advisor = provider.advisor_summary((payload or {}).get("response")) if provider else None
        if advisor:
            summary["advisor"] = advisor
        # The question of a side question (`/btw`): `input_snippet` is the
        # FIRST user message, here the opening of the whole main conversation.
        # Same rule as the advisor: the key exists only on those round trips,
        # every other summary is unchanged — see ``_migrate_side_calls_locked``.
        body = request_view(payload or {})
        if runtime.is_side_question(body):
            summary["btw_question"] = (runtime.side_question_text(body) or "")[:500]
        # A user interruption, on either side — same rule again, the keys exist
        # only on those round trips (see ``_migrate_interruptions_locked``):
        # ``truncated`` on the round trip whose stream was cut before the end of
        # the message, ``interruption`` on the request that carries the CLI's
        # marker (and the user's new prompt) in its last user message.
        truncated = provider.stream_truncated((payload or {}).get("response")) if provider else None
        if truncated:
            summary["truncated"] = truncated
        interruption = runtime.interruption(body)
        if interruption:
            summary["interruption"] = interruption
    elif kind == "hook":
        if runtime.native_child_sessions and (payload or {}).get("turn_id"):
            summary["turn_id"] = payload["turn_id"]
        if runtime.is_tool_call_hook(subkind):
            summary["tool_hint"] = runtime.tool_hint(
                (payload or {}).get("tool_name"), (payload or {}).get("tool_input")
            )
        # WHOLE prompt, not the snippet: the rehydrated Correlator binds
        # synthetic sessions to the real one by comparing the full text.
        if subkind == runtime.hook_user_prompt and isinstance((payload or {}).get("prompt"), str):
            summary["prompt"] = payload["prompt"]
    return summary


def _summary_row(
    kind: str,
    subkind: str | None,
    payload: dict | None,
    runtime: AgentRuntime,
    provider: ProviderAdapter | None = None,
) -> tuple[int, str | None]:
    """(version, summary JSON) for ``event_summaries``; never raises: an event
    must not be lost, nor a backfill stopped, because its summary failed."""
    try:
        return SUMMARY_VERSION, json.dumps(
            build_summary(kind, subkind, payload, runtime, provider), ensure_ascii=False
        )
    except Exception:
        logger.exception("agentspy: summary failed for a %s event", kind)
        return -SUMMARY_VERSION, None


def count_stale_summaries(db_path: str | Path) -> int:
    """How many events of a DB still lack a current summary. Read-only and
    without the ``Store`` start-up migrations: it is what ``just up`` asks after
    an upgrade, next to a running server. A DB from before the summaries has no
    ``event_summaries`` table at all: every event counts."""
    conn = sqlite3.connect(f"file:{Path(db_path).resolve()}?mode=ro", uri=True)
    try:
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM events e LEFT JOIN event_summaries s ON s.event_id = e.id"
                f" WHERE {_STALE}",
                _STALE_PARAMS,
            ).fetchone()
        except sqlite3.OperationalError:
            row = conn.execute("SELECT COUNT(*) FROM events").fetchone()
        return row[0]
    finally:
        conn.close()


class Store:
    def __init__(
        self,
        db_path: str | Path | None = None,
        runtime: AgentRuntime | None = None,
        provider: ProviderAdapter | None = None,
    ):
        self.runtime = runtime or get_runtime()
        self.provider = provider or get_provider()
        self.db_path = str(db_path) if db_path is not None else default_db_path()
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        with self._lock:
            self._conn.executescript(SCHEMA)
            # lightweight migration for DBs created before the cwd column
            try:
                self._conn.execute("ALTER TABLE sessions ADD COLUMN cwd TEXT")
            except sqlite3.OperationalError:
                pass
            self._migrate_dedup_key_locked()
            self._migrate_cache_tiers_locked()
            # before the labels: the sessions it empties need no relabelling
            self._migrate_compaction_calls_locked()
            # level 1 of user_version, then level 2: in this order
            self._migrate_advisor_summaries_locked()
            # before the labels, like the compaction: no relabelling of the
            # sessions it empties
            self._migrate_side_calls_locked()
            # level 4, after the side calls' level 3
            self._migrate_interruptions_locked()
            self._migrate_overtaken_round_trips_locked()
            self._migrate_service_labels_locked()
            self._migrate_policy_claude_md_locked()
            self._conn.commit()
        # The DB can contain prompts/responses in clear text: we restrict the
        # permissions to the owner only. Best-effort (WAL/SHM may not exist,
        # ":memory:" has no file): an OSError must not prevent startup.
        for suffix in ("", "-wal", "-shm"):
            try:
                os.chmod(self.db_path + suffix, 0o600)
            except OSError:
                pass

    def _migrate_dedup_key_locked(self) -> None:
        """Additive and idempotent migration of the dedup key on existing DBs
        (the lock is already acquired by the caller). Safe for the live DB:

        1. ALTER TABLE for the dedup_key column (guarded by PRAGMA table_info);
        2. backfill of the hash value on rows with dedup_key NULL, computed from
           the ALREADY saved payload (same method as the insert → consistent keys);
        3. the UNIQUE index is additive if no duplicates exist (the normal case,
           verified on the live DB: 0 collisions). Only if byte-identical rows
           emerge (the exact duplication this key must prevent) are their copies
           removed, keeping min(id): it is a loudly logged action, restricted to
           identical rows, not a routine part."""
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(events)").fetchall()}
        if "dedup_key" not in cols:
            self._conn.execute("ALTER TABLE events ADD COLUMN dedup_key TEXT")

        rows = self._conn.execute(
            "SELECT id, session_id, kind, subkind, ts_start, ts_end, payload "
            "FROM events WHERE dedup_key IS NULL"
        ).fetchall()
        for r in rows:
            key = _dedup_key(
                r["session_id"], r["kind"], r["subkind"], r["ts_start"], r["ts_end"], r["payload"]
            )
            self._conn.execute("UPDATE events SET dedup_key=? WHERE id=?", (key, r["id"]))

        dup_keys = [
            row["dedup_key"]
            for row in self._conn.execute(
                "SELECT dedup_key FROM events WHERE dedup_key IS NOT NULL "
                "GROUP BY dedup_key HAVING COUNT(*) > 1"
            ).fetchall()
        ]
        if dup_keys:
            removed = 0
            for key in dup_keys:
                cur = self._conn.execute(
                    "DELETE FROM events WHERE dedup_key=? AND id > "
                    "(SELECT MIN(id) FROM events WHERE dedup_key=?)",
                    (key, key),
                )
                removed += cur.rowcount
            logger.warning(
                "agentspy: dedup migration: removed %d byte-identical rows over %d duplicate keys",
                removed, len(dup_keys),
            )

        self._conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_events_dedup ON events(dedup_key)"
        )

    def _migrate_cache_tiers_locked(self) -> None:
        """Additive migration of the cache_write split by TTL (5m/1h), lock already taken.

        1. ALTER TABLE for the two columns (guarded by PRAGMA table_info);
        2. backfill from the round trips already recorded: the tier has always
           been in the payload (`response.usage.cache_creation`), it simply was
           not promoted to a column, so nothing is invented and no precision is
           lost. Only kind='round_trip' rows (idx_events_kind index) with both
           columns still NULL: idempotent and at negligible cost on later
           startups.

        `json_valid` guards against non-JSON payloads (json_extract on malformed
        text is an error, not a NULL)."""
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(events)").fetchall()}
        for col in ("cache_write_5m_tokens", "cache_write_1h_tokens"):
            if col not in cols:
                self._conn.execute(f"ALTER TABLE events ADD COLUMN {col} INTEGER")

        cur = self._conn.execute(
            "UPDATE events SET"
            " cache_write_5m_tokens ="
            "  json_extract(payload,'$.response.usage.cache_creation.ephemeral_5m_input_tokens'),"
            " cache_write_1h_tokens ="
            "  json_extract(payload,'$.response.usage.cache_creation.ephemeral_1h_input_tokens')"
            " WHERE kind='round_trip'"
            "  AND cache_write_5m_tokens IS NULL AND cache_write_1h_tokens IS NULL"
            "  AND payload IS NOT NULL AND json_valid(payload)"
            "  AND json_extract(payload,'$.response.usage.cache_creation') IS NOT NULL"
        )
        if cur.rowcount:
            logger.info("agentspy: cache tier migration: %d round trips updated", cur.rowcount)

    # A PreCompact with no SessionStart after it (compaction interrupted, or
    # still running when the DB was copied): how long after the hook a round
    # trip can still be its compaction call. Measured calls last 95-170 s.
    _COMPACTION_WINDOW_S = 900

    def _migrate_compaction_calls_locked(self) -> dict[str, int]:
        """Puts the compaction calls already recorded on the main line, lock
        already taken. What ``Correlator.correlate_round_trip`` now does live:
        the call sits on the session it compacts, flagged
        ``subkind='compaction'``; before, its changed `system` sent it to a
        synthetic service child, and where it landed was incidental.

        Same pattern as the other migrations: no schema change, nothing
        invented (the summary instruction has always been in the request),
        idempotent because a handled row has a ``subkind`` and is never a
        candidate again. The candidates are narrowed on light columns, so a
        later start costs next to nothing:

        A. round trips of a synthetic session nested under a parent and still
           carrying a generic title (or ``compaction``: what the labels
           migration calls it) — the recognized service sessions, hundreds of
           round trips, are never opened;
        B. round trips of a real session between a ``PreCompact`` hook and the
           ``SessionStart`` that follows it: the calls that landed there
           through the prompt binding, to be flagged where they are.

        Only those few payloads are then read, one at a time: a substring test
        (``AgentRuntime.compaction_hint``) spares the JSON parsing of the other
        service calls, and the runtime's own recognizer has the last word.

        A moved row takes the parent's turn at that moment (the latest turn the
        parent had reached, which is the PreCompact's own) and a recomputed
        ``dedup_key``: the key includes session and subkind, and a re-ingest of
        the same call through today's correlation must collide with this row,
        not duplicate it. Should the new key already exist — that very
        duplicate — the candidate is the copy and is removed, loudly. The
        summaries are keyed by event id and follow the row. Synthetic sessions
        left without events are deleted.
        """
        counts = {"moved": 0, "flagged": 0, "duplicates": 0, "sessions_removed": 0}
        runtime = self.runtime
        hint = runtime.compaction_hint
        if not hint:
            return counts  # a runtime without a compaction call

        # Candidates on LIGHT columns only. A payload condition here (json_valid,
        # instr) would be evaluated by SQLite on every round trip of the DB
        # before the joins narrow them down — measured on a 950 MB copy: ~10 s at
        # EVERY start, against a few ms this way.
        unflagged = " AND e.kind = 'round_trip' AND e.subkind IS NULL AND e.payload IS NOT NULL"
        candidates = self._conn.execute(
            "SELECT e.id FROM events e JOIN sessions s ON s.id = e.session_id"
            " WHERE s.id LIKE 'syn-%' AND s.parent_session_id IS NOT NULL"
            "  AND (s.title IS NULL OR s.title IN ('service', 'servizio', ?))" + unflagged,
            (COMPACTION_SUBKIND,),
        ).fetchall()
        if runtime.hook_pre_compact:
            candidates += self._conn.execute(
                "SELECT DISTINCT e.id FROM events h JOIN events e ON e.session_id = h.session_id"
                " WHERE h.kind = 'hook' AND h.subkind = ? AND e.ts_start >= h.ts_start"
                "  AND e.ts_start <= COALESCE("
                "   (SELECT MIN(n.ts_start) FROM events n WHERE n.session_id = h.session_id"
                "     AND n.kind = 'hook' AND n.subkind = ? AND n.ts_start > h.ts_start),"
                "   h.ts_start + ?)" + unflagged,
                (runtime.hook_pre_compact, runtime.hook_session_start, self._COMPACTION_WINDOW_S),
            ).fetchall()

        emptied: set[str] = set()
        for event_id in sorted({r["id"] for r in candidates}):
            # one payload at a time: a compaction call carries a whole conversation
            row = self._conn.execute(
                "SELECT e.session_id, e.ts_start, e.ts_end, e.payload, p.id AS parent_id"
                " FROM events e LEFT JOIN sessions s ON s.id = e.session_id"
                " LEFT JOIN sessions p ON p.id = s.parent_session_id AND s.id LIKE 'syn-%'"
                " WHERE e.id = ?",
                (event_id,),
            ).fetchone()
            if hint not in row["payload"]:
                continue  # cheap prefilter: no JSON parsing for the other service calls
            try:
                request_body = (json.loads(row["payload"]).get("request") or {}).get("body")
            except (ValueError, AttributeError):
                continue
            if not runtime.is_compaction(request_body):
                continue  # the hint alone: e.g. a conversation quoting the instruction

            self._attribute_to_main_line_locked(
                event_id, row["session_id"], row["parent_id"], row["ts_start"], row["ts_end"],
                row["payload"], COMPACTION_SUBKIND, counts, emptied,
            )
        counts["sessions_removed"] = self._drop_emptied_synthetic_locked(emptied)

        if counts["duplicates"]:
            logger.warning(
                "agentspy: compaction migration: removed %d compaction calls already present,"
                " byte-identical, on the session they compact", counts["duplicates"],
            )
        if any(counts.values()):
            logger.info(
                "agentspy: compaction migration: %(moved)d calls moved to the main line,"
                " %(flagged)d flagged in place, %(sessions_removed)d empty synthetic"
                " sessions removed", counts,
            )
        return counts

    def _attribute_to_main_line_locked(
        self,
        event_id: int,
        session_id: str,
        parent_id: str | None,
        ts_start: float | None,
        ts_end: float | None,
        payload_text: str,
        subkind: str,
        counts: dict[str, int],
        emptied: set[str],
    ) -> None:
        """Puts ONE recognized call on the main line, lock already taken: the
        part shared by the compaction and side-question migrations.

        ``parent_id`` is the parent of a synthetic session (None for a call
        already on the real session, which is only flagged). A moved row takes
        the parent's turn at that moment (the latest turn the parent had
        reached) and a recomputed ``dedup_key``: the key includes session and
        subkind, and a re-ingest of the same call through today's correlation
        must collide with this row, not duplicate it. Should the new key
        already exist — that very duplicate — the candidate is the copy and is
        removed, loudly. The summaries are keyed by event id and follow the row.
        """
        new_session = parent_id or session_id
        key = _dedup_key(new_session, "round_trip", subkind, ts_start, ts_end, payload_text)
        if self._conn.execute(
            "SELECT 1 FROM events WHERE dedup_key = ? AND id != ?", (key, event_id)
        ).fetchone():
            self._conn.execute("DELETE FROM event_summaries WHERE event_id = ?", (event_id,))
            self._conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
            counts["duplicates"] += 1
        elif new_session == session_id:
            self._conn.execute(
                "UPDATE events SET subkind = ?, dedup_key = ? WHERE id = ?",
                (subkind, key, event_id),
            )
            counts["flagged"] += 1
            return
        else:
            self._conn.execute(
                "UPDATE events SET session_id = ?, subkind = ?, dedup_key = ?,"
                " turn_index = COALESCE("
                "  (SELECT t.turn_index FROM events t WHERE t.session_id = ?"
                "    AND t.ts_start <= ? AND t.turn_index IS NOT NULL"
                "    ORDER BY t.ts_start DESC, t.id DESC LIMIT 1), turn_index)"
                " WHERE id = ?",
                (new_session, subkind, key, new_session, ts_start, event_id),
            )
            # the parent's span covers the call it now owns
            self._conn.execute(
                "UPDATE sessions SET started_at = MIN(COALESCE(started_at, ?), ?),"
                " ended_at = MAX(COALESCE(ended_at, ?), ?) WHERE id = ?",
                (ts_start, ts_start, ts_end, ts_end, new_session),
            )
            counts["moved"] += 1
        emptied.add(session_id)

    def _drop_emptied_synthetic_locked(self, candidates: set[str]) -> int:
        """Deletes the synthetic sessions a migration left with no events (and
        no children); returns how many."""
        removed = 0
        for session_id in candidates:
            cur = self._conn.execute(
                "DELETE FROM sessions WHERE id = ? AND id LIKE 'syn-%'"
                " AND NOT EXISTS (SELECT 1 FROM events WHERE session_id = ?)"
                " AND NOT EXISTS (SELECT 1 FROM sessions c WHERE c.parent_session_id = ?)",
                (session_id, session_id, session_id),
            )
            removed += cur.rowcount
        return removed

    def _migrate_service_labels_locked(self) -> None:
        """Relabels the service sessions already recorded, lock already taken.

        Same pattern as the two migrations above: no schema change, nothing
        invented (the discriminant has always been in the request payload, it
        simply was not read), idempotent because it is restricted to sessions
        still carrying a generic title. Generic means `service` OR `servizio`:
        the label was written in Italian before the UI was translated, and a
        live DB holds both — measured on the 2026-07-28 copy, where all 15
        service sessions are `servizio`. And `suggestions`, the label the
        side calls replaced: it named a session by ANY suggestion marker in
        its history, and such a session held recaps and side questions too. A session whose round
        trips say nothing keeps that title and is re-examined at the next start:
        the cost is proportional to what is left unrecognized, not to the DB.

        Round trips are scanned in chronological order and the first SPECIFIC
        label found wins the session: the marker is not on every round trip, so
        a scan that stopped at the first one would give an order-dependent
        result. A family-only label (``generic_service_labels``) is kept as a
        fallback and the scan goes on — same rule as ``title_weak`` at ingest,
        so a session gets the same name whether it was labelled live or here.
        """
        generic = self.runtime.generic_service_labels
        # iterated lazily, not fetchall(): a payload is tens of KB and the
        # cursor would otherwise hold all the service traffic in memory at once.
        cur = self._conn.execute(
            "SELECT e.session_id, e.payload FROM events e JOIN sessions s ON s.id = e.session_id"
            " WHERE s.title IN ('service', 'servizio', 'suggestions') AND e.kind = 'round_trip'"
            "  AND e.payload IS NOT NULL AND json_valid(e.payload)"
            " ORDER BY e.session_id, e.ts_start"
        )

        labels: dict[str, str] = {}
        for row in cur:
            session_id = row["session_id"]
            if labels.get(session_id) not in (None, *generic):
                continue  # already specific: skip the rest of the session
            try:
                body = (json.loads(row["payload"]).get("request") or {}).get("body")
            except (ValueError, AttributeError):
                continue
            label = self.runtime.service_label(body)
            if label and (session_id not in labels or label not in generic):
                labels[session_id] = label

        for session_id, label in labels.items():
            self._conn.execute("UPDATE sessions SET title=? WHERE id=?", (label, session_id))
        if labels:
            logger.info("agentspy: service labels migration: %d sessions relabelled", len(labels))

    def _migrate_policy_claude_md_locked(self) -> int:
        """Re-summarizes the round trips whose artifacts label an
        organization-managed CLAUDE.md (``/etc/claude-code/CLAUDE.md``) as
        "(project)", lock already taken: the label used to come from the path
        alone, now it comes from the marker's description.

        The candidates are found on the summaries (light data): ONE artifact
        labelled ``CLAUDE.md (project)`` whose own description says
        "organization" — exactly what ``_claude_md_label`` can no longer
        produce. Only those payloads are read, and ``build_summary`` rebuilds
        the row exactly as live ingest would. Idempotent without a
        ``user_version`` level: a fixed row no longer matches, so a later start
        costs one LIKE over ``event_summaries`` (the ``json_each`` only runs on
        the rows it lets through). The test must stay per artifact: a round
        trip that loads both a real project CLAUDE.md and the policy one has
        "CLAUDE.md (project)" and "organization" in the same summary, and the
        whole-summary LIKE of the first version re-summarized those (34 on
        the live DB) at every start.
        """
        candidates = self._conn.execute(
            "SELECT DISTINCT s.event_id AS id"
            " FROM event_summaries s, json_each(s.summary, '$.artifacts') a"
            " WHERE s.version = ? AND s.summary LIKE '%\"CLAUDE.md (project)\"%'"
            "  AND json_extract(a.value, '$.label') = 'CLAUDE.md (project)'"
            "  AND json_extract(a.value, '$.description') LIKE '%organization%'",
            (SUMMARY_VERSION,),
        ).fetchall()
        fixed = 0
        for event_id in [r["id"] for r in candidates]:
            row = self._conn.execute(
                "SELECT kind, subkind, payload FROM events WHERE id = ?", (event_id,)
            ).fetchone()
            if row is None or not row["payload"]:
                continue
            try:
                summary = build_summary(
                    row["kind"], row["subkind"], json.loads(row["payload"]),
                    self.runtime, self.provider,
                )
            except Exception:  # never fatal: the row keeps the summary it has
                logger.exception("agentspy: policy CLAUDE.md migration: event %d skipped", event_id)
                continue
            self._conn.execute(
                "UPDATE event_summaries SET summary = ? WHERE event_id = ?",
                (json.dumps(summary, ensure_ascii=False), event_id),
            )
            fixed += 1
        if fixed:
            logger.info("agentspy: policy CLAUDE.md migration: %d round trips relabelled", fixed)
        return fixed

    # ``PRAGMA user_version`` = level of the one-shot re-summarizations already
    # applied to this DB (monotonic; 0 on a DB that never saw one). Level 1:
    # the advisor record. Level 2: the side questions (`/btw`) alone — the
    # earlier code of this scan. Level 3: all the side calls (`/btw`,
    # suggestion, recap); a DB at level 2 is scanned again for the other two.
    # Level 4: the user interruptions (``truncated`` / ``interruption``).
    _RESUMMARIZED_ADVISOR = 1
    _RESUMMARIZED_SIDE_CALLS = 3
    # Level 4: the two traces of a user interruption (cut stream, marker).
    _RESUMMARIZED_INTERRUPTIONS = 4

    def _migrate_advisor_summaries_locked(self) -> dict[str, int]:
        """Gives the round trips already recorded their ``advisor`` record, lock
        already taken. New captures get it from ``build_summary`` at ingest.

        The clean way to add a summary field is a ``SUMMARY_VERSION`` bump, but
        that makes EVERY summary stale and rebuilds them all from the payloads
        (~1 GB on a live DB), for a field that only a handful of round trips
        have — and no light column tells which: the advisor is a server tool,
        it is in neither ``tool_names`` nor ``subkind``. So the payloads are
        looked at ONCE, and ``PRAGMA user_version`` records that it was done: a
        later start reads no payload (see the older-shape check below).

        One payload at a time, read as BLOB, with a byte-substring test
        (``ProviderAdapter.advisor_hint``) in Python before any JSON parsing —
        never ``instr``/``json_valid`` in the SQL, see the compaction migration.
        The hint alone proves nothing (a conversation ABOUT the advisor quotes
        it): a hit is re-summarized with ``build_summary``, where the provider's
        own recognizer has the last word, so the row is identical to one
        summarized live. Rows without a summary, or with an outdated one, are
        left to the lazy backfill, which builds the record anyway.

        With the level reached, what is left is the records of an OLDER SHAPE
        (the record gained ``snippet`` after the first DBs were backfilled):
        those ARE found on light data — the summaries themselves — so they are
        rebuilt at any start, a few ms when there is none.

        Not covered: a round trip recorded by an older version of the code
        AFTER the level was set (an old collector still running next to a newer
        ``agentspy-backfill``) keeps a summary without the record.
        """
        counts = {"scanned": 0, "hits": 0, "resummarized": 0}
        hint = self.provider.advisor_hint.encode("utf-8")
        if not hint:
            return counts  # a provider without an advisor: nothing to look for
        level = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if level >= self._RESUMMARIZED_ADVISOR:
            candidates = self._conn.execute(
                "SELECT s.event_id AS id FROM event_summaries s"
                " WHERE s.version = ? AND s.summary LIKE '%\"advisor\": {%'"
                "  AND json_type(s.summary, '$.advisor.snippet') IS NULL",
                (SUMMARY_VERSION,),
            ).fetchall()
        else:
            candidates = self._conn.execute(
                "SELECT e.id FROM events e JOIN event_summaries s ON s.event_id = e.id"
                " WHERE e.kind = 'round_trip' AND e.payload IS NOT NULL AND s.version = ?",
                (SUMMARY_VERSION,),
            ).fetchall()
        for event_id in [r["id"] for r in candidates]:
            # one payload at a time: the big sessions carry MBs per round trip
            row = self._conn.execute(
                "SELECT subkind, CAST(payload AS BLOB) AS payload FROM events WHERE id = ?",
                (event_id,),
            ).fetchone()
            counts["scanned"] += 1
            if row is None or not row["payload"] or hint not in row["payload"]:
                continue
            counts["hits"] += 1
            try:
                summary = build_summary(
                    "round_trip", row["subkind"], json.loads(row["payload"]),
                    self.runtime, self.provider,
                )
            except Exception:  # never fatal: the row keeps the summary it has
                logger.exception("agentspy: advisor migration: event %d skipped", event_id)
                continue
            del row
            if summary.get("advisor"):
                self._conn.execute(
                    "UPDATE event_summaries SET summary = ? WHERE event_id = ?",
                    (json.dumps(summary, ensure_ascii=False), event_id),
                )
                counts["resummarized"] += 1
        # max: the level is monotonic, a later one-shot may already be applied
        self._conn.execute(f"PRAGMA user_version = {max(level, self._RESUMMARIZED_ADVISOR)}")
        if counts["scanned"]:
            logger.info(
                "agentspy: advisor migration: %(scanned)d round trips looked at,"
                " %(resummarized)d carry an advisor call (%(hits)d mention it)", counts,
            )
        return counts

    def _migrate_side_calls_locked(self) -> dict[str, int]:
        """Flags the side calls already recorded — side question (`/btw`),
        prompt suggestion, recap — and puts them on the session they read, lock
        already taken. What ``Correlator.correlate_round_trip`` now does live.

        Before, where a side call landed depended on the CLI: from cli 2.1.276
        it sat on the main session as an ordinary round trip (same
        fingerprint), with cli 2.1.219 and earlier in a synthetic child shared
        by all the side calls forked from the same rewritten history (hence a
        fingerprint of its own), labelled `suggestions`, `service` or
        `servizio`. Neither case is told apart by a light column: the first is
        any round trip of a real session, the second hides in a session of the
        CLI's own. So, like the advisor record, the payloads are looked at ONCE
        (level 3 of ``PRAGMA user_version``), one at a time, read as BLOB, with
        a byte-substring test (``AgentRuntime.side_call_hints``) before any
        JSON parsing; ``side_call_kind`` has the last word. A hit is moved (or
        flagged in place) with ``_attribute_to_main_line_locked`` — the
        compaction rules, turn and ``dedup_key`` included — and re-summarized,
        so a `/btw` gets the ``btw_question`` it would get at ingest (for the
        other two the summary is unchanged). Synthetic sessions left empty are
        deleted. Must run AFTER the advisor migration: on a DB at level 0
        reaching level 3 first would skip the advisor's scan.

        Not covered, as for the advisor: a side call recorded by an older
        collector after the level was set stays as it was.
        """
        counts = {"scanned": 0, "moved": 0, "flagged": 0, "duplicates": 0, "sessions_removed": 0}
        counts.update({kind: 0 for kind in SIDE_CALL_SUBKINDS})
        runtime = self.runtime
        hints = [h.encode("utf-8") for h in runtime.side_call_hints if h]
        if not hints:
            return counts  # a runtime without side calls
        level = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if level >= self._RESUMMARIZED_SIDE_CALLS:
            return counts
        candidates = self._conn.execute(
            "SELECT id FROM events WHERE kind = 'round_trip' AND subkind IS NULL"
            " AND payload IS NOT NULL ORDER BY id"
        ).fetchall()
        emptied: set[str] = set()
        for event_id in [r["id"] for r in candidates]:
            # one payload at a time: the big sessions carry MBs per round trip
            blob = self._conn.execute(
                "SELECT CAST(payload AS BLOB) FROM events WHERE id = ?", (event_id,)
            ).fetchone()[0]
            counts["scanned"] += 1
            if not blob or not any(h in blob for h in hints):
                continue
            payload_text = blob.decode("utf-8")
            del blob
            try:
                payload = json.loads(payload_text)
                body = request_view(payload)
            except (ValueError, AttributeError):
                continue
            kind = runtime.side_call_kind(body)
            if kind is None:
                continue  # the hint alone: e.g. the security monitor quoting it
            counts[kind] += 1
            row = self._conn.execute(
                "SELECT e.session_id, e.ts_start, e.ts_end, p.id AS parent_id"
                " FROM events e LEFT JOIN sessions s ON s.id = e.session_id"
                " LEFT JOIN sessions p ON p.id = s.parent_session_id AND s.id LIKE 'syn-%'"
                " WHERE e.id = ?",
                (event_id,),
            ).fetchone()
            self._attribute_to_main_line_locked(
                event_id, row["session_id"], row["parent_id"], row["ts_start"], row["ts_end"],
                payload_text, kind, counts, emptied,
            )
            # a `/btw`'s summary carries the question; a missing or outdated
            # one is left to the lazy backfill, which builds it anyway
            self._conn.execute(
                "UPDATE event_summaries SET summary = ? WHERE event_id = ? AND version = ?",
                (
                    json.dumps(
                        build_summary("round_trip", kind, payload, runtime, self.provider),
                        ensure_ascii=False,
                    ),
                    event_id, SUMMARY_VERSION,
                ),
            )
        counts["sessions_removed"] = self._drop_emptied_synthetic_locked(emptied)
        self._conn.execute(f"PRAGMA user_version = {self._RESUMMARIZED_SIDE_CALLS}")
        if counts["duplicates"]:
            logger.warning(
                "agentspy: side-call migration: removed %d side calls already present,"
                " byte-identical, on the session they read", counts["duplicates"],
            )
        if counts["scanned"]:
            logger.info(
                "agentspy: side-call migration: %(scanned)d round trips looked at,"
                " %(btw)d side questions, %(suggestion)d suggestions, %(recap)d recaps;"
                " %(moved)d moved to the main session, %(flagged)d flagged in place,"
                " %(sessions_removed)d empty synthetic sessions removed", counts,
            )
        return counts

    def _migrate_interruptions_locked(self) -> dict[str, int]:
        """Gives the round trips already recorded the two summary fields of a
        user interruption, lock already taken: ``truncated`` (the stream cut
        before the end of the message) and ``interruption`` (the request that
        carries the CLI's marker). New captures get them from
        ``build_summary`` at ingest.

        Same way as the advisor record: the keys exist only on those round
        trips, so no ``SUMMARY_VERSION`` bump, and the payloads are looked at
        ONCE (level 4 of ``PRAGMA user_version``). The cut streams ARE found on
        light columns (HTTP 200, no stop reason); the marker is not, so every
        round trip with a payload is read as BLOB, one at a time, with a byte
        test (``AgentRuntime.interruption_hint``) before any JSON parsing; the
        recognizers have the last word, and a row is rewritten only if its
        summary gains a key. Rows without a current summary are left to the
        lazy backfill. Must run AFTER the side calls' level 3.

        Not covered, as for the advisor: a round trip recorded by an older
        collector after the level was set keeps its summary as it was.
        """
        counts = {"scanned": 0, "truncated": 0, "interruption": 0}
        hint = self.runtime.interruption_hint.encode("utf-8")
        level = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if level >= self._RESUMMARIZED_INTERRUPTIONS:
            return counts
        candidates = self._conn.execute(
            "SELECT e.id, e.subkind, (e.status = 200 AND e.stop_reason IS NULL) AS cut"
            " FROM events e JOIN event_summaries s ON s.event_id = e.id"
            " WHERE e.kind = 'round_trip' AND e.payload IS NOT NULL AND s.version = ?"
            " ORDER BY e.id",
            (SUMMARY_VERSION,),
        ).fetchall()
        for cand in candidates:
            if not cand["cut"] and not hint:
                continue
            # one payload at a time: the big sessions carry MBs per round trip
            blob = self._conn.execute(
                "SELECT CAST(payload AS BLOB) FROM events WHERE id = ?", (cand["id"],)
            ).fetchone()[0]
            counts["scanned"] += 1
            if not blob or not (cand["cut"] or (hint and hint in blob)):
                continue
            try:
                summary = build_summary(
                    "round_trip", cand["subkind"], json.loads(blob), self.runtime, self.provider
                )
            except Exception:  # never fatal: the row keeps the summary it has
                logger.exception("agentspy: interruption migration: event %d skipped", cand["id"])
                continue
            del blob
            found = [k for k in ("truncated", "interruption") if summary.get(k)]
            if not found:
                continue
            for k in found:
                counts[k] += 1
            self._conn.execute(
                "UPDATE event_summaries SET summary = ? WHERE event_id = ?",
                (json.dumps(summary, ensure_ascii=False), cand["id"]),
            )
        self._conn.execute(
            f"PRAGMA user_version = {max(level, self._RESUMMARIZED_INTERRUPTIONS)}"
        )
        if counts["scanned"]:
            logger.info(
                "agentspy: interruption migration: %(scanned)d round trips looked at,"
                " %(truncated)d cut streams, %(interruption)d interruption markers", counts,
            )
        return counts

    def _migrate_overtaken_round_trips_locked(self) -> int:
        """Gives back to their turn the round trips a prompt overtook, lock
        already taken: what the Correlator now does live (rule 8).

        A round trip is recorded when its stream ENDS. A prompt the user sends
        while it is streaming — which cuts it — has opened the next turn by
        then, so the round trip took the new turn: measured on the live DB
        (2026-10-02), rt 4289 of session 16d74db4, cut 1.5 s after it started
        by the prompt that opened turn 5, read as "round trip 1/2" of turn 5
        next to the very prompt that interrupted it. It answered turn 4.

        Light columns only: a round trip that started before the first
        ``UserPromptSubmit`` of its own turn takes the turn of the latest one
        sent before it started. Idempotent — a fixed row no longer matches —
        so no ``user_version`` level. Skipped by a runtime with native turns
        (they name their own turn) and by one without a prompt hook.
        """
        prompt_hook = self.runtime.hook_user_prompt
        if not prompt_hook or self.runtime.native_child_sessions:
            return 0
        latest_prompt_before = (
            "SELECT h.turn_index FROM events h WHERE h.session_id = events.session_id"
            " AND h.kind = 'hook' AND h.subkind = :hook AND h.turn_index IS NOT NULL"
            " AND h.ts_start <= events.ts_start ORDER BY h.ts_start DESC, h.id DESC LIMIT 1"
        )
        cur = self._conn.execute(
            f"UPDATE events SET turn_index = ({latest_prompt_before})"
            " WHERE kind = 'round_trip' AND turn_index IS NOT NULL AND ts_start IS NOT NULL"
            "  AND ts_start < (SELECT MIN(p.ts_start) FROM events p"
            "   WHERE p.session_id = events.session_id AND p.kind = 'hook'"
            "   AND p.subkind = :hook AND p.turn_index = events.turn_index)"
            f"  AND ({latest_prompt_before}) < turn_index",
            {"hook": prompt_hook},
        )
        if cur.rowcount:
            logger.info(
                "agentspy: %d round trips overtaken by a prompt given back to their turn",
                cur.rowcount,
            )
        return cur.rowcount

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- sessions -----------------------------------------------------

    def upsert_session(
        self,
        id: str,
        *,
        tag: str | None = None,
        title: str | None = None,
        model: str | None = None,
        parent_session_id: str | None = None,
        agent_id: str | None = None,
        started_at: float | None = None,
        ended_at: float | None = None,
        live: bool | None = None,
        cwd: str | None = None,
        title_weak: bool = False,
    ) -> None:
        """``title_weak`` marks the title as a fallback: it fills the field when
        empty, never overwrites a title already set. Service traffic needs it —
        the marker that identifies it is not on every round trip of a session
        (measured: 11 out of 13), so without this the first unrecognizable round
        trip would drag the session back to the generic label."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM sessions WHERE id=?", (id,)).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO sessions (id, tag, title, model, parent_session_id, agent_id,"
                    " started_at, ended_at, live, cwd) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        id, tag, title, model, parent_session_id, agent_id,
                        started_at, ended_at, 1 if live is None else int(live), cwd,
                    ),
                )
            else:
                starts = [v for v in (row["started_at"], started_at) if v is not None]
                ends = [v for v in (row["ended_at"], ended_at) if v is not None]
                new_started = min(starts) if starts else None
                new_ended = max(ends) if ends else None
                # title: a weak one only fills the gap (COALESCE(title, ?)), a
                # strong one wins as usual (COALESCE(?, title)).
                title_sql = "COALESCE(title, ?)" if title_weak else "COALESCE(?, title)"
                self._conn.execute(
                    f"UPDATE sessions SET tag=COALESCE(?, tag), title={title_sql},"
                    " model=COALESCE(?, model), parent_session_id=COALESCE(?, parent_session_id),"
                    " agent_id=COALESCE(?, agent_id), started_at=?, ended_at=?,"
                    " live=COALESCE(?, live), cwd=COALESCE(?, cwd) WHERE id=?",
                    (
                        tag, title, model, parent_session_id, agent_id, new_started, new_ended,
                        None if live is None else int(live), cwd, id,
                    ),
                )
            self._conn.commit()

    def reassign_session(self, old_id: str, new_id: str) -> int:
        """Moves all events of ``old_id`` under ``new_id`` and absorbs the
        session row (used when a synthetic session created by proxy traffic
        alone is identified with a real session via hook). Returns the number of
        reassigned events."""
        with self._lock:
            old = self._conn.execute("SELECT * FROM sessions WHERE id=?", (old_id,)).fetchone()
            cur = self._conn.execute(
                "UPDATE events SET session_id=? WHERE session_id=?", (new_id, old_id)
            )
            moved = cur.rowcount
            # Events that arrived while the session was still synthetic carry
            # the turn_index of THAT state (often 0): without this recompute
            # they would end up in the "pre-prompt" group instead of the turn
            # of the prompt that triggered them. The right turn is the one of
            # the last UserPromptSubmit of the real session preceding the
            # event; if there is none (pre-prompt traffic, or a subagent
            # session without a prompt) the turn_index stays as it was.
            self._conn.execute(
                """
                UPDATE events SET turn_index = COALESCE(
                    (SELECT MAX(h.turn_index) FROM events h
                     WHERE h.session_id = ? AND h.kind = 'hook'
                       AND h.subkind = ?
                       AND h.ts_start <= events.ts_start),
                    turn_index)
                WHERE session_id = ? AND kind = 'round_trip'
                """,
                (new_id, self.runtime.hook_user_prompt, new_id),
            )
            self._conn.execute("DELETE FROM sessions WHERE id=?", (old_id,))
            self._conn.commit()
        if old is not None:
            # merges the old row's metadata (started_at min, ended_at max,
            # tag/model if missing) into the destination session.
            self.upsert_session(
                new_id,
                tag=old["tag"],
                model=old["model"],
                started_at=old["started_at"],
                ended_at=old["ended_at"],
            )
        return moved

    def delete_sessions(self, ids: list[str]) -> list[str]:
        """Deletes the given sessions and ALL their descendants (subagents,
        recursively via parent_session_id), removing the events first and then
        the session rows. Non-existing ids are ignored. Returns the full
        (deduplicated) list of the ids actually deleted."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, parent_session_id FROM sessions"
            ).fetchall()
            children: dict[str | None, list[str]] = {}
            existing: set[str] = set()
            for r in rows:
                existing.add(r["id"])
                children.setdefault(r["parent_session_id"], []).append(r["id"])

            to_delete: list[str] = []
            seen: set[str] = set()

            def collect(sid: str) -> None:
                if sid in seen or sid not in existing:
                    return
                seen.add(sid)
                to_delete.append(sid)
                for c in children.get(sid, []):
                    collect(c)

            for sid in ids:
                collect(sid)

            if not to_delete:
                return []

            placeholders = ",".join("?" for _ in to_delete)
            self._conn.execute(
                "DELETE FROM event_summaries WHERE event_id IN"
                f" (SELECT id FROM events WHERE session_id IN ({placeholders}))",
                to_delete,
            )
            self._conn.execute(
                f"DELETE FROM events WHERE session_id IN ({placeholders})", to_delete
            )
            self._conn.execute(
                f"DELETE FROM sessions WHERE id IN ({placeholders})", to_delete
            )
            self._conn.commit()
        return to_delete

    # -- events ---------------------------------------------------------

    def insert_event(
        self,
        *,
        session_id: str | None,
        kind: str,
        subkind: str | None = None,
        turn_index: int | None = None,
        agent_id: str | None = None,
        ts_start: float | None = None,
        ts_end: float | None = None,
        ttfb_s: float | None = None,
        model: str | None = None,
        status: int | None = None,
        stop_reason: str | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cache_read_tokens: int | None = None,
        cache_write_tokens: int | None = None,
        cache_write_5m_tokens: int | None = None,
        cache_write_1h_tokens: int | None = None,
        tool_names: list[str] | None = None,
        payload: dict | None = None,
    ) -> int:
        tool_names_json = json.dumps(tool_names or [])
        payload_json = json.dumps(payload, ensure_ascii=False) if payload is not None else None
        dedup_key = _dedup_key(session_id, kind, subkind, ts_start, ts_end, payload_json)
        # derived here, from the dict already in hand and outside the lock: the
        # read side will never have to open the payload again
        summary_version, summary_json = _summary_row(
            kind, subkind, payload, self.runtime, self.provider
        )
        with self._lock:
            # INSERT OR IGNORE: a re-ingest/re-seed/replay of the SAME event
            # (identical key) does not create a duplicate that would double the
            # aggregated tokens; the id of the existing row is returned.
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO events (session_id, kind, subkind, turn_index, agent_id,"
                " ts_start, ts_end, ttfb_s, model, status, stop_reason, input_tokens, output_tokens,"
                " cache_read_tokens, cache_write_tokens, cache_write_5m_tokens,"
                " cache_write_1h_tokens, tool_names, payload, dedup_key)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    session_id, kind, subkind, turn_index, agent_id, ts_start, ts_end, ttfb_s,
                    model, status, stop_reason, input_tokens, output_tokens, cache_read_tokens,
                    cache_write_tokens, cache_write_5m_tokens, cache_write_1h_tokens,
                    tool_names_json, payload_json, dedup_key,
                ),
            )
            if cur.rowcount:
                # same transaction as the event: no row without its summary
                self._conn.execute(
                    "INSERT OR REPLACE INTO event_summaries (event_id, version, summary)"
                    " VALUES (?,?,?)",
                    (cur.lastrowid, summary_version, summary_json),
                )
            self._conn.commit()
            if cur.rowcount:
                return cur.lastrowid
            row = self._conn.execute(
                "SELECT id FROM events WHERE dedup_key=?", (dedup_key,)
            ).fetchone()
            return row["id"] if row else cur.lastrowid

    # -- read side --------------------------------------------------------

    def get_sessions(self, only: str | None = None) -> list[dict[str, Any]]:
        """Sessions with their aggregates. ``only`` restricts the result to that
        session, and the aggregation over ``events`` to it and its descendants
        (needed by ``usage_incl_children``): the ingest path broadcasts ONE
        session per event and must not pay a scan of the whole table each time."""
        with self._lock:
            sessions = [
                dict(r)
                for r in self._conn.execute("SELECT * FROM sessions ORDER BY started_at").fetchall()
            ]
            children: dict[str | None, list[str]] = {}
            for s in sessions:
                children.setdefault(s["parent_session_id"], []).append(s["id"])

            def descendants(sid: str) -> list[str]:
                out = []
                for c in children.get(sid, []):
                    out.append(c)
                    out.extend(descendants(c))
                return out

            where, advisor_scope, params = "", "", []
            if only is not None:
                sessions = [s for s in sessions if s["id"] == only]
                params = [only, *descendants(only)]
                where = f" WHERE session_id IN ({','.join('?' for _ in params)})"
                advisor_scope = f" AND e.session_id IN ({','.join('?' for _ in params)})"
            agg_rows = self._conn.execute(
                # turn_index 0 = pre-turn events (SessionStart, service
                # traffic): not a user turn, so it must not be counted.
                "SELECT session_id,"
                " COUNT(DISTINCT CASE WHEN turn_index >= 1 THEN turn_index END) AS turns,"
                " SUM(CASE WHEN kind='round_trip' THEN 1 ELSE 0 END) AS round_trips,"
                " MIN(ts_start) AS min_ts, MAX(COALESCE(ts_end, ts_start)) AS max_ts,"
                " SUM(COALESCE(input_tokens,0)) AS input_tokens,"
                " SUM(COALESCE(output_tokens,0)) AS output_tokens,"
                " SUM(COALESCE(cache_read_tokens,0)) AS cache_read_tokens,"
                " SUM(COALESCE(cache_write_tokens,0)) AS cache_write_tokens,"
                # aggregates by TTL: the remainder (cache_write - 5m - 1h) is
                # the unknown-tier share, derivable downstream with no extra column
                " SUM(COALESCE(cache_write_5m_tokens,0)) AS cache_write_5m_tokens,"
                " SUM(COALESCE(cache_write_1h_tokens,0)) AS cache_write_1h_tokens"
                f" FROM events{where} GROUP BY session_id",
                params,
            ).fetchall()
            # The advisor calls are in no token column (they are not context
            # occupancy): summed apart, per advisor model because each is priced
            # at its own rates. From the summaries, never the payload; the LIKE
            # spares json_extract on the many summaries without the record, and
            # the unary + keeps SQLite on the session index when `only` is set
            # (measured: 3 ms on the biggest session, 10 ms for a 950 MB DB).
            advisor_rows = self._conn.execute(
                "SELECT e.session_id, json_extract(s.summary,'$.advisor.model') AS advisor_model,"
                " SUM(json_extract(s.summary,'$.advisor.calls')) AS calls,"
                " SUM(json_extract(s.summary,'$.advisor.input_tokens')) AS input_tokens,"
                " SUM(json_extract(s.summary,'$.advisor.cache_read_tokens')) AS cache_read_tokens,"
                " SUM(json_extract(s.summary,'$.advisor.output_tokens')) AS output_tokens"
                " FROM events e JOIN event_summaries s ON s.event_id = e.id"
                " WHERE +e.kind = 'round_trip' AND s.summary LIKE '%\"advisor\": {%'"
                + advisor_scope
                # not `model`: in GROUP BY that name is the events column
                + " GROUP BY e.session_id, advisor_model ORDER BY e.session_id, advisor_model",
                params,
            ).fetchall()
        own_agg = {r["session_id"]: dict(r) for r in agg_rows}
        own_advisor: dict[str, list[dict[str, Any]]] = {}
        for r in advisor_rows:
            if r["calls"]:  # the LIKE is a prefilter: a snippet could quote the key
                own_advisor.setdefault(r["session_id"], []).append(
                    {"model": r["advisor_model"], **{k: r[k] or 0 for k in _ADVISOR_SUMS}}
                )

        result = []
        for s in sessions:
            agg = own_agg.get(s["id"], {})
            usage = {
                "input_tokens": agg.get("input_tokens", 0) or 0,
                "output_tokens": agg.get("output_tokens", 0) or 0,
                "cache_read_tokens": agg.get("cache_read_tokens", 0) or 0,
                "cache_write_tokens": agg.get("cache_write_tokens", 0) or 0,
                "cache_write_5m_tokens": agg.get("cache_write_5m_tokens", 0) or 0,
                "cache_write_1h_tokens": agg.get("cache_write_1h_tokens", 0) or 0,
            }
            usage_incl = dict(usage)
            advisor_incl: dict[str | None, dict[str, Any]] = {
                a["model"]: dict(a) for a in own_advisor.get(s["id"], [])
            }
            for child_id in descendants(s["id"]):
                child_agg = own_agg.get(child_id, {})
                for k in usage_incl:
                    usage_incl[k] += child_agg.get(k, 0) or 0
                for a in own_advisor.get(child_id, []):
                    merged = advisor_incl.setdefault(a["model"], {**a, **dict.fromkeys(_ADVISOR_SUMS, 0)})
                    for k in _ADVISOR_SUMS:
                        merged[k] += a[k]
            duration_s = None
            if agg.get("min_ts") is not None and agg.get("max_ts") is not None:
                duration_s = agg["max_ts"] - agg["min_ts"]
            result.append(
                {
                    "id": s["id"],
                    "tag": s["tag"],
                    "title": s["title"],
                    "model": s["model"],
                    "parent_session_id": s["parent_session_id"],
                    "agent_id": s["agent_id"],
                    "started_at": s["started_at"],
                    "ended_at": s["ended_at"],
                    "live": bool(s["live"]),
                    "cwd": s["cwd"],
                    "turns": agg.get("turns") or 0,
                    "round_trips": agg.get("round_trips") or 0,
                    "duration_s": duration_s,
                    "usage": usage,
                    "usage_incl_children": usage_incl,
                    # advisor calls, one entry per advisor model ([] = none):
                    # billed tokens that are NOT in `usage`
                    "advisor": own_advisor.get(s["id"], []),
                    "advisor_incl_children": list(advisor_incl.values()),
                }
            )
        return result

    # -- summaries ---------------------------------------------------------

    def _stale_summary_ids(self, where: str, params: tuple | list) -> list[int]:
        """Ids of the events matching ``where`` (alias ``e``) whose summary is
        missing or was built by another SUMMARY_VERSION. Light columns only."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT e.id FROM events e LEFT JOIN event_summaries s ON s.event_id = e.id"
                f" WHERE ({where}) AND {_STALE} ORDER BY e.id",
                (*params, *_STALE_PARAMS),
            ).fetchall()
        return [r["id"] for r in rows]

    def _summarize_stored(self, ids: list[int], progress=None) -> dict[str, int]:
        """Builds the summary of already stored events from their payload.

        ONE payload in memory at a time, read as BLOB (as ``str`` a single emoji
        widens the whole text to 4 bytes per character), the lock released
        between one event and the next so that the ingest is not starved, commit
        in batches. An unreadable payload is counted and marked with the negative
        version, never fatal. Interrupted half way, it resumes from the rows
        still stale: the version IS the cursor."""
        counts = {"summarized": 0, "failed": 0}
        for n, event_id in enumerate(ids, 1):
            with self._lock:
                row = self._conn.execute(
                    "SELECT kind, subkind, CAST(payload AS BLOB) AS payload FROM events WHERE id=?",
                    (event_id,),
                ).fetchone()
                if row is None:
                    continue
                try:
                    payload = json.loads(row["payload"]) if row["payload"] else None
                except ValueError:
                    version, summary_json = -SUMMARY_VERSION, None
                else:
                    version, summary_json = _summary_row(
                        row["kind"], row["subkind"], payload, self.runtime, self.provider
                    )
                    del payload
                del row
                self._conn.execute(
                    "INSERT OR REPLACE INTO event_summaries (event_id, version, summary)"
                    " VALUES (?,?,?)",
                    (event_id, version, summary_json),
                )
                counts["summarized" if version > 0 else "failed"] += 1
                if n % 50 == 0:
                    self._conn.commit()
            if progress and (n % 50 == 0 or n == len(ids)):
                progress(n, len(ids))
        with self._lock:
            self._conn.commit()
        return counts

    def _ensure_summaries(self, where: str, params: tuple | list) -> None:
        """Lazy backfill in front of every list read: rows recorded before the
        summaries existed (or with an outdated version) are summarized now, once.
        With everything current it costs one light query and reads no payload."""
        ids = self._stale_summary_ids(where, params)
        if not ids:
            return
        counts = self._summarize_stored(ids)
        logger.info(
            "agentspy: summaries built on read: %d events (%d unreadable payloads)",
            len(ids), counts["failed"],
        )

    def backfill_summaries(self, progress=None) -> dict[str, int]:
        """Summarizes every event still without a current summary (the
        ``agentspy-backfill`` command). Re-runnable: a second run finds nothing."""
        ids = self._stale_summary_ids("1=1", ())
        return {"stale": len(ids), **self._summarize_stored(ids, progress)}

    def _event_summary(self, row: sqlite3.Row) -> dict[str, Any]:
        summary = json.loads(row["summary"]) if row["summary"] else {}
        duration_s = None
        if row["ts_end"] is not None and row["ts_start"] is not None:
            duration_s = row["ts_end"] - row["ts_start"]
        return {
            "id": row["id"],
            "kind": row["kind"],
            "subkind": row["subkind"],
            "session_id": row["session_id"],
            "turn_index": row["turn_index"],
            "agent_id": row["agent_id"],
            "ts_start": row["ts_start"],
            "duration_s": duration_s,
            "ttfb_s": row["ttfb_s"],
            "model": row["model"],
            "status": row["status"],
            "stop_reason": row["stop_reason"],
            "usage": {
                "input_tokens": row["input_tokens"],
                "output_tokens": row["output_tokens"],
                "cache_read_tokens": row["cache_read_tokens"],
                "cache_write_tokens": row["cache_write_tokens"],
                "cache_write_5m_tokens": row["cache_write_5m_tokens"],
                "cache_write_1h_tokens": row["cache_write_1h_tokens"],
            },
            "tool_names": json.loads(row["tool_names"]) if row["tool_names"] else [],
            "tool_uses": summary.get("tool_uses") or [],
            "tool_hint": summary.get("tool_hint") or "",
            "snippet": summary.get("snippet") or "",
            "input_snippet": summary.get("input_snippet") or "",
            # None, or the advisor call made inside this round trip (a second
            # model re-reading the whole transcript): in no token column
            "advisor": summary.get("advisor"),
            # None, or the question of a side question (subkind 'btw')
            "btw_question": summary.get("btw_question"),
            # ids of the tool calls in the response, in order: an interruption
            # names the ones whose result was replaced by the rejection
            "tool_use_ids": summary.get("tool_use_ids") or [],
            # None, or what is known of a stream cut before the end of the message
            "truncated": summary.get("truncated"),
            # None, or the interruption marker this request carries (and the
            # prompt the user sent with it)
            "interruption": summary.get("interruption"),
        }

    def response_record(self, response_id: str) -> dict | None:
        """Resolve an incremental request via the indexed summary, then read ONE payload.

        Older databases first backfill their summaries; subsequent lookups never
        search or parse the payloads of unrelated round trips.
        """
        self._ensure_summaries("e.kind='round_trip'", ())
        with self._lock:
            row = self._conn.execute(
                "SELECT e.payload FROM event_summaries s JOIN events e ON e.id=s.event_id "
                "WHERE json_extract(s.summary, '$.provider')='openai-responses' "
                "AND json_extract(s.summary, '$.response_id')=? "
                "ORDER BY s.event_id DESC LIMIT 1", (response_id,),
            ).fetchone()
        return json.loads(row["payload"]) if row else None

    def get_session_events(self, session_id: str) -> list[dict[str, Any]]:
        """Lightweight summaries (without the payload field) ordered by ts_start."""
        self._ensure_summaries("e.session_id=?", (session_id,))
        with self._lock:
            rows = self._conn.execute(
                _LIGHT_SELECT + " WHERE e.session_id=? ORDER BY e.ts_start", (session_id,)
            ).fetchall()
        return [self._event_summary(r) for r in rows]

    def get_event_summary(self, event_id: int) -> dict[str, Any] | None:
        """Lightweight summary of ONE event, same shape as the items of
        ``get_session_events``: what the ingest path broadcasts right after an
        insert, without re-reading the whole session."""
        self._ensure_summaries("e.id=?", (event_id,))
        with self._lock:
            row = self._conn.execute(_LIGHT_SELECT + " WHERE e.id=?", (event_id,)).fetchone()
        return self._event_summary(row) if row is not None else None

    def get_event(self, event_id: int) -> dict[str, Any] | None:
        """Full event row, with payload and tool_names deserialized."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["payload"] = json.loads(d["payload"]) if d["payload"] else None
        d["tool_names"] = json.loads(d["tool_names"]) if d["tool_names"] else []
        # Inventory of the context items for the per-round-trip view.
        request = (d["payload"] or {}).get("request") or {} if isinstance(d["payload"], dict) else {}
        d["artifacts"] = self.runtime.extract_artifacts(request.get("normalized", request.get("body")))
        return d

    def get_artifact_content(self, event_id: int, key: str) -> dict[str, Any] | None:
        """Content of one context artifact of an event (`"{kind}|{path}"` key).

        Read on demand: the inventory carried by events/stats stays light
        (identity + size), the content — potentially an entire file — is only
        materialised when the user asks to read it.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT payload FROM events WHERE id=?", (event_id,)
            ).fetchone()
        if row is None or not row["payload"]:
            return None
        payload = json.loads(row["payload"])
        if not isinstance(payload, dict):
            return None
        request = payload.get("request") or {}
        return self.runtime.extract_artifact_content(request.get("normalized", request.get("body")), key)

    def rehydration_snapshot(self, since_ts: float) -> dict[str, Any]:
        """Minimum data to rehydrate the Correlator at startup: the recently
        active sessions (last activity >= ``since_ts``) and ALL their
        round_trip/hook events, ordered by ts_start, each with its ``summary``
        (fingerprint, tool_use_ids, prompt) — no payload is read.

        Sessions are taken by recency and then their whole set of events (not
        "the events of the last N hours"): a hook outside the window would lose
        ``has_hooks`` and would wrongly re-enable the text heuristic."""
        with self._lock:
            srows = self._conn.execute(
                "SELECT id, tag, agent_id, parent_session_id FROM sessions "
                "WHERE COALESCE(ended_at, started_at, 0) >= ?",
                (since_ts,),
            ).fetchall()
        sessions = [dict(r) for r in srows]
        ids = [s["id"] for s in sessions]
        events: list[dict[str, Any]] = []
        if ids:
            where = (
                f"e.session_id IN ({','.join('?' for _ in ids)})"
                " AND e.kind IN ('round_trip','hook')"
            )
            self._ensure_summaries(where, ids)
            with self._lock:
                erows = self._conn.execute(
                    "SELECT e.session_id, e.kind, e.subkind, e.turn_index, e.ts_start,"
                    " s.summary AS summary"
                    " FROM events e LEFT JOIN event_summaries s ON s.event_id = e.id"
                    f" WHERE {where} ORDER BY e.ts_start",
                    ids,
                ).fetchall()
            events = [dict(r) for r in erows]
        for e in events:
            e["summary"] = json.loads(e["summary"]) if e["summary"] else {}
        return {"sessions": sessions, "events": events}

    def get_session_stats(self, session_id: str) -> list[dict[str, Any]]:
        """Per-round-trip series (turn_index, timing, tokens, char-estimate) for the context-fill."""
        self._ensure_summaries("e.session_id=? AND e.kind='round_trip'", (session_id,))
        with self._lock:
            rows = self._conn.execute(
                _LIGHT_SELECT + " WHERE e.session_id=? AND e.kind='round_trip' ORDER BY e.ts_start",
                (session_id,),
            ).fetchall()
        stats = []
        for row in rows:
            summary = json.loads(row["summary"]) if row["summary"] else {}
            stats.append(
                {
                    "event_id": row["id"],
                    # None, 'compaction' for the call that summarizes the
                    # conversation (a point of the series, but not an ordinary
                    # one), 'btw' / 'suggestion' / 'recap' for a side call (NOT a
                    # point of the series: it reads the main context, its answer
                    # stays out of it)
                    "subkind": row["subkind"],
                    "turn_index": row["turn_index"],
                    "ts_start": row["ts_start"],
                    "ttfb_s": row["ttfb_s"],
                    "duration_s": (row["ts_end"] - row["ts_start"])
                    if (row["ts_end"] is not None and row["ts_start"] is not None)
                    else None,
                    "model": row["model"],
                    # HTTP status: a failed call (4xx/5xx, e.g. 529 overloaded) has
                    # no usage, and the charts must not read that as "0 tokens".
                    "status": row["status"],
                    "input_tokens": row["input_tokens"],
                    "output_tokens": row["output_tokens"],
                    "cache_read_tokens": row["cache_read_tokens"],
                    "cache_write_tokens": row["cache_write_tokens"],
                    "cache_write_5m_tokens": row["cache_write_5m_tokens"],
                    "cache_write_1h_tokens": row["cache_write_1h_tokens"],
                    "system_chars": summary.get("system_chars"),
                    "tools_chars": summary.get("tools_chars"),
                    "messages_chars": summary.get("messages_chars"),
                    # Educational inventory of the items that entered the context,
                    # derived from the body when the event was summarized.
                    "artifacts": summary.get("artifacts") or [],
                    # None, or the advisor call made inside this round trip: its
                    # tokens are NOT in the columns above (the main model's context)
                    "advisor": summary.get("advisor"),
                    # None, or the question of a side question (subkind 'btw')
                    "btw_question": summary.get("btw_question"),
                    # None, or the stream was cut before the end of the message:
                    # what it read is real, its partial answer was thrown away
                    "truncated": summary.get("truncated"),
                    # None, or the request carries the CLI's interruption marker
                    "interruption": summary.get("interruption"),
                }
            )
        return stats
