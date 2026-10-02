"""User interruptions: the two traces they leave in the payloads.

The shapes are the ones measured on the live DB (session 16d74db4, cli 2.1.287;
session 9ea54ee7, cli 2.1.278), trimmed: the user sends a prompt while Claude
works, or presses Esc. The API never learns of it when it happens — the client
closes the stream (``truncated`` on that round trip) or rejects the running
tool — and the next request carries the CLI's marker next to the new prompt
(``interruption``).
"""

import json
import sqlite3

from agentspy_server.providers.anthropic import AnthropicAdapter
from agentspy_server.runtimes.claude_code import ClaudeCodeRuntime
from agentspy_server.store import Store

REJECTED = (
    "The user doesn't want to proceed with this tool use. The tool use was rejected (eg. if it "
    "was a file edit, the new_string was NOT written to the file). STOP what you are doing and "
    "wait for the user to tell you how to proceed."
)


def _body(last_user, *, system="You are Claude Code"):
    return {
        "system": [{"type": "text", "text": system}],
        "messages": [
            {"role": "user", "content": "did I push my topic?"},
            {"role": "assistant", "content": [
                {"type": "tool_use", "id": "toolu_A", "name": "Bash", "input": {"command": "hg out"}},
            ]},
            {"role": "user", "content": last_user},
        ],
    }


# rt 4285: the tool was running when the corrected prompt was sent
TOOL_PHASE = [
    {"type": "tool_result", "tool_use_id": "toolu_A", "is_error": True, "content": REJECTED},
    {"type": "text", "text": "[Request interrupted by user for tool use]\n"},
    {"type": "text", "text": "did I push my topic? (typo fixed)"},
]
# rt 4290: the tool had finished, Claude was writing the next answer
GENERATION_PHASE = [
    {"type": "tool_result", "tool_use_id": "toolu_A", "content": "116\npull\n"},
    {"type": "text", "text": "[Request interrupted by user]\n"},
    {"type": "text", "text": "is it my fault?"},
]


def test_the_marker_of_a_tool_interrupted_while_it_ran():
    found = ClaudeCodeRuntime().interruption(_body(TOOL_PHASE))
    assert found == {
        "phase": "tool",
        "marker": "[Request interrupted by user for tool use]",
        "rejected_tool_ids": ["toolu_A"],
        "prompt": "did I push my topic? (typo fixed)",
    }


def test_the_marker_of_an_answer_cut_while_it_was_written():
    found = ClaudeCodeRuntime().interruption(_body(GENERATION_PHASE))
    assert found == {
        "phase": "generation",
        "marker": "[Request interrupted by user]",
        "rejected_tool_ids": [],
        "prompt": "is it my fault?",
    }


def test_only_the_last_user_message_counts_and_only_a_block_opening_with_it():
    runtime = ClaudeCodeRuntime()
    later = _body(GENERATION_PHASE)
    later["messages"] += [
        {"role": "assistant", "content": [{"type": "text", "text": "Not your fault."}]},
        {"role": "user", "content": "thanks"},
    ]
    assert runtime.interruption(later) is None  # the marker is history now
    quoted = _body([{"type": "text", "text": 'what does "[Request interrupted by user]" mean?'}])
    assert runtime.interruption(quoted) is None
    reminder = _body([
        {"type": "text", "text": "[Request interrupted by user]"},
        {"type": "text", "text": "<system-reminder>todo list</system-reminder>"},
    ])
    assert runtime.interruption(reminder)["prompt"] is None  # nothing typed
    monitor = _body(TOOL_PHASE, system="You are a security monitor for autonomous AI coding agents.")
    assert runtime.interruption(monitor) is None


