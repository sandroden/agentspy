import json
import sqlite3
import stat

from agentspy_server.store import Store


def test_db_file_permissions_are_owner_only(tmp_path):
    """The DB can hold prompts/responses in the clear: it must be created 0600."""
    db_path = tmp_path / "perms.db"
    store = Store(db_path)
    store.upsert_session("s1", started_at=1.0)
    mode = stat.S_IMODE(db_path.stat().st_mode)
    assert mode == 0o600
    store.close()


def test_insert_and_get_event(tmp_path):
    store = Store(tmp_path / "test.db")
    store.upsert_session("s1", tag="demo", model="claude-x", started_at=100.0, ended_at=105.0, live=True)
    event_id = store.insert_event(
        session_id="s1",
        kind="round_trip",
        turn_index=0,
        ts_start=100.0,
        ts_end=102.0,
        ttfb_s=0.5,
        model="claude-x",
        status=200,
        stop_reason="end_turn",
        input_tokens=10,
        output_tokens=5,
        cache_read_tokens=0,
        cache_write_tokens=0,
        tool_names=["Bash"],
        payload={
            "request": {"body": {}},
            "response": {"message": {"content": [{"type": "text", "text": "hello"}]}},
        },
    )
    assert isinstance(event_id, int)

    events = store.get_session_events("s1")
    assert len(events) == 1
    assert events[0]["id"] == event_id
    assert "payload" not in events[0]
    assert events[0]["snippet"] == "hello"
    assert events[0]["usage"]["input_tokens"] == 10
    assert events[0]["tool_names"] == ["Bash"]

    full = store.get_event(event_id)
    assert full["payload"]["response"]["message"]["content"][0]["text"] == "hello"
    assert full["tool_names"] == ["Bash"]

    assert store.get_event(event_id + 1) is None
    store.close()


def test_sessions_aggregate_with_children(tmp_path):
    store = Store(tmp_path / "test2.db")
    store.upsert_session("parent", started_at=0.0, ended_at=10.0, live=True)
    store.upsert_session(
        "child", parent_session_id="parent", agent_id="explorer", started_at=2.0, ended_at=8.0, live=True
    )

    store.insert_event(
        session_id="parent",
        kind="round_trip",
        turn_index=0,
        ts_start=0.0,
        ts_end=1.0,
        input_tokens=100,
        output_tokens=50,
        cache_read_tokens=0,
        cache_write_tokens=0,
    )
    store.insert_event(
        session_id="child",
        kind="round_trip",
        turn_index=0,
        ts_start=3.0,
        ts_end=4.0,
        input_tokens=20,
        output_tokens=10,
        cache_read_tokens=0,
        cache_write_tokens=0,
    )

    sessions = store.get_sessions()
    by_id = {s["id"]: s for s in sessions}

    assert by_id["parent"]["usage"]["input_tokens"] == 100
    assert by_id["parent"]["usage_incl_children"]["input_tokens"] == 120
    assert by_id["parent"]["usage_incl_children"]["output_tokens"] == 60
    assert by_id["child"]["usage"]["input_tokens"] == 20
    assert by_id["child"]["usage_incl_children"]["input_tokens"] == 20
    assert by_id["child"]["parent_session_id"] == "parent"

    # `only` = the same item, alone: the ingest path broadcasts one session
    # per event without aggregating the whole events table
    store.upsert_session("other", started_at=0.0, ended_at=1.0, live=True)
    store.insert_event(session_id="other", kind="round_trip", ts_start=0.5, input_tokens=7)
    assert store.get_sessions("parent") == [by_id["parent"]]
    assert store.get_sessions("child") == [by_id["child"]]
    assert store.get_sessions("missing") == []
    store.close()


def test_event_summary_matches_the_session_listing(tmp_path):
    store = Store(tmp_path / "summary.db")
    store.upsert_session("s1", started_at=0.0, ended_at=5.0, live=True)
    ids = [
        store.insert_event(
            session_id="s1",
            kind="hook",
            subkind="UserPromptSubmit",
            turn_index=1,
            ts_start=1.0,
            ts_end=1.0,
            payload={"hook_event_name": "UserPromptSubmit", "prompt": "hello"},
        ),
        store.insert_event(
            session_id="s1",
            kind="round_trip",
            turn_index=1,
            ts_start=2.0,
            ts_end=3.5,
            model="claude-x",
            input_tokens=10,
            tool_names=["Read"],
            payload={
                "request": {"body": {"messages": [{"role": "user", "content": "hello"}]}},
                "response": {
                    "message": {
                        "content": [
                            {"type": "tool_use", "id": "toolu_1", "name": "Read",
                             "input": {"file_path": "/tmp/a.txt"}}
                        ]
                    }
                },
            },
        ),
    ]
    listing = {e["id"]: e for e in store.get_session_events("s1")}
    for event_id in ids:
        assert store.get_event_summary(event_id) == listing[event_id]
    assert store.get_event_summary(999_999) is None
    store.close()


def test_upsert_session_merges_started_ended(tmp_path):
    store = Store(tmp_path / "test3.db")
    store.upsert_session("s1", started_at=10.0, ended_at=10.0, live=True)
    store.upsert_session("s1", started_at=5.0, ended_at=20.0, live=True)
    sessions = {s["id"]: s for s in store.get_sessions()}
    assert sessions["s1"]["started_at"] == 5.0
    assert sessions["s1"]["ended_at"] == 20.0
    store.close()


def test_session_stats(tmp_path):
    store = Store(tmp_path / "test4.db")
    store.upsert_session("s1", started_at=0.0, live=True)
    store.insert_event(
        session_id="s1",
        kind="round_trip",
        turn_index=0,
        ts_start=0.0,
        ts_end=1.0,
        ttfb_s=0.2,
        input_tokens=10,
        output_tokens=4,
        cache_read_tokens=0,
        cache_write_tokens=0,
        payload={
            "request": {
                "body": {},
                "analysis": {"system_chars": 100, "tools": {"chars": 200}, "messages": {"chars": 30}},
            },
            "response": {},
        },
    )
    stats = store.get_session_stats("s1")
    assert len(stats) == 1
    assert stats[0]["system_chars"] == 100
    assert stats[0]["tools_chars"] == 200
    assert stats[0]["messages_chars"] == 30
    assert stats[0]["status"] is None
    store.close()


def test_session_stats_carry_the_http_status(tmp_path):
    """A failed call (529 overloaded) has no usage: the status is what lets the
    charts tell it from a round trip with an empty context."""
    store = Store(tmp_path / "test4b.db")
    store.upsert_session("s1", started_at=0.0, live=True)
    store.insert_event(
        session_id="s1", kind="round_trip", turn_index=0, ts_start=0.0, ts_end=1.0,
        status=200, input_tokens=10, output_tokens=4, payload={"request": {}, "response": {}},
    )
    store.insert_event(
        session_id="s1", kind="round_trip", turn_index=1, ts_start=2.0, ts_end=3.0,
        status=529, payload={"request": {}, "response": {}},
    )
    stats = store.get_session_stats("s1")
    assert [s["status"] for s in stats] == [200, 529]
    assert stats[1]["input_tokens"] is None
    store.close()