def test_a_stream_cut_before_the_end_of_the_message():
    provider = AnthropicAdapter()
    # rt 4289: one delta of an empty thinking block, then the client left
    cut = {
        "type": "sse",
        "message": {"content": [{"type": "thinking", "thinking": "", "signature": ""}]},
        "usage": {"input_tokens": 2, "output_tokens": 8},
        "stop_reason": None,
        "events_count": {"message_start": 1, "content_block_start": 1, "ping": 1, "content_block_delta": 1},
    }
    assert provider.stream_truncated(cut) == {"closed_by": None, "blocks": ["thinking"]}
    assert provider.stream_truncated({**cut, "closed_by": "client"})["closed_by"] == "client"
    assert provider.stream_truncated({**cut, "stop_reason": "end_turn"}) is None
    assert provider.stream_truncated({**cut, "stop_reason": "error", "error": {"type": "error"}}) is None
    assert provider.stream_truncated({"type": "json", "body": {}}) is None


def _payload(last_user, response):
    return {"request": {"body": _body(last_user)}, "response": response}


_CUT = {"type": "sse", "message": {"content": [{"type": "thinking", "thinking": ""}]},
        "usage": {}, "stop_reason": None, "events_count": {"message_start": 1}}
_DONE = {"type": "sse", "message": {"content": [{"type": "text", "text": "Not your fault."}]},
         "usage": {}, "stop_reason": "end_turn", "events_count": {"message_stop": 1}}


def _session(store):
    store.upsert_session("s1", started_at=1.0)
    plain = store.insert_event(session_id="s1", kind="round_trip", turn_index=1, ts_start=1.0,
                               ts_end=2.0, status=200, stop_reason="end_turn",
                               payload=_payload("did I push?", _DONE))
    cut = store.insert_event(session_id="s1", kind="round_trip", turn_index=1, ts_start=3.0,
                             ts_end=4.0, status=200, stop_reason=None,
                             payload=_payload([{"type": "tool_result", "tool_use_id": "toolu_A",
                                                "content": "ok"}], _CUT))
    after = store.insert_event(session_id="s1", kind="round_trip", turn_index=2, ts_start=5.0,
                               ts_end=6.0, status=200, stop_reason="end_turn",
                               payload=_payload(GENERATION_PHASE, _DONE))
    return plain, cut, after


def test_both_traces_reach_the_lists_and_only_on_their_round_trips(tmp_path):
    store = Store(tmp_path / "int1.db")
    plain, cut, after = _session(store)
    events = {e["id"]: e for e in store.get_session_events("s1")}
    assert events[cut]["truncated"] == {"closed_by": None, "blocks": ["thinking"]}
    assert events[after]["interruption"]["phase"] == "generation"
    assert events[plain]["truncated"] is None and events[plain]["interruption"] is None
    assert events[plain]["tool_use_ids"] == []
    stats = {s["event_id"]: s for s in store.get_session_stats("s1")}
    assert stats[cut]["truncated"] and stats[after]["interruption"]
    # the keys exist only where there was something: other summaries unchanged
    rows = store._conn.execute("SELECT event_id, summary FROM event_summaries").fetchall()
    keys = {r[0]: {"truncated", "interruption"} & set(json.loads(r[1])) for r in rows}
    assert keys == {plain: set(), cut: {"truncated"}, after: {"interruption"}}
    store.close()


def test_interruption_migration_backfills_once(tmp_path):
    path = tmp_path / "int2.db"
    store = Store(path)
    _session(store)
    live = dict(store._conn.execute("SELECT event_id, summary FROM event_summaries").fetchall())
    store.close()
    # what an older version of the code left: no keys, level 3
    conn = sqlite3.connect(path)
    for event_id, summary in live.items():
        data = json.loads(summary)
        data.pop("truncated", None)
        data.pop("interruption", None)
        conn.execute("UPDATE event_summaries SET summary = ? WHERE event_id = ?",
                     (json.dumps(data, ensure_ascii=False), event_id))
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    conn.close()

    store = Store(path)  # the migration runs at startup
    assert dict(store._conn.execute("SELECT event_id, summary FROM event_summaries").fetchall()) == live
    assert store._conn.execute("PRAGMA user_version").fetchone()[0] == 4
    with store._lock:  # level reached: nothing is looked at again
        assert store._migrate_interruptions_locked()["scanned"] == 0
    store.close()