def test_round_trip_subkind_reaches_the_lists_without_the_payload(tmp_path):
    """`subkind` is unused by ordinary round trips (None); the compaction call
    carries 'compaction'. It is a light column: the event list and the stats
    expose it, and no list path opens a payload to do so."""
    store = Store(tmp_path / "test4c.db")
    store.upsert_session("s1", started_at=0.0, live=True)
    payload = {"request": {"body": {"messages": [{"role": "user", "content": "hi"}]}}, "response": {}}
    store.insert_event(
        session_id="s1", kind="round_trip", turn_index=1, ts_start=0.0, ts_end=1.0,
        status=200, input_tokens=10, payload=payload,
    )
    compaction_id = store.insert_event(
        session_id="s1", kind="round_trip", subkind="compaction", turn_index=1,
        ts_start=2.0, ts_end=3.0, status=200, input_tokens=90, payload=payload,
    )

    statements: list[str] = []
    store._conn.set_trace_callback(statements.append)
    events = store.get_session_events("s1")
    stats = store.get_session_stats("s1")
    store._conn.set_trace_callback(None)

    assert [e["subkind"] for e in events] == [None, "compaction"]
    assert [s["subkind"] for s in stats] == [None, "compaction"]
    assert store.get_event_summary(compaction_id)["subkind"] == "compaction"
    assert all("payload" not in sql.lower() for sql in statements)
    # same shape of summary as any other round trip: no SUMMARY_VERSION bump
    assert events[0].keys() == events[1].keys()
    # the session still counts it as one of its round trips
    assert store.get_sessions("s1")[0]["round_trips"] == 2
    store.close()


def test_delete_sessions_cascade(tmp_path):
    store = Store(tmp_path / "del1.db")
    store.upsert_session("parent", started_at=0.0, live=True)
    store.upsert_session("child", parent_session_id="parent", started_at=1.0, live=True)
    store.upsert_session("grandchild", parent_session_id="child", started_at=2.0, live=True)
    store.upsert_session("other", started_at=0.0, live=True)

    store.insert_event(session_id="parent", kind="round_trip", ts_start=0.0)
    store.insert_event(session_id="child", kind="hook", subkind="PreToolUse", ts_start=1.0)
    store.insert_event(session_id="grandchild", kind="round_trip", ts_start=2.0)
    store.insert_event(session_id="other", kind="round_trip", ts_start=0.0)

    deleted = store.delete_sessions(["parent"])
    assert set(deleted) == {"parent", "child", "grandchild"}

    ids = {s["id"] for s in store.get_sessions()}
    assert ids == {"other"}
    # events of deleted sessions disappear
    assert store.get_session_events("parent") == []
    assert store.get_session_events("child") == []
    assert store.get_session_events("grandchild") == []
    assert len(store.get_session_events("other")) == 1
    store.close()


def test_delete_sessions_ignores_unknown_and_dedups(tmp_path):
    store = Store(tmp_path / "del2.db")
    store.upsert_session("a", started_at=0.0, live=True)
    store.upsert_session("b", parent_session_id="a", started_at=1.0, live=True)

    # unknown id ignored; parent + child listed explicitly do not produce
    # duplicates.
    deleted = store.delete_sessions(["a", "b", "nope"])
    assert sorted(deleted) == ["a", "b"]
    assert deleted.count("b") == 1

    assert store.get_sessions() == []
    assert store.delete_sessions(["nope"]) == []
    store.close()


def test_reassign_session(tmp_path):
    from agentspy_server.store import Store

    store = Store(str(tmp_path / "t.db"))
    store.upsert_session("syn-abc", tag="run-X", started_at=100.0, ended_at=110.0)
    store.upsert_session("real-1", started_at=105.0, ended_at=120.0)
    e1 = store.insert_event(session_id="syn-abc", kind="round_trip", ts_start=101.0,
                            input_tokens=10, output_tokens=5)
    e2 = store.insert_event(session_id="real-1", kind="hook", subkind="PreToolUse", ts_start=106.0)

    moved = store.reassign_session("syn-abc", "real-1")
    assert moved == 1

    sessions = store.get_sessions()
    ids = [s["id"] for s in sessions]
    assert "syn-abc" not in ids and "real-1" in ids
    real = next(s for s in sessions if s["id"] == "real-1")
    # merged metadata: minimum started_at, inherited tag
    assert real["started_at"] == 100.0
    assert real["tag"] == "run-X"

    events = store.get_session_events("real-1")
    assert {e["id"] for e in events} == {e1, e2}
    store.close()


def test_tool_hints_in_summary(tmp_path):
    from agentspy_server.store import Store

    store = Store(str(tmp_path / "t.db"))
    store.upsert_session("s1", started_at=1.0, cwd="/home/x/project")
    rt = store.insert_event(
        session_id="s1", kind="round_trip", ts_start=2.0,
        payload={"response": {"message": {"content": [
            {"type": "tool_use", "name": "Read", "input": {"file_path": "/home/x/project/src/a.py"}},
            {"type": "tool_use", "name": "Bash", "input": {"command": "ls  -la\n | head"}},
        ]}}},
    )
    hook = store.insert_event(
        session_id="s1", kind="hook", subkind="PreToolUse", ts_start=3.0,
        payload={"tool_name": "WebFetch", "tool_input": {"url": "https://example.com/x"}},
    )
    events = {e["id"]: e for e in store.get_session_events("s1")}
    assert events[rt]["tool_uses"] == [
        {"name": "Read", "hint": "/home/x/project/src/a.py"},
        {"name": "Bash", "hint": "ls -la | head"},  # normalized to a single line
    ]
    assert events[hook]["tool_hint"] == "https://example.com/x"
    # the session cwd is exposed (the UI needs it to relativize paths)
    assert store.get_sessions()[0]["cwd"] == "/home/x/project"
    store.close()


def test_command_snippet_in_input_snippet(tmp_path):
    """A user message expanding a slash-command / skill yields a clean snippet
    `/name args`, not the wrapper XML nor the injected SKILL.md."""
    from agentspy_server.store import Store

    store = Store(str(tmp_path / "t.db"))
    store.upsert_session("s1", started_at=1.0)
    injected = (
        "<command-message>okf:okf</command-message>\n"
        "<command-name>/okf:okf</command-name>\n"
        "<command-args>produce .okf</command-args>\n"
        "Base directory for this skill: /x\n\n" + "# skill body\n" * 200
    )
    rt = store.insert_event(
        session_id="s1", kind="round_trip", ts_start=2.0,
        payload={"request": {"body": {"messages": [
            {"role": "user", "content": [{"type": "text", "text": injected}]},
        ]}}, "response": {"message": {"content": []}}},
    )
    events = {e["id"]: e for e in store.get_session_events("s1")}
    assert events[rt]["input_snippet"] == "/okf:okf produce .okf"
    store.close()


def test_duplicate_event_is_ignored(tmp_path):
    """Re-ingesting the SAME event (identical dedup key) creates no second row
    and does not double the tokens; it returns the id of the existing row."""
    store = Store(tmp_path / "dedup.db")
    store.upsert_session("s1", started_at=1.0)
    kwargs = dict(
        session_id="s1", kind="round_trip", subkind=None, turn_index=1,
        ts_start=100.0, ts_end=101.0, input_tokens=10, output_tokens=5,
        payload={"request": {"body": {}}, "response": {"message": {"content": []}}},
    )
    id1 = store.insert_event(**kwargs)
    id2 = store.insert_event(**kwargs)
    assert id1 == id2
    events = store.get_session_events("s1")
    assert len(events) == 1
    # tokens not doubled
    assert store.get_sessions()[0]["usage"]["input_tokens"] == 10
    store.close()


def test_nearby_distinct_events_both_saved(tmp_path):
    """Two distinct but close events (same session/kind/ts, different payload —
    e.g. two PreToolUse in the same ms) must NOT collapse."""
    store = Store(tmp_path / "dedup2.db")
    store.upsert_session("s1", started_at=1.0)
    a = store.insert_event(
        session_id="s1", kind="hook", subkind="PreToolUse", ts_start=100.0, ts_end=100.0,
        payload={"tool_name": "Bash", "tool_use_id": "toolu_a"},
    )
    b = store.insert_event(
        session_id="s1", kind="hook", subkind="PreToolUse", ts_start=100.0, ts_end=100.0,
        payload={"tool_name": "Read", "tool_use_id": "toolu_b"},
    )
    assert a != b
    assert len(store.get_session_events("s1")) == 2
    store.close()


# events schema BEFORE the dedup_key column (to test the migration)
_OLD_EVENTS_SCHEMA = """
CREATE TABLE events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT, kind TEXT, subkind TEXT, turn_index INTEGER, agent_id TEXT,
    ts_start REAL, ts_end REAL, ttfb_s REAL, model TEXT, status INTEGER,
    stop_reason TEXT, input_tokens INTEGER, output_tokens INTEGER,
    cache_read_tokens INTEGER, cache_write_tokens INTEGER, tool_names TEXT, payload TEXT
);
CREATE TABLE sessions (id TEXT PRIMARY KEY, tag TEXT, title TEXT, model TEXT,
    parent_session_id TEXT, agent_id TEXT, started_at REAL, ended_at REAL,
    live INTEGER, cwd TEXT);
"""


def test_dedup_migration_on_existing_db_backfills_and_removes_duplicates(tmp_path):
    """Additive and idempotent migration on a DB with the old schema (without
    dedup_key) that already holds a byte-identical duplicate row: the column is
    added, backfilled, the duplicate removed and the UNIQUE index created; a
    re-insert of the same event is then ignored."""
    db_path = tmp_path / "old.db"
    raw = sqlite3.connect(db_path)
    raw.executescript(_OLD_EVENTS_SCHEMA)
    raw.execute("INSERT INTO sessions (id, started_at, live) VALUES ('s1', 1.0, 1)")
    # the payload must be serialized the way insert_event would write it
    # (json.dumps with default spacing): in reality every row goes through it,
    # so the backfilled key matches that of a future re-insert.
    payload = json.dumps(
        {"request": {"body": {}}, "response": {"message": {"content": []}}}, ensure_ascii=False
    )
    # two byte-identical rows (the duplication the key must prevent)
    for _ in range(2):
        raw.execute(
            "INSERT INTO events (session_id, kind, subkind, turn_index, ts_start, ts_end,"
            " input_tokens, payload) VALUES ('s1','round_trip',NULL,1,100.0,101.0,10,?)",
            (payload,),
        )
    # one distinct row
    raw.execute(
        "INSERT INTO events (session_id, kind, subkind, ts_start, ts_end, payload)"
        " VALUES ('s1','hook','SessionStart',50.0,50.0,NULL)"
    )
    raw.commit()
    raw.close()

    store = Store(db_path)  # opens and migrates
    events = store.get_session_events("s1")
    # the byte-identical duplicate was removed: 2 rows (1 round_trip + 1 hook)
    assert len(events) == 2
    kinds = sorted(e["kind"] for e in events)
    assert kinds == ["hook", "round_trip"]
    # every row has a dedup_key and the UNIQUE index exists
    with store._lock:
        null_keys = store._conn.execute(
            "SELECT COUNT(*) FROM events WHERE dedup_key IS NULL"
        ).fetchone()[0]
        idx = store._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_events_dedup'"
        ).fetchone()
    assert null_keys == 0
    assert idx is not None

    # re-insert of the same round_trip: ignored, no token doubling
    store.insert_event(
        session_id="s1", kind="round_trip", turn_index=1, ts_start=100.0, ts_end=101.0,
        input_tokens=10,
        payload={"request": {"body": {}}, "response": {"message": {"content": []}}},
    )
    assert len(store.get_session_events("s1")) == 2
    store.close()


def test_reassign_session_recomputes_turns_from_prompts(tmp_path):
    """Events merged in from a synthetic session inherit the turn of the
    UserPromptSubmit of the real session preceding them; the truly pre-prompt
    ones stay at 0."""
    store = Store(str(tmp_path / "t.db"))
    store.upsert_session("real", started_at=1.0)
    store.upsert_session("syn-x", started_at=1.0)
    # service round trip BEFORE any prompt
    store.insert_event(session_id="syn-x", kind="round_trip", turn_index=0, ts_start=5.0)
    store.insert_event(
        session_id="real", kind="hook", subkind="UserPromptSubmit", turn_index=1, ts_start=10.0
    )
    # round trip of turn 1, arrived while the session was still synthetic
    store.insert_event(session_id="syn-x", kind="round_trip", turn_index=0, ts_start=11.0)
    store.insert_event(
        session_id="real", kind="hook", subkind="UserPromptSubmit", turn_index=2, ts_start=20.0
    )
    store.insert_event(session_id="syn-x", kind="round_trip", turn_index=0, ts_start=21.0)

    store.reassign_session("syn-x", "real")

    turns = {
        e["ts_start"]: e["turn_index"]
        for e in store.get_session_events("real")
        if e["kind"] == "round_trip"
    }
    assert turns == {5.0: 0, 11.0: 1, 21.0: 2}
    store.close()


def test_cache_tier_migration_backfills_split_from_payload(tmp_path):
    """On a DB with the old schema (without the TTL columns) opening it adds
    cache_write_5m/1h_tokens and backfills them from the payload already
    stored: the tier was always in response.usage.cache_creation, it was only
    promoted to a column. Whoever does not expose cache_creation stays NULL
    (unknown tier, different from 0)."""
    db_path = tmp_path / "old_tiers.db"
    raw = sqlite3.connect(db_path)
    raw.executescript(_OLD_EVENTS_SCHEMA)
    raw.execute("INSERT INTO sessions (id, started_at, live) VALUES ('s1', 1.0, 1)")
    with_tier = json.dumps(
        {
            "request": {"body": {}},
            "response": {
                "message": {"content": []},
                "usage": {
                    "cache_creation_input_tokens": 8415,
                    "cache_creation": {
                        "ephemeral_5m_input_tokens": 0,
                        "ephemeral_1h_input_tokens": 8415,
                    },
                },
            },
        },
        ensure_ascii=False,
    )
    without_tier = json.dumps(
        {"request": {"body": {}}, "response": {"message": {"content": []}, "usage": {}}},
        ensure_ascii=False,
    )
    raw.execute(
        "INSERT INTO events (session_id, kind, turn_index, ts_start, ts_end,"
        " cache_write_tokens, payload) VALUES ('s1','round_trip',1,100.0,101.0,8415,?)",
        (with_tier,),
    )
    raw.execute(
        "INSERT INTO events (session_id, kind, turn_index, ts_start, ts_end,"
        " cache_write_tokens, payload) VALUES ('s1','round_trip',2,200.0,201.0,120,?)",
        (without_tier,),
    )
    raw.commit()
    raw.close()

    store = Store(db_path)  # opens and migrates
    events = store.get_session_events("s1")
    first, second = (e["usage"] for e in events)
    assert (first["cache_write_5m_tokens"], first["cache_write_1h_tokens"]) == (0, 8415)
    assert (second["cache_write_5m_tokens"], second["cache_write_1h_tokens"]) == (None, None)

    # session aggregate: sum per tier, the remainder stays implicit
    session = next(s for s in store.get_sessions() if s["id"] == "s1")
    assert session["usage"]["cache_write_tokens"] == 8535
    assert session["usage"]["cache_write_1h_tokens"] == 8415
    assert session["usage"]["cache_write_5m_tokens"] == 0
    store.close()


# -- event summaries ---------------------------------------------------------

_RT_PAYLOAD = {
    "request": {
        "headers": {"x-claude-code-session-id": "s1"},
        "analysis": {"system_chars": 11, "tools": {"chars": 22}, "messages": {"chars": 33}},
        "body": {"system": "sys", "messages": [{"role": "user", "content": "do it 🙂"}]},
    },
    "response": {
        "message": {
            "content": [
                {"type": "tool_use", "id": "toolu_9", "name": "Read",
                 "input": {"file_path": "/tmp/a.txt"}}
            ]
        }
    },
}


def _summarized_store(path):
    store = Store(path)
    store.upsert_session("s1", started_at=0.0, ended_at=9.0, live=True)
    store.insert_event(
        session_id="s1", kind="hook", subkind="UserPromptSubmit", turn_index=1,
        ts_start=1.0, ts_end=1.0,
        payload={"hook_event_name": "UserPromptSubmit", "prompt": "p" * 500},
    )
    store.insert_event(
        session_id="s1", kind="hook", subkind="PreToolUse", turn_index=1, ts_start=2.0,
        ts_end=2.0, payload={"tool_name": "Read", "tool_input": {"file_path": "/tmp/a.txt"}},
    )
    store.insert_event(
        session_id="s1", kind="round_trip", turn_index=1, ts_start=3.0, ts_end=4.0,
        input_tokens=5, tool_names=["Read"], payload=_RT_PAYLOAD,
    )
    store.insert_event(session_id="s1", kind="mcp", subkind="srv:tools/call", ts_start=5.0)
    return store


def _summaries(store):
    return {
        r["event_id"]: (r["version"], r["summary"])
        for r in store._conn.execute("SELECT * FROM event_summaries").fetchall()
    }


def test_summary_is_written_at_insert(tmp_path):
    import json

    from agentspy_server.store import SUMMARY_VERSION

    store = _summarized_store(tmp_path / "sum1.db")
    rows = _summaries(store)
    assert len(rows) == 4
    assert {version for version, _ in rows.values()} == {SUMMARY_VERSION}
    by_kind = {}
    for e in store.get_session_events("s1"):
        by_kind.setdefault(e["subkind"] or e["kind"], json.loads(rows[e["id"]][1]))
    # the WHOLE prompt (the rehydrated Correlator compares the full text)
    assert by_kind["UserPromptSubmit"]["prompt"] == "p" * 500
    assert by_kind["PreToolUse"]["tool_hint"]
    rt = by_kind["round_trip"]
    assert rt["tool_use_ids"] == ["toolu_9"]
    assert rt["fingerprint"]
    assert (rt["system_chars"], rt["tools_chars"], rt["messages_chars"]) == (11, 22, 33)
    assert rt["tool_uses"][0]["name"] == "Read"
    assert "artifacts" in rt
    store.close()


def test_backfill_rebuilds_the_same_summaries_and_is_idempotent(tmp_path):
    store = _summarized_store(tmp_path / "sum2.db")
    written_at_insert = _summaries(store)
    events, stats = store.get_session_events("s1"), store.get_session_stats("s1")
    snapshot = store.rehydration_snapshot(0.0)

    # a DB recorded before the summaries existed
    store._conn.execute("DELETE FROM event_summaries")
    store._conn.commit()
    counts = store.backfill_summaries()
    assert counts == {"stale": 4, "summarized": 4, "failed": 0}
    assert _summaries(store) == written_at_insert
    assert store.backfill_summaries() == {"stale": 0, "summarized": 0, "failed": 0}

    # ...and the lazy path, in front of the reads, gives the same answers
    store._conn.execute("DELETE FROM event_summaries")
    store._conn.commit()
    assert store.get_session_events("s1") == events
    store._conn.execute("DELETE FROM event_summaries")
    store._conn.commit()
    assert store.get_session_stats("s1") == stats
    store._conn.execute("DELETE FROM event_summaries")
    store._conn.commit()
    assert store.rehydration_snapshot(0.0) == snapshot
    store.close()


def test_backfill_marks_unreadable_payloads_and_outdated_versions(tmp_path):
    from agentspy_server.store import SUMMARY_VERSION

    store = _summarized_store(tmp_path / "sum3.db")
    store._conn.execute(
        "INSERT INTO events (session_id, kind, ts_start, payload) VALUES ('s1','round_trip',6.0,'{oops')"
    )
    outdated = store._conn.execute("SELECT MIN(event_id) FROM event_summaries").fetchone()[0]
    store._conn.execute(
        "UPDATE event_summaries SET version=?, summary='{}' WHERE event_id=?",
        (SUMMARY_VERSION - 1, outdated),
    )
    store._conn.commit()

    assert store.backfill_summaries() == {"stale": 2, "summarized": 1, "failed": 1}
    versions = [v for v, _ in _summaries(store).values()]
    assert versions.count(-SUMMARY_VERSION) == 1
    # marked, not retried at every read; and the listing survives it
    assert store.backfill_summaries()["stale"] == 0
    events = store.get_session_events("s1")
    assert len(events) == 5
    assert events[0]["snippet"] == "p" * 160  # the outdated one was rebuilt
    assert events[-1]["snippet"] == ""
    store.close()


def test_list_reads_never_touch_the_payload(tmp_path):
    """JSON equality is not enough: what must hold is that the list paths and
    the rehydration do not READ the payload. `SELECT *` reads it without naming
    it, so it is refused too."""
    store = _summarized_store(tmp_path / "sum4.db")
    event_id = store.get_session_events("s1")[0]["id"]

    statements: list[str] = []
    store._conn.set_trace_callback(statements.append)
    store.get_session_events("s1")
    store.get_session_stats("s1")
    store.get_event_summary(event_id)
    store.rehydration_snapshot(0.0)
    store.get_sessions("s1")
    store._conn.set_trace_callback(None)

    assert len(statements) >= 9
    for sql in statements:
        assert "payload" not in sql.lower(), sql
        assert "*" not in sql.replace("SELECT * FROM sessions", ""), sql
    store.close()


def test_delete_sessions_removes_the_summaries(tmp_path):
    store = _summarized_store(tmp_path / "sum5.db")
    assert len(_summaries(store)) == 4
    store.delete_sessions(["s1"])
    assert _summaries(store) == {}
    store.close()


def test_count_stale_summaries_and_the_check_command(tmp_path, capsys):
    import sqlite3

    from agentspy_server.backfill import main
    from agentspy_server.store import count_stale_summaries

    db = tmp_path / "sum6.db"
    _summarized_store(db).close()
    assert count_stale_summaries(db) == 0
    assert main(["--db", str(db), "--check"]) == 0
    assert capsys.readouterr().out == ""  # nothing to do: silent

    # a DB recorded by a version without summaries: not even the table
    conn = sqlite3.connect(db)
    conn.execute("DROP TABLE event_summaries")
    conn.commit()
    conn.close()
    assert count_stale_summaries(db) == 4
    assert main(["--db", str(db), "--check"]) == 0
    out = capsys.readouterr().out
    assert "4 events" in out
    assert f"uv run agentspy-backfill --db {db}" in out
    # --check does not write
    assert count_stale_summaries(db) == 4

    assert main(["--db", str(db), "-q"]) == 0
    assert count_stale_summaries(db) == 0


# -- compaction calls: backfill of the history --------------------------------

_COMPACT_PROMPT = (
    "CRITICAL: Respond with TEXT ONLY. Do NOT call any tools.\n\n"
    "Your task is to create a detailed summary of the conversation so far, …"
)


def _compaction_payload(last_text="tool output", *, instruction_last=True):
    """A compaction request as recorded; with ``instruction_last=False`` the
    instruction is only quoted in an OLDER message (not a compaction)."""
    messages = [
        {"role": "user", "content": "first prompt"},
        {"role": "assistant", "content": "…"},
        {
            "role": "user",
            "content": [{"type": "text", "text": last_text}, {"type": "text", "text": _COMPACT_PROMPT}],
        },
    ]
    if not instruction_last:
        messages += [{"role": "assistant", "content": "…"}, {"role": "user", "content": "and now?"}]
    return {"request": {"body": {"system": "sys", "messages": messages}}, "response": {}}


def _hook(store, session_id, name, turn, ts):
    store.insert_event(
        session_id=session_id, kind="hook", subkind=name, turn_index=turn, ts_start=ts, ts_end=ts,
        payload={"session_id": session_id, "hook_event_name": name},
    )


def _event_row(store, event_id):
    return store._conn.execute(
        "SELECT session_id, subkind, turn_index, dedup_key, payload, ts_start, ts_end"
        " FROM events WHERE id=?", (event_id,),
    ).fetchone()


def _rerun_compaction_migration(store):
    with store._lock:
        counts = store._migrate_compaction_calls_locked()
        store._conn.commit()
    return counts


def test_compaction_migration_moves_the_call_to_the_main_line(tmp_path):
    """As recorded before the rule: the call alone in a synthetic `servizio`
    child. After the migration it is a round trip of the parent, in the turn
    the parent was in, with its summary; the emptied child is gone."""
    from agentspy_server.store import _dedup_key

    path = tmp_path / "compact1.db"
    store = Store(path)
    store.upsert_session("real-1", started_at=1.0, ended_at=50.0)
    store.upsert_session("syn-aaa", title="servizio", parent_session_id="real-1", started_at=12.0)
    _hook(store, "real-1", "UserPromptSubmit", 2, 5.0)
    _hook(store, "real-1", "UserPromptSubmit", 3, 10.0)
    _hook(store, "real-1", "PreCompact", 3, 11.0)
    _hook(store, "real-1", "UserPromptSubmit", 4, 40.0)
    event_id = store.insert_event(
        session_id="syn-aaa", kind="round_trip", turn_index=0, ts_start=12.0, ts_end=20.0,
        status=200, input_tokens=90, payload=_compaction_payload(),
    )
    store.close()

    store = Store(path)  # the migration runs at startup
    row = _event_row(store, event_id)
    assert (row["session_id"], row["subkind"], row["turn_index"]) == ("real-1", "compaction", 3)
    assert row["dedup_key"] == _dedup_key(
        "real-1", "round_trip", "compaction", row["ts_start"], row["ts_end"], row["payload"]
    )
    assert [s["id"] for s in store.get_sessions()] == ["real-1"]
    moved = next(e for e in store.get_session_events("real-1") if e["id"] == event_id)
    assert moved["usage"]["input_tokens"] == 90
    assert [s["subkind"] for s in store.get_session_stats("real-1")] == ["compaction"]

    # idempotent: nothing is a candidate any more
    assert not any(_rerun_compaction_migration(store).values())
    store.close()


def test_compaction_migration_flags_the_calls_already_on_the_real_session(tmp_path):
    """A /compact lands on the real session through the prompt binding: a
    rejected attempt and its retry, between PreCompact and SessionStart. They
    are flagged where they are; the round trips around them are not."""
    path = tmp_path / "compact2.db"
    store = Store(path)
    store.upsert_session("real-1", started_at=1.0)
    _hook(store, "real-1", "UserPromptSubmit", 17, 5.0)
    before = store.insert_event(
        session_id="real-1", kind="round_trip", turn_index=17, ts_start=6.0, ts_end=7.0,
        payload=_compaction_payload(instruction_last=False),
    )
    _hook(store, "real-1", "PreCompact", 17, 10.0)
    failed = store.insert_event(
        session_id="real-1", kind="round_trip", turn_index=17, ts_start=11.0, ts_end=12.0,
        status=400, payload=_compaction_payload("one more question"),
    )
    retry = store.insert_event(
        session_id="real-1", kind="round_trip", turn_index=17, ts_start=12.5, ts_end=20.0,
        status=200, payload=_compaction_payload("one more question"),
    )
    _hook(store, "real-1", "SessionStart", 17, 21.0)
    after = store.insert_event(
        session_id="real-1", kind="round_trip", turn_index=17, ts_start=22.0, ts_end=23.0,
        payload=_compaction_payload(),  # outside the window: never a candidate
    )
    store.close()

    store = Store(path)
    assert [_event_row(store, i)["subkind"] for i in (before, failed, retry, after)] == [
        None, "compaction", "compaction", None,
    ]
    assert _event_row(store, retry)["turn_index"] == 17
    assert not any(_rerun_compaction_migration(store).values())
    store.close()


def test_compaction_migration_leaves_everything_else_alone(tmp_path):
    """The hint in the payload is only a prefilter: a conversation quoting the
    instruction is not a compaction; a recognized service session is never
    opened; a synthetic session that still has events survives the move."""
    path = tmp_path / "compact3.db"
    store = Store(path)
    store.upsert_session("real-1", started_at=1.0)
    _hook(store, "real-1", "SessionStart", 0, 1.0)
    store.upsert_session("syn-quote", title="service", parent_session_id="real-1")
    quoting = store.insert_event(
        session_id="syn-quote", kind="round_trip", turn_index=0, ts_start=2.0, ts_end=3.0,
        payload=_compaction_payload(instruction_last=False),
    )
    store.upsert_session("syn-sugg", title="suggestions", parent_session_id="real-1")
    labelled = store.insert_event(
        session_id="syn-sugg", kind="round_trip", turn_index=0, ts_start=4.0, ts_end=5.0,
        payload=_compaction_payload(),
    )
    store.upsert_session("syn-orphan", title="service")  # no parent to move it to
    orphan = store.insert_event(
        session_id="syn-orphan", kind="round_trip", turn_index=0, ts_start=6.0, ts_end=7.0,
        payload=_compaction_payload(),
    )
    store.upsert_session("syn-mixed", title="service", parent_session_id="real-1")
    mixed_call = store.insert_event(
        session_id="syn-mixed", kind="round_trip", turn_index=0, ts_start=8.0, ts_end=9.0,
        payload=_compaction_payload(),
    )
    store.insert_event(
        session_id="syn-mixed", kind="round_trip", turn_index=0, ts_start=9.5, ts_end=9.9,
        payload={"request": {"body": {"messages": [{"role": "user", "content": "hi"}]}}, "response": {}},
    )
    broken = store.insert_event(
        session_id="syn-quote", kind="round_trip", turn_index=0, ts_start=10.0, ts_end=11.0,
        payload=None,
    )
    store._conn.execute(
        "UPDATE events SET payload=? WHERE id=?", ("{not json: " + _COMPACT_PROMPT, broken)
    )
    store._conn.commit()
    store.close()

    store = Store(path)
    assert _event_row(store, quoting)["session_id"] == "syn-quote"
    assert _event_row(store, quoting)["subkind"] is None
    assert _event_row(store, labelled)["session_id"] == "syn-sugg"
    assert _event_row(store, orphan)["session_id"] == "syn-orphan"
    assert _event_row(store, broken)["subkind"] is None
    # turn 0: the parent had not opened a turn yet
    row = _event_row(store, mixed_call)
    assert (row["session_id"], row["subkind"], row["turn_index"]) == ("real-1", "compaction", 0)
    ids = {s["id"] for s in store.get_sessions()}
    assert ids == {"real-1", "syn-quote", "syn-sugg", "syn-orphan", "syn-mixed"}
    store.close()


def test_compaction_migration_drops_a_copy_already_on_the_main_line(tmp_path):
    """The recomputed dedup key is the one a re-ingest through today's
    correlation would produce: if that row already exists, the synthetic one is
    its byte-identical copy and must not be counted twice."""
    path = tmp_path / "compact4.db"
    store = Store(path)
    store.upsert_session("real-1", started_at=1.0)
    store.upsert_session("syn-aaa", title="service", parent_session_id="real-1")
    payload = _compaction_payload()
    kept = store.insert_event(
        session_id="real-1", kind="round_trip", subkind="compaction", turn_index=3,
        ts_start=12.0, ts_end=20.0, input_tokens=90, payload=payload,
    )
    copy = store.insert_event(
        session_id="syn-aaa", kind="round_trip", turn_index=0,
        ts_start=12.0, ts_end=20.0, input_tokens=90, payload=payload,
    )
    assert copy != kept
    store.close()

    store = Store(path)
    assert _event_row(store, copy) is None
    assert store._conn.execute(
        "SELECT COUNT(*) FROM event_summaries WHERE event_id=?", (copy,)
    ).fetchone()[0] == 0
    assert [s["id"] for s in store.get_sessions()] == ["real-1"]
    assert store.get_sessions("real-1")[0]["usage"]["input_tokens"] == 90
    store.close()


def test_compaction_migration_is_skipped_by_a_runtime_without_the_notion(tmp_path):
    from agentspy_server.runtimes.opencode import OpencodeRuntime

    path = tmp_path / "compact5.db"
    store = Store(path)
    store.upsert_session("real-1", started_at=1.0)
    store.upsert_session("syn-aaa", title="service", parent_session_id="real-1")
    event_id = store.insert_event(
        session_id="syn-aaa", kind="round_trip", ts_start=12.0, ts_end=20.0,
        payload=_compaction_payload(),
    )
    store.close()

    store = Store(path, runtime=OpencodeRuntime())
    assert _event_row(store, event_id)["session_id"] == "syn-aaa"
    store.close()


# -- side questions (/btw) ---------------------------------------------------------

_BTW_REMINDER = (
    "<system-reminder>This is a side question from the user. You must answer this question"
    " directly in a single response. … You have NO tools available …</system-reminder>"
)


def _btw_payload(question="what changed?", *, last=True, system="sys"):
    """A side question as recorded (cli 2.1.282 shape); with ``last=False`` the
    reminder is only in the HISTORY, the main line goes on (not a side question)."""
    messages = [
        {"role": "user", "content": "first prompt"},
        {"role": "assistant", "content": "…"},
        {"role": "user", "content": [
            {"type": "text", "text": _BTW_REMINDER},
            {"type": "text", "text": question},
            {"type": "text", "text": "Never consult the advisor tool."},
        ]},
    ]
    if not last:
        messages += [{"role": "assistant", "content": "answer"}, {"role": "user", "content": "go on"}]
    return {"request": {"body": {"system": system, "messages": messages}}, "response": {}}


def test_side_question_reaches_the_lists_with_its_question(tmp_path):
    """`btw_question` is derived at ingest, from the payload; the other round
    trips' summaries do not gain the key."""
    store = Store(tmp_path / "btw.db")
    store.upsert_session("real-1", started_at=1.0)
    main = store.insert_event(
        session_id="real-1", kind="round_trip", turn_index=1, ts_start=1.0, ts_end=2.0,
        payload=_btw_payload(last=False),
    )
    btw = store.insert_event(
        session_id="real-1", kind="round_trip", subkind="btw", turn_index=1, ts_start=3.0,
        ts_end=4.0, payload=_btw_payload("did the fix land?"),
    )
    events = {e["id"]: e for e in store.get_session_events("real-1")}
    assert events[btw]["btw_question"] == "did the fix land?"
    assert events[main]["btw_question"] is None
    assert [s["subkind"] for s in store.get_session_stats("real-1")] == [None, "btw"]
    assert "btw_question" not in json.loads(_summaries(store)[main][1])
    store.close()


def _automatic_payload(prompt, *, system="sys"):
    """A suggestion or a recap as recorded by cli 2.1.219: the instruction as
    the plain-string last user message."""
    return {"request": {"body": {"system": system, "messages": [
        {"role": "user", "content": "first prompt"},
        {"role": "assistant", "content": "…"},
        {"role": "user", "content": prompt},
    ]}}, "response": {}}


_SUGGESTION = "[SUGGESTION MODE: Suggest what the user might naturally type next into Claude Code.]"
_RECAP = "The user stepped away and is coming back. Recap in under 40 words…"


def test_side_call_migration_puts_the_calls_on_the_main_session(tmp_path):
    """The shapes measured on the live DB: cli 2.1.219 side calls in a
    synthetic child of their own, or in one shared by side questions,
    suggestions and recaps (a failed attempt and its retry among them); a cli
    2.1.282 one already on the main session, unflagged. Moved or flagged, with
    the question in the `/btw` summary; the emptied children are deleted, a
    child holding something else survives."""
    from agentspy_server.store import _dedup_key

    path = tmp_path / "btw-mig.db"
    store = Store(path)
    store.upsert_session("real-1", started_at=1.0, ended_at=50.0)
    _hook(store, "real-1", "UserPromptSubmit", 14, 5.0)
    main = store.insert_event(
        session_id="real-1", kind="round_trip", turn_index=14, ts_start=6.0, ts_end=7.0,
        payload=_btw_payload(last=False),
    )
    store.upsert_session("syn-alone", title="service", parent_session_id="real-1")
    alone = store.insert_event(
        session_id="syn-alone", kind="round_trip", turn_index=1, ts_start=8.0, ts_end=9.0,
        payload=_btw_payload("first?", system="rewritten"),
    )
    _hook(store, "real-1", "UserPromptSubmit", 15, 10.0)
    store.upsert_session("syn-shared", title="suggestions", parent_session_id="real-1")
    suggestion = store.insert_event(
        session_id="syn-shared", kind="round_trip", turn_index=1, ts_start=11.0, ts_end=12.0,
        payload=_automatic_payload(_SUGGESTION, system="rewritten"),
    )
    store.upsert_session("syn-other", title="service", parent_session_id="real-1")
    recap = store.insert_event(
        session_id="syn-other", kind="round_trip", turn_index=1, ts_start=12.0, ts_end=12.5,
        payload=_automatic_payload(_RECAP, system="rewritten"),
    )
    # the main line's next round trip after a recap: the instruction is in
    # the HISTORY only — not a side call, and it keeps the child alive
    unrelated = store.insert_event(
        session_id="syn-other", kind="round_trip", turn_index=2, ts_start=12.6, ts_end=12.9,
        payload={"request": {"body": {"system": "rewritten", "messages": [
            {"role": "user", "content": _RECAP}, {"role": "assistant", "content": "…"},
            {"role": "user", "content": "go on"}]}}, "response": {}},
    )
    failed = store.insert_event(
        session_id="syn-shared", kind="round_trip", turn_index=3, ts_start=13.0, ts_end=13.5,
        status=400, payload=_btw_payload("second?", system="rewritten"),
    )
    retry = store.insert_event(
        session_id="syn-shared", kind="round_trip", turn_index=3, ts_start=14.0, ts_end=20.0,
        status=200, payload=_btw_payload("second?", system="rewritten"),
    )
    in_place = store.insert_event(
        session_id="real-1", kind="round_trip", turn_index=15, ts_start=30.0, ts_end=31.0,
        payload=_btw_payload("third?"),
    )
    store._conn.execute("PRAGMA user_version = 1")  # as left by the previous code
    store._conn.commit()
    store.close()

    store = Store(path)  # the migration runs at startup
    ids = (main, alone, suggestion, recap, unrelated, failed, retry, in_place)
    rows = {i: _event_row(store, i) for i in ids}
    assert [(rows[i]["session_id"], rows[i]["subkind"], rows[i]["turn_index"]) for i in ids] == [
        ("real-1", None, 14),
        ("real-1", "btw", 14),
        ("real-1", "suggestion", 15),
        ("real-1", "recap", 15),
        ("syn-other", None, 2),
        ("real-1", "btw", 15),
        ("real-1", "btw", 15),
        ("real-1", "btw", 15),
    ]
    row = rows[retry]
    assert row["dedup_key"] == _dedup_key(
        "real-1", "round_trip", "btw", row["ts_start"], row["ts_end"], row["payload"]
    )
    assert {s["id"] for s in store.get_sessions()} == {"real-1", "syn-other"}
    questions = {e["id"]: e["btw_question"] for e in store.get_session_events("real-1")
                 if e["kind"] == "round_trip"}
    assert questions == {main: None, alone: "first?", suggestion: None, recap: None,
                         failed: "second?", retry: "second?", in_place: "third?"}
    assert store._conn.execute("PRAGMA user_version").fetchone()[0] == 4  # the interruption scan (level 4) runs right after

    # later starts: the level is set, no payload is read again
    statements: list[str] = []
    store._conn.set_trace_callback(statements.append)
    with store._lock:
        counts = store._migrate_side_calls_locked()
    store._conn.set_trace_callback(None)
    assert not any(counts.values())
    assert not any("payload" in sql.lower() for sql in statements)
    store.close()


def test_side_call_migration_rescans_a_db_left_at_the_btw_level(tmp_path):
    """Level 2 was the scan of this branch for `/btw` alone: a DB left there
    is scanned again, the side questions already flagged are not candidates."""
    path = tmp_path / "level2.db"
    store = Store(path)
    store.upsert_session("real-1", started_at=1.0)
    btw = store.insert_event(
        session_id="real-1", kind="round_trip", subkind="btw", turn_index=1, ts_start=2.0,
        ts_end=3.0, payload=_btw_payload(),
    )
    suggestion = store.insert_event(
        session_id="real-1", kind="round_trip", turn_index=1, ts_start=4.0, ts_end=5.0,
        payload=_automatic_payload(_SUGGESTION),
    )
    store._conn.execute("PRAGMA user_version = 2")
    store._conn.commit()
    store.close()

    store = Store(path)
    assert _event_row(store, btw)["subkind"] == "btw"
    assert _event_row(store, suggestion)["subkind"] == "suggestion"
    assert [s["subkind"] for s in store.get_session_stats("real-1")] == ["btw", "suggestion"]
    store.close()


def test_side_question_migration_is_skipped_by_a_runtime_without_the_notion(tmp_path):
    from agentspy_server.runtimes.opencode import OpencodeRuntime

    path = tmp_path / "btw-oc.db"
    store = Store(path)
    store.upsert_session("real-1", started_at=1.0)
    store.upsert_session("syn-aaa", title="service", parent_session_id="real-1")
    event_id = store.insert_event(
        session_id="syn-aaa", kind="round_trip", ts_start=12.0, ts_end=20.0,
        payload=_btw_payload(),
    )
    store._conn.execute("PRAGMA user_version = 1")
    store._conn.commit()
    store.close()

    store = Store(path, runtime=OpencodeRuntime())
    assert _event_row(store, event_id)["session_id"] == "syn-aaa"
    assert _event_row(store, event_id)["subkind"] is None
    store.close()


# -- advisor record --------------------------------------------------------------


def _advisor_payload(*, iteration=True):
    """A round trip whose response ran the server-side advisor. Without the
    iteration it only MENTIONS it (a tool result quoting the usage JSON)."""
    iterations = [{"type": "message", "input_tokens": 2, "output_tokens": 26}]
    if iteration:
        iterations += [
            {"type": "advisor_message", "model": "claude-opus-5", "input_tokens": 97763,
             "cache_read_input_tokens": 0, "output_tokens": 3926},
            {"type": "message", "input_tokens": 2, "output_tokens": 2278},
        ]
    return {
        "request": {"body": {"messages": [{"role": "user", "content": [
            {"type": "text", "text": "go"},
            {"type": "tool_result", "tool_use_id": "t1", "content": {"type": "advisor_message"}},
        ]}]}},
        "response": {
            "message": {"content": [
                {"type": "server_tool_use", "id": "srv1", "name": "advisor", "input": {}},
                {"type": "advisor_tool_result", "tool_use_id": "srv1",
                 "content": {"type": "advisor_redacted_result", "encrypted_content": "Evs"}},
                {"type": "text", "text": "done"},
            ]},
            "usage": {"input_tokens": 2, "output_tokens": 2304, "iterations": iterations},
        },
    }


_ADVISOR_RECORD = {
    "model": "claude-opus-5", "calls": 1, "input_tokens": 97763,
    "cache_read_tokens": 0, "output_tokens": 3926, "result": "redacted", "snippet": "",
}


def test_advisor_record_reaches_the_lists_at_ingest(tmp_path):
    store = Store(tmp_path / "adv1.db")
    store.upsert_session("s1", started_at=1.0)
    with_advisor = store.insert_event(
        session_id="s1", kind="round_trip", turn_index=1, ts_start=1.0, ts_end=2.0,
        output_tokens=2304, payload=_advisor_payload(),
    )
    store.insert_event(
        session_id="s1", kind="round_trip", turn_index=1, ts_start=3.0, ts_end=4.0,
        payload=_advisor_payload(iteration=False),
    )

    assert [e["advisor"] for e in store.get_session_events("s1")] == [_ADVISOR_RECORD, None]
    stats = store.get_session_stats("s1")
    assert [s["advisor"] for s in stats] == [_ADVISOR_RECORD, None]
    # the columns keep describing the main model: the advisor is NOT folded in
    assert stats[0]["output_tokens"] == 2304
    assert store.get_event_summary(with_advisor)["advisor"] == _ADVISOR_RECORD
    # the key is there only when there was a call: other summaries are unchanged
    assert ["advisor" in json.loads(s) for _, s in _summaries(store).values()] == [True, False]
    store.close()


def _forget_the_advisor(path):
    """Brings a DB back to what an older version of the code left: summaries
    without the record, user_version 0."""
    conn = sqlite3.connect(path)
    for event_id, summary in conn.execute("SELECT event_id, summary FROM event_summaries").fetchall():
        data = json.loads(summary)
        data.pop("advisor", None)
        conn.execute(
            "UPDATE event_summaries SET summary = ? WHERE event_id = ?",
            (json.dumps(data, ensure_ascii=False), event_id),
        )
    conn.execute("PRAGMA user_version = 0")
    conn.commit()
    conn.close()


def test_advisor_migration_backfills_once(tmp_path):
    path = tmp_path / "adv2.db"
    store = Store(path)
    store.upsert_session("s1", started_at=1.0)
    store.insert_event(
        session_id="s1", kind="round_trip", turn_index=1, ts_start=1.0, ts_end=2.0,
        payload=_advisor_payload(),
    )
    # the hint is in the payload, the iteration is not: the recognizer decides
    store.insert_event(
        session_id="s1", kind="round_trip", turn_index=1, ts_start=3.0, ts_end=4.0,
        payload=_advisor_payload(iteration=False),
    )
    live = _summaries(store)
    store.close()
    _forget_the_advisor(path)

    store = Store(path)  # the migration runs at startup
    assert [s["advisor"] for s in store.get_session_stats("s1")] == [_ADVISOR_RECORD, None]
    assert _summaries(store) == live  # identical to the rows summarized live
    # level 3 then 4: the side-call and interruption scans, right after, raise it
    assert store._conn.execute("PRAGMA user_version").fetchone()[0] == 4
    store.close()

    # later starts: the level is set, no payload is read again
    _forget_the_advisor(path)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()
    store = Store(path)
    assert [s["advisor"] for s in store.get_session_stats("s1")] == [None, None]
    statements: list[str] = []
    store._conn.set_trace_callback(statements.append)
    with store._lock:
        counts = store._migrate_advisor_summaries_locked()
    store._conn.set_trace_callback(None)
    assert counts == {"scanned": 0, "hits": 0, "resummarized": 0}
    assert not any("payload" in sql.lower() for sql in statements)  # summaries only
    store.close()


def test_advisor_migration_rebuilds_the_records_of_an_older_shape(tmp_path):
    """A DB backfilled before the record had `snippet`: those records are found
    on the summaries (no payload scan) and rebuilt, whatever the level says."""
    path = tmp_path / "adv2b.db"
    store = Store(path)
    store.upsert_session("s1", started_at=1.0)
    store.insert_event(
        session_id="s1", kind="round_trip", ts_start=1.0, ts_end=2.0, payload=_advisor_payload(),
    )
    store.insert_event(
        session_id="s1", kind="round_trip", ts_start=3.0, ts_end=4.0,
        payload=_advisor_payload(iteration=False),
    )
    live = _summaries(store)
    store.close()

    conn = sqlite3.connect(path)
    for event_id, summary in conn.execute("SELECT event_id, summary FROM event_summaries").fetchall():
        data = json.loads(summary)
        if "advisor" in data:
            del data["advisor"]["snippet"]
            conn.execute(
                "UPDATE event_summaries SET summary = ? WHERE event_id = ?",
                (json.dumps(data, ensure_ascii=False), event_id),
            )
    conn.commit()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
    conn.close()

    store = Store(path)
    assert _summaries(store) == live
    with store._lock:
        assert store._migrate_advisor_summaries_locked()["scanned"] == 0  # nothing left
    store.close()


def test_advisor_migration_is_skipped_by_a_provider_without_the_notion(tmp_path):
    from agentspy_server.providers.anthropic import AnthropicAdapter

    class NoAdvisor(AnthropicAdapter):
        advisor_hint = ""

    path = tmp_path / "adv3.db"
    store = Store(path)
    store.upsert_session("s1", started_at=1.0)
    store.insert_event(
        session_id="s1", kind="round_trip", ts_start=1.0, ts_end=2.0, payload=_advisor_payload(),
    )
    store.close()
    _forget_the_advisor(path)

    store = Store(path, provider=NoAdvisor())
    statements: list[str] = []
    store._conn.execute("PRAGMA user_version = 0")
    store._conn.set_trace_callback(statements.append)
    with store._lock:
        assert store._migrate_advisor_summaries_locked()["scanned"] == 0
    store._conn.set_trace_callback(None)
    assert not any("payload" in sql.lower() for sql in statements)
    assert store.get_session_stats("s1")[0]["advisor"] is None
    store.close()


def test_sessions_sum_the_advisor_apart_from_the_usage(tmp_path):
    """The advisor's tokens are billed but are not context: they never enter
    `usage`, and are summed per advisor model (each priced at its own rates)."""
    store = Store(tmp_path / "adv4.db")
    store.upsert_session("parent", started_at=1.0)
    store.upsert_session("child", started_at=2.0, parent_session_id="parent")
    store.upsert_session("plain", started_at=3.0)
    for session_id, ts in (("parent", 1.0), ("parent", 2.0), ("child", 3.0)):
        store.insert_event(
            session_id=session_id, kind="round_trip", ts_start=ts, ts_end=ts + 0.5,
            input_tokens=2, output_tokens=2304, payload=_advisor_payload(),
        )
    other = _advisor_payload()
    other["response"]["usage"]["iterations"][1]["model"] = "claude-opus-4-8"
    store.insert_event(
        session_id="child", kind="round_trip", ts_start=4.0, ts_end=4.5, payload=other,
    )
    store.insert_event(
        session_id="plain", kind="round_trip", ts_start=5.0, ts_end=5.5, input_tokens=7,
        payload=_advisor_payload(iteration=False),
    )

    def totals(model, calls):
        return {"model": model, "calls": calls, "input_tokens": 97763 * calls,
                "cache_read_tokens": 0, "output_tokens": 3926 * calls}

    sessions = {s["id"]: s for s in store.get_sessions()}
    assert sessions["parent"]["advisor"] == [totals("claude-opus-5", 2)]
    assert sessions["parent"]["usage"]["output_tokens"] == 2 * 2304  # not folded in
    assert sessions["child"]["advisor"] == [totals("claude-opus-4-8", 1), totals("claude-opus-5", 1)]
    assert sessions["parent"]["advisor_incl_children"] == [
        totals("claude-opus-5", 3), totals("claude-opus-4-8", 1),
    ]
    assert sessions["plain"]["advisor"] == [] and sessions["plain"]["advisor_incl_children"] == []
    # the ingest path asks for ONE session: same numbers
    assert store.get_sessions("parent")[0]["advisor_incl_children"] == (
        sessions["parent"]["advisor_incl_children"]
    )
    assert store.get_sessions("child")[0]["advisor"] == sessions["child"]["advisor"]
    store.close()


# -- organization-managed CLAUDE.md --------------------------------------------


_POLICY_MARKER = (
    "Contents of /etc/claude-code/CLAUDE.md (organization-managed policy instructions):\n"
    "policy\n"
)
_PROJECT_MARKER = (
    "Contents of /repo/CLAUDE.md (project instructions, checked into the codebase):\n"
    "project\n"
)


def _claude_md_round_trip(store, *markers):
    text = "<system-reminder>\n" + "".join(markers) + "</system-reminder>"
    return store.insert_event(
        session_id="s1", kind="round_trip", turn_index=1, ts_start=1.0, ts_end=2.0,
        payload={"request": {"body": {"messages": [{"role": "user", "content": text}]}}},
    )


def test_policy_claude_md_migration_relabels_old_summaries(tmp_path):
    path = tmp_path / "policy.db"
    store = Store(path)
    store.upsert_session("s1", started_at=1.0)
    policy_only = _claude_md_round_trip(store, _POLICY_MARKER)
    policy_and_project = _claude_md_round_trip(store, _POLICY_MARKER, _PROJECT_MARKER)
    live = _summaries(store)
    store.close()
    # what the path-only rule of older versions stored
    conn = sqlite3.connect(path)
    for event_id in (policy_only, policy_and_project):
        old = live[event_id][1].replace("CLAUDE.md (organization)", "CLAUDE.md (project)")
        assert old != live[event_id][1]
        conn.execute("UPDATE event_summaries SET summary = ? WHERE event_id = ?", (old, event_id))
    conn.commit()
    conn.close()

    store = Store(path)  # the migration runs at startup
    assert _summaries(store) == live
    with store._lock:
        assert store._migrate_policy_claude_md_locked() == 0  # idempotent
    store.close()


def test_policy_claude_md_migration_leaves_correct_rows_alone(tmp_path):
    # A round trip with BOTH a project CLAUDE.md and the policy one has
    # "CLAUDE.md (project)" and "organization" in its summary, correctly: the
    # first version of the migration re-summarized it at every start.
    path = tmp_path / "policy-ok.db"
    store = Store(path)
    store.upsert_session("s1", started_at=1.0)
    both = _claude_md_round_trip(store, _PROJECT_MARKER, _POLICY_MARKER)
    summary = _summaries(store)[both][1]
    assert '"CLAUDE.md (project)"' in summary and '"CLAUDE.md (organization)"' in summary
    with store._lock:
        assert store._migrate_policy_claude_md_locked() == 0
    store.close()
    store = Store(path)  # a second start touches nothing either
    with store._lock:
        assert store._migrate_policy_claude_md_locked() == 0
    assert _summaries(store)[both][1] == summary
    store.close()


def test_overtaken_round_trip_migration_gives_it_back_to_its_turn(tmp_path):
    """Recorded before rule 8: the round trip cut by a prompt sent while it was
    streaming carries the turn that prompt opened. The migration, on light
    columns, gives it the turn open when it started; the round trips after the
    prompt, and a round trip with no prompt before it, stay where they are.
    Idempotent."""
    store = Store(tmp_path / "overtaken.db")
    store.upsert_session("s", started_at=100.0, ended_at=120.0, live=False)
    _hook(store, "s", "UserPromptSubmit", 1, 100.0)
    _hook(store, "s", "UserPromptSubmit", 2, 111.5)
    early = store.insert_event(session_id="s", kind="round_trip", turn_index=1, ts_start=90.0,
                               ts_end=91.0, payload={"n": 0})
    first = store.insert_event(session_id="s", kind="round_trip", turn_index=1, ts_start=100.1,
                               ts_end=101.0, payload={"n": 1})
    cut = store.insert_event(session_id="s", kind="round_trip", turn_index=2, ts_start=110.0,
                             ts_end=113.0, payload={"n": 2})
    after = store.insert_event(session_id="s", kind="round_trip", turn_index=2, ts_start=113.2,
                               ts_end=118.0, payload={"n": 3})
    with store._lock:
        assert store._migrate_overtaken_round_trips_locked() == 1
        assert store._migrate_overtaken_round_trips_locked() == 0
        store._conn.commit()
    turns = {i: _event_row(store, i)["turn_index"] for i in (early, first, cut, after)}
    assert turns == {early: 1, first: 1, cut: 1, after: 2}
