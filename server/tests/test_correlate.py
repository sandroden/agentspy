import pytest

from agentspy_server.correlate import Correlator


def test_fingerprint_chains_synthetic_round_trips():
    """Three round trips of the same conversation (no hooks): same fingerprint
    -> same synthetic session; the turn advances only on new user text that is
    not a tool_result."""
    correlator = Correlator()

    record1 = {
        "tag": "run-A",
        "request": {"body": {"system": "sys", "messages": [{"role": "user", "content": "Hi"}]}},
        "response": {"message": {"content": []}},
    }
    info1 = correlator.correlate_round_trip(record1)
    assert info1["is_new_session"] is True
    assert info1["is_new_turn"] is True
    assert info1["turn_index"] == 1
    assert info1["session_id"].startswith("syn-")

    record2 = {
        "request": {
            "body": {
                "system": "sys",
                "messages": [
                    {"role": "user", "content": "Hi"},
                    {"role": "assistant", "content": [{"type": "text", "text": "Hi there"}]},
                    {"role": "user", "content": "How are you?"},
                ],
            }
        },
        "response": {"message": {"content": []}},
    }
    info2 = correlator.correlate_round_trip(record2)
    assert info2["session_id"] == info1["session_id"]
    assert info2["is_new_turn"] is True
    assert info2["turn_index"] == 2

    record3 = {
        "request": {
            "body": {
                "system": "sys",
                "messages": [
                    {"role": "user", "content": "Hi"},
                    {"role": "assistant", "content": [{"type": "text", "text": "Hi there"}]},
                    {"role": "user", "content": "How are you?"},
                    {
                        "role": "assistant",
                        "content": [{"type": "tool_use", "id": "toolu_1", "name": "Bash"}],
                    },
                    {
                        "role": "user",
                        "content": [
                            {"type": "tool_result", "tool_use_id": "toolu_1", "content": "ok"}
                        ],
                    },
                ],
            }
        },
        "response": {"message": {"content": []}},
    }
    info3 = correlator.correlate_round_trip(record3)
    assert info3["session_id"] == info1["session_id"]
    assert info3["is_new_turn"] is False
    assert info3["turn_index"] == 2

    # the tag sent in the first round trip stays on the session
    assert correlator.session_state[info1["session_id"]].tag == "run-A"


def test_user_prompt_submit_advances_turn():
    correlator = Correlator()
    info1 = correlator.correlate_hook(
        {"session_id": "real-1", "hook_event_name": "UserPromptSubmit", "prompt": "do a thing"}
    )
    assert info1["turn_index"] == 1
    assert info1["is_new_turn"] is True

    info2 = correlator.correlate_hook(
        {"session_id": "real-1", "hook_event_name": "UserPromptSubmit", "prompt": "do another thing"}
    )
    assert info2["turn_index"] == 2


def test_pretooluse_merges_synthetic_session_into_real_one():
    correlator = Correlator()

    record = {
        "request": {"body": {"system": "sys", "messages": [{"role": "user", "content": "hi"}]}},
        "response": {"message": {"content": [{"type": "tool_use", "id": "toolu_42", "name": "Bash"}]}},
    }
    info = correlator.correlate_round_trip(record)
    synthetic_id = info["session_id"]
    assert synthetic_id.startswith("syn-")

    hook_info = correlator.correlate_hook(
        {"session_id": "real-session-1", "hook_event_name": "PreToolUse", "tool_use_id": "toolu_42"}
    )
    assert hook_info["session_id"] == "real-session-1"

    # a later round trip of the same conversation now maps to the real session
    record2 = {
        "request": {
            "body": {
                "system": "sys",
                "messages": [
                    {"role": "user", "content": "hi"},
                    {
                        "role": "assistant",
                        "content": [{"type": "tool_use", "id": "toolu_42", "name": "Bash"}],
                    },
                    {
                        "role": "user",
                        "content": [
                            {"type": "tool_result", "tool_use_id": "toolu_42", "content": "ok"}
                        ],
                    },
                ],
            }
        },
        "response": {"message": {"content": []}},
    }
    info2 = correlator.correlate_round_trip(record2)
    assert info2["session_id"] == "real-session-1"


def test_subagent_hooks_route_to_child_session():
    """Real scheme (verified on Claude Code): subagent hooks carry the agent_id
    + the session_id of the PARENT. SubagentStart/Stop stay markers on the
    parent; the subagent tool hooks go into the child session sub-<agent_id>;
    the subagent API conversation binds to the child via tool_use_id."""
    correlator = Correlator()

    # SubagentStart: marker on the parent. It does NOT declare the child yet —
    # the identity comes from the subagent's own traffic or from its working
    # hooks, see test_subagent_markers_alone_do_not_create_a_session.
    start_info = correlator.correlate_hook(
        {
            "session_id": "mother-1",
            "hook_event_name": "SubagentStart",
            "agent_id": "ag123",
            "agent_type": "Explore",
        }
    )
    assert start_info["session_id"] == "mother-1"  # marker on the parent
    assert start_info["child_session"] is None
    assert start_info["child_ended"] is False
    # the parent must NOT inherit the child's agent_id
    assert correlator.session_state["mother-1"].agent_id is None

    # round trip of the subagent conversation (its own fingerprint)
    sub_record = {
        "request": {"body": {"system": "sys-sub", "messages": [{"role": "user", "content": "count"}]}},
        "response": {"message": {"content": [{"type": "tool_use", "id": "toolu_glob", "name": "Glob"}]}},
    }
    synthetic_id = correlator.correlate_round_trip(sub_record)["session_id"]
    assert synthetic_id.startswith("syn-")

    # PreToolUse of the subagent tool: agent_id set, session of the parent
    pre_info = correlator.correlate_hook(
        {
            "session_id": "mother-1",
            "hook_event_name": "PreToolUse",
            "agent_id": "ag123",
            "tool_name": "Glob",
            "tool_use_id": "toolu_glob",
        }
    )
    assert pre_info["session_id"] == "sub-ag123"  # the event goes into the child
    assert pre_info["merged_from"] == [synthetic_id]  # so does the conversation
    assert pre_info["parent_session_id"] == "mother-1"

    # later round trip of the subagent -> straight into the child
    sub_record2 = {
        "request": {
            "body": {
                "system": "sys-sub",
                "messages": [
                    {"role": "user", "content": "count"},
                    {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_glob", "name": "Glob"}]},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_glob", "content": "3"}]},
                ],
            }
        },
        "response": {"message": {"content": []}},
    }
    assert correlator.correlate_round_trip(sub_record2)["session_id"] == "sub-ag123"

    # SubagentStop: marker on the parent, child declared closed
    stop_info = correlator.correlate_hook(
        {
            "session_id": "mother-1",
            "hook_event_name": "SubagentStop",
            "agent_id": "ag123",
            "agent_type": "Explore",
        }
    )
    assert stop_info["session_id"] == "mother-1"
    assert stop_info["child_ended"] is True
    # here the child DOES get declared: it already exists (its tool hooks and
    # its conversation created it), and the Stop has to be able to close it
    assert stop_info["child_session"]["id"] == "sub-ag123"


def test_subagent_markers_alone_do_not_create_a_session():
    """Start/Stop are markers on the parent: on their own they must not bring a
    child session into existence.

    Measured on the live DB: the CLI's own subagents (the ones generating the
    reply suggestions) send their traffic with the session-id header but no
    agent-id one, so it lands in a synthetic session; their hooks carry the
    agent_id and used to leave a `sub-` row with zero events — 19 empty rows
    against 3 real subagents."""
    correlator = Correlator()
    for hook_name in ("SubagentStart", "SubagentStop"):
        info = correlator.correlate_hook(
            {
                "session_id": "mother-2",
                "hook_event_name": hook_name,
                "agent_id": "ghost",
                "agent_type": "",
            }
        )
        assert info["session_id"] == "mother-2"
        assert info["child_session"] is None
    assert "sub-ghost" not in correlator.session_state


def test_prompt_binding_links_toolless_conversation():
    """A conversation without tool calls (no tool_use_id to join on) binds to
    the real session by comparing the last user message with the prompt
    announced by UserPromptSubmit."""
    correlator = Correlator()
    correlator.correlate_hook(
        {"session_id": "real-lesson", "hook_event_name": "UserPromptSubmit", "prompt": "Extract the lessons."}
    )
    record = {
        "request": {
            "body": {
                "system": "sys-lesson",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "<system-reminder>blah</system-reminder>"},
                            {"type": "text", "text": "Extract the lessons."},
                        ],
                    }
                ],
            }
        },
        "response": {"message": {"content": []}},
    }
    info = correlator.correlate_round_trip(record)
    assert info["session_id"] == "real-lesson"
    assert info["is_new_session"] is False
    # the turn stays the one of the real session (from hooks), no double count
    assert info["turn_index"] == 1


def test_fingerprint_ignores_cache_control_markers():
    """The cache_control markers move between one round trip and the next (the
    cache checkpoint advances): they must not break the session apart."""
    correlator = Correlator()

    record1 = {
        "request": {
            "body": {
                "system": [{"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}],
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "hi", "cache_control": {"type": "ephemeral"}}
                        ],
                    }
                ],
            }
        },
        "response": {"message": {"content": []}},
    }
    record2 = {
        "request": {
            "body": {
                "system": [{"type": "text", "text": "sys"}],  # marker moved elsewhere
                "messages": [
                    {"role": "user", "content": [{"type": "text", "text": "hi"}]},
                    {"role": "assistant", "content": [{"type": "text", "text": "hey"}]},
                    {"role": "user", "content": "how's it going?"},
                ],
            }
        },
        "response": {"message": {"content": []}},
    }
    info1 = correlator.correlate_round_trip(record1)
    info2 = correlator.correlate_round_trip(record2)
    assert info2["session_id"] == info1["session_id"]
    assert info2["is_new_session"] is False


def test_merge_reports_merged_from():
    """When PreToolUse identifies a synthetic session with the real one,
    correlate_hook must report the absorbed id so that the caller can reassign
    the events in the store."""
    correlator = Correlator()
    record = {
        "request": {"body": {"system": "s", "messages": [{"role": "user", "content": "x"}]}},
        "response": {"message": {"content": [{"type": "tool_use", "id": "toolu_m", "name": "Read"}]}},
    }
    synthetic_id = correlator.correlate_round_trip(record)["session_id"]

    hook_info = correlator.correlate_hook(
        {"session_id": "real-9", "hook_event_name": "PreToolUse", "tool_use_id": "toolu_m"}
    )
    assert hook_info["merged_from"] == [synthetic_id]

    # a second PreToolUse on the same session must not merge anything again
    hook_info2 = correlator.correlate_hook(
        {"session_id": "real-9", "hook_event_name": "PreToolUse", "tool_use_id": "toolu_m"}
    )
    assert hook_info2["merged_from"] == []


def test_tag_from_header_on_round_trip():
    correlator = Correlator()
    record = {
        "tag": "night-1",
        "request": {"body": {"system": "sys", "messages": [{"role": "user", "content": "hi"}]}},
        "response": {"message": {"content": []}},
    }
    info = correlator.correlate_round_trip(record)
    assert correlator.session_state[info["session_id"]].tag == "night-1"


def test_header_session_id_parents_synthetic_session():
    """A round trip with the x-claude-code-session-id header of a session
    already known via hooks: the synthetic one is nested under the parent (not
    merged, because it could be a subagent conversation)."""
    correlator = Correlator()
    correlator.correlate_hook({"session_id": "real-9", "hook_event_name": "SessionStart"})

    record = {
        "request": {
            "headers": {"x-claude-code-session-id": "real-9"},
            "body": {"system": "svc", "messages": [{"role": "user", "content": "quota?"}]},
        },
        "response": {"message": {"content": []}},
    }
    info = correlator.correlate_round_trip(record)
    assert info["session_id"].startswith("syn-")
    assert info["parent_session_id"] == "real-9"


def test_header_session_id_ignored_when_mother_unknown():
    """If the parent was never seen via hooks (project without hooks or
    collector restarted) the synthetic one stays top-level: a parent that does
    not exist as a row would make it disappear from the sidebar."""
    correlator = Correlator()

    record = {
        "request": {
            "headers": {"x-claude-code-session-id": "never-seen"},
            "body": {"system": "svc", "messages": [{"role": "user", "content": "quota?"}]},
        },
        "response": {"message": {"content": []}},
    }
    info = correlator.correlate_round_trip(record)
    assert info["session_id"].startswith("syn-")
    assert info["parent_session_id"] is None


def _rt(session_key, system, prompt, *, tool_use_id=None, tag=None):
    """Minimal round trip with the x-claude-code-session-id header and a single prompt."""
    response_content = (
        [{"type": "tool_use", "id": tool_use_id, "name": "Bash"}] if tool_use_id else []
    )
    return {
        "tag": tag,
        "request": {
            "headers": {"x-claude-code-session-id": session_key},
            "body": {"system": system, "messages": [{"role": "user", "content": prompt}]},
        },
        "response": {"message": {"content": response_content}},
    }


def test_concurrent_runs_same_prompt_stay_distinct():
    """Two concurrent runs with the SAME system and the SAME first prompt but
    different session_id (header) must stay two distinct sessions, never
    collapse into one: the session_key enters the fingerprint."""
    correlator = Correlator()

    a1 = correlator.correlate_round_trip(_rt("sess-A", "sys", "Hi", tag="run-A"))
    b1 = correlator.correlate_round_trip(_rt("sess-B", "sys", "Hi", tag="run-B"))
    assert a1["session_id"] != b1["session_id"]
    assert a1["session_id"].startswith("syn-") and b1["session_id"].startswith("syn-")

    # later round trips of the same conversation stay in their own session
    a2 = correlator.correlate_round_trip(_rt("sess-A", "sys", "Hi"))
    b2 = correlator.correlate_round_trip(_rt("sess-B", "sys", "Hi"))
    assert a2["session_id"] == a1["session_id"]
    assert b2["session_id"] == b1["session_id"]


def test_concurrent_runs_same_prompt_bind_to_correct_hook_session():
    """Two runs with the same prompt announced by UserPromptSubmit on different
    hook session_id: binding via prompt must NOT collapse them, and each round
    trip must bind to its OWN hook session thanks to the session_key."""
    correlator = Correlator()
    correlator.correlate_hook(
        {"session_id": "sess-A", "hook_event_name": "UserPromptSubmit", "prompt": "do the thing"}
    )
    correlator.correlate_hook(
        {"session_id": "sess-B", "hook_event_name": "UserPromptSubmit", "prompt": "do the thing"}
    )

    info_a = correlator.correlate_round_trip(_rt("sess-A", "sysA", "do the thing"))
    info_b = correlator.correlate_round_trip(_rt("sess-B", "sysB", "do the thing"))

    assert info_a["session_id"] == "sess-A"
    assert info_b["session_id"] == "sess-B"
    assert info_a["session_id"] != info_b["session_id"]


def test_rehydrate_continues_session_and_turn(tmp_path):
    """Populated store → new rehydrated Correlator: turn_index, fingerprint and
    the tool_use_id join come back, and the next round trip continues the same
    session with its turn instead of restarting from 1 in a new syn-."""
    from agentspy_server.store import Store

    store = Store(tmp_path / "rehy.db")
    store.upsert_session("sess-R", started_at=100.0, ended_at=101.0, live=True)
    store.insert_event(
        session_id="sess-R", kind="hook", subkind="UserPromptSubmit",
        turn_index=1, ts_start=100.0, ts_end=100.0,
        payload={"session_id": "sess-R", "hook_event_name": "UserPromptSubmit", "prompt": "hi"},
    )
    rt_payload = {
        "request": {
            "headers": {"x-claude-code-session-id": "sess-R"},
            "body": {"system": "sys", "messages": [{"role": "user", "content": "hi"}]},
        },
        "response": {"message": {"content": [{"type": "tool_use", "id": "toolu_1", "name": "Bash"}]}},
    }
    store.insert_event(
        session_id="sess-R", kind="round_trip", turn_index=1,
        ts_start=100.5, ts_end=101.0, payload=rt_payload,
    )

    snap = store.rehydration_snapshot(0.0)
    corr = Correlator()
    corr.rehydrate(snap["sessions"], snap["events"])

    assert corr.session_state["sess-R"].turn_index == 1
    assert corr.session_state["sess-R"].has_hooks is True
    # MCP/subagent join restored: the tool_use of the response is relinked
    assert corr.session_for_tool_use("toolu_1") == "sess-R"

    # next round trip of the same conversation: continues sess-R at turn 1
    next_rt = {
        "request": {
            "headers": {"x-claude-code-session-id": "sess-R"},
            "body": {
                "system": "sys",
                "messages": [
                    {"role": "user", "content": "hi"},
                    {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": "Bash"}]},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "ok"}]},
                ],
            },
        },
        "response": {"message": {"content": []}},
    }
    info = corr.correlate_round_trip(next_rt)
    assert info["session_id"] == "sess-R"
    assert info["turn_index"] == 1
    assert info["is_new_session"] is False
    store.close()


def test_rehydration_snapshot_filters_by_recency(tmp_path):
    """The snapshot takes sessions by recency (last activity) and all of their
    events; old sessions are excluded."""
    from agentspy_server.store import Store

    store = Store(tmp_path / "rehy2.db")
    store.upsert_session("old", started_at=10.0, ended_at=10.0, live=False)
    store.upsert_session("new", started_at=1000.0, ended_at=1000.0, live=True)
    store.insert_event(session_id="old", kind="hook", subkind="SessionStart", ts_start=10.0)
    store.insert_event(session_id="new", kind="hook", subkind="SessionStart", ts_start=1000.0)

    snap = store.rehydration_snapshot(500.0)
    assert {s["id"] for s in snap["sessions"]} == {"new"}
    assert all(e["session_id"] == "new" for e in snap["events"])
    store.close()


def test_prompt_binding_survives_trailing_system_message():
    """Claude Code (cli >= 2.1) appends a role='system' message after the user
    prompt: binding via prompt and the turn must rely on the last USER message,
    not on messages[-1] (bug: round trip stuck in 'pre-prompt')."""
    correlator = Correlator()
    correlator.correlate_hook({"session_id": "real-7", "hook_event_name": "SessionStart"})
    correlator.correlate_hook(
        {"session_id": "real-7", "hook_event_name": "UserPromptSubmit", "prompt": "what time is it?"}
    )

    record = {
        "request": {
            "body": {
                "system": "sys",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "<system-reminder>context</system-reminder>"},
                            {"type": "text", "text": "what time is it?"},
                        ],
                    },
                    {"role": "system", "content": "The following deferred tools..."},
                ],
            }
        },
        "response": {"message": {"content": []}},
    }
    info = correlator.correlate_round_trip(record)
    assert info["session_id"] == "real-7"
    assert info["turn_index"] == 1


# -- compaction call ---------------------------------------------------------

COMPACT_PROMPT = (
    "CRITICAL: Respond with TEXT ONLY. Do NOT call any tools.\n\n"
    "Your task is to create a detailed summary of the conversation so far, …"
)


def _compaction_rt(session_key, *, system="sys-without-advisor", last_text=None):
    """The main history with the summary instruction appended to the last user
    message — and a `system` of its own, hence a fingerprint of its own."""
    last = {"type": "text", "text": last_text} if last_text else {
        "type": "tool_result", "tool_use_id": "toolu_x", "content": "ok"
    }
    return {
        "request": {
            "headers": {"x-claude-code-session-id": session_key},
            "body": {
                "system": system,
                "messages": [
                    {"role": "user", "content": "first prompt"},
                    {"role": "assistant", "content": "…"},
                    {"role": "user", "content": [last, {"type": "text", "text": COMPACT_PROMPT}]},
                ],
            },
        },
        "response": {"message": {"content": [{"type": "text", "text": "<summary>…"}]}},
    }


def test_compaction_call_lands_on_the_session_it_compacts():
    """Its `system` differs from the main conversation's, so by fingerprint it
    would open a synthetic service session: the header names the real one."""
    correlator = Correlator()
    correlator.correlate_hook(
        {"session_id": "real-1", "hook_event_name": "UserPromptSubmit", "prompt": "first prompt"}
    )
    main = correlator.correlate_round_trip(_rt("real-1", "sys", "first prompt"))
    assert main["session_id"] == "real-1"

    correlator.correlate_hook(
        {"session_id": "real-1", "hook_event_name": "UserPromptSubmit", "prompt": "go on"}
    )
    correlator.correlate_hook({"session_id": "real-1", "hook_event_name": "PreCompact"})
    info = correlator.correlate_round_trip(_compaction_rt("real-1"))

    assert info["session_id"] == "real-1"
    assert info["subkind"] == "compaction"
    assert info["turn_index"] == 2  # the turn of the prompt that triggered it
    assert info["is_new_session"] is False and info["merged_from"] == []
    assert not any(sid.startswith("syn-") for sid in correlator.session_state)


def test_failed_compaction_and_its_retry_share_the_session():
    """A rejected compaction (HTTP 400) is sent again, byte for byte: both
    attempts belong to the main line."""
    correlator = Correlator()
    correlator.correlate_hook({"session_id": "real-1", "hook_event_name": "PreCompact"})

    first = correlator.correlate_round_trip({**_compaction_rt("real-1"), "status": 400})
    retry = correlator.correlate_round_trip(_compaction_rt("real-1"))
    assert first["session_id"] == retry["session_id"] == "real-1"
    assert first["subkind"] == retry["subkind"] == "compaction"


def test_compaction_leaves_the_pending_prompt_to_the_next_round_trip():
    """A /compact keeps the user's last prompt in the message the instruction is
    appended to. The pending prompt must survive it: the first post-compaction
    round trip is a new conversation by fingerprint and binds through it."""
    correlator = Correlator()
    correlator.correlate_hook(
        {"session_id": "real-1", "hook_event_name": "UserPromptSubmit", "prompt": "go on"}
    )
    correlator.correlate_round_trip(_compaction_rt("real-1", last_text="go on"))

    after = correlator.correlate_round_trip(_rt("real-1", "sys", "go on"))
    assert after["session_id"] == "real-1"
    assert after["subkind"] is None


def test_same_header_without_the_instruction_stays_synthetic():
    """The header alone is not enough: sub-agent and service traffic carry the
    parent's id too, and must keep waiting for their own binding."""
    correlator = Correlator()
    correlator.correlate_hook({"session_id": "real-1", "hook_event_name": "SessionStart"})

    info = correlator.correlate_round_trip(_rt("real-1", "sys-sub", "delegated task"))
    assert info["session_id"].startswith("syn-")
    assert info["parent_session_id"] == "real-1"
    assert info["subkind"] is None


def test_compaction_without_a_hooked_parent_degrades_to_synthetic():
    """No hooks (or a parent never seen): behaviour unchanged, a synthetic
    session — but still flagged, and never counted as a user turn."""
    correlator = Correlator()
    info = correlator.correlate_round_trip(_compaction_rt("never-seen"))
    assert info["session_id"].startswith("syn-")
    assert info["parent_session_id"] is None
    assert info["subkind"] == "compaction"
    assert info["is_new_turn"] is False and info["turn_index"] == 0


def test_compaction_fingerprint_survives_a_restart(tmp_path):
    """Live, the fingerprint of the compaction call is registered for the real
    session; rehydration rebuilds the same map from the stored summaries, so a
    retry arriving after a restart lands in the same place."""
    from agentspy_server.store import Store

    store = Store(tmp_path / "t.db")
    store.upsert_session("real-1", started_at=1.0)
    store.insert_event(
        session_id="real-1", kind="hook", subkind="PreCompact", turn_index=3, ts_start=1.0,
        payload={"session_id": "real-1", "hook_event_name": "PreCompact"},
    )
    store.insert_event(
        session_id="real-1", kind="round_trip", subkind="compaction", turn_index=3,
        ts_start=2.0, ts_end=3.0, status=400, payload=_compaction_rt("real-1"),
    )

    correlator = Correlator()
    snap = store.rehydration_snapshot(0)
    correlator.rehydrate(snap["sessions"], snap["events"])
    info = correlator.correlate_round_trip(_compaction_rt("real-1"))
    assert info["session_id"] == "real-1"
    assert info["turn_index"] == 3
    assert info["subkind"] == "compaction"
    store.close()


# -- side question (/btw) ----------------------------------------------------

BTW_REMINDER = (
    "<system-reminder>This is a side question from the user. You must answer this question"
    " directly in a single response. … You have NO tools available …</system-reminder>"
)


def _btw_rt(session_key, *, system="sys", first="first prompt", question="what changed?"):
    """A side question: the main history with the reminder and the question as
    the last user message (cli 2.1.282 shape: same `system` as the main line,
    hence the same fingerprint; another `system` stands for cli 2.1.219, which
    rewrote the history)."""
    return {
        "request": {
            "headers": {"x-claude-code-session-id": session_key},
            "body": {
                "system": system,
                "messages": [
                    {"role": "user", "content": first},
                    {"role": "assistant", "content": "done"},
                    {"role": "user", "content": [
                        {"type": "text", "text": BTW_REMINDER},
                        {"type": "text", "text": question},
                        {"type": "text", "text": "Never consult the advisor tool."},
                    ]},
                ],
            },
        },
        "response": {"message": {"content": [{"type": "text", "text": "It changed…"}]}},
    }


def _hooked_main(correlator, session="real-1", prompt="first prompt"):
    correlator.correlate_hook(
        {"session_id": session, "hook_event_name": "UserPromptSubmit", "prompt": prompt}
    )
    main = correlator.correlate_round_trip(_rt(session, "sys", prompt))
    assert main["session_id"] == session
    return main


def test_side_question_with_the_main_fingerprint_is_flagged_in_its_turn():
    """cli 2.1.282: same system and first message, so the fingerprint already
    finds the main session — the call used to read as an ordinary round trip."""
    correlator = Correlator()
    _hooked_main(correlator)
    correlator.correlate_hook({"session_id": "real-1", "hook_event_name": "Stop"})

    info = correlator.correlate_round_trip(_btw_rt("real-1"))
    assert info["session_id"] == "real-1"
    assert info["subkind"] == "btw"
    assert info["turn_index"] == 1 and info["is_new_turn"] is False
    assert info["is_new_session"] is False and info["merged_from"] == []


def test_side_question_with_a_rewritten_history_reaches_the_main_session():
    """cli 2.1.219: another fingerprint, which the suggestions forked from the
    same rewrite share. The header names the session; the fingerprint is not
    claimed, so the next suggestion still goes to its synthetic child."""
    correlator = Correlator()
    _hooked_main(correlator)

    suggestion = correlator.correlate_round_trip(_rt("real-1", "sys-rewritten", "first prompt"))
    assert suggestion["session_id"].startswith("syn-")

    info = correlator.correlate_round_trip(_btw_rt("real-1", system="sys-rewritten"))
    assert info["session_id"] == "real-1"
    assert info["subkind"] == "btw"

    after = correlator.correlate_round_trip(_rt("real-1", "sys-rewritten", "first prompt"))
    assert after["session_id"] == suggestion["session_id"]
    assert after["subkind"] is None


def test_side_question_leaves_the_pending_prompt_and_the_turn_alone():
    """The question is not a prompt of the main line: a pending prompt stays for
    the round trip that answers it, and no heuristic turn is opened."""
    correlator = Correlator()
    _hooked_main(correlator)
    correlator.correlate_hook(
        {"session_id": "real-1", "hook_event_name": "UserPromptSubmit", "prompt": "next"}
    )
    correlator.correlate_round_trip(_btw_rt("real-1", system="other", question="next"))

    main = correlator.correlate_round_trip(_rt("real-1", "sys-2", "next"))
    assert main["session_id"] == "real-1"
    assert main["turn_index"] == 2


def test_side_question_without_a_hooked_parent_degrades_to_synthetic():
    correlator = Correlator()
    info = correlator.correlate_round_trip(_btw_rt("never-seen"))
    assert info["session_id"].startswith("syn-")
    assert info["subkind"] == "btw"
    assert info["is_new_turn"] is False and info["turn_index"] == 0


def test_side_question_fingerprint_is_not_restored_after_a_restart(tmp_path):
    """Rehydration maps the stored fingerprints to their sessions: a side
    question's one must stay unclaimed there too, as it is live."""
    from agentspy_server.store import Store

    store = Store(tmp_path / "t.db")
    store.upsert_session("real-1", started_at=1.0)
    store.insert_event(
        session_id="real-1", kind="hook", subkind="UserPromptSubmit", turn_index=1, ts_start=1.0,
        payload={"session_id": "real-1", "hook_event_name": "UserPromptSubmit", "prompt": "p"},
    )
    store.insert_event(
        session_id="real-1", kind="round_trip", subkind="btw", turn_index=1,
        ts_start=2.0, ts_end=3.0, payload=_btw_rt("real-1", system="sys-rewritten"),
    )

    correlator = Correlator()
    snap = store.rehydration_snapshot(0)
    correlator.rehydrate(snap["sessions"], snap["events"])
    suggestion = correlator.correlate_round_trip(_rt("real-1", "sys-rewritten", "first prompt"))
    assert suggestion["session_id"].startswith("syn-")
    assert correlator.correlate_round_trip(_btw_rt("real-1", system="sys-rewritten"))["session_id"] == "real-1"
    store.close()


# -- side calls started by the CLI: suggestion and recap ------------------------

SUGGESTION = "[SUGGESTION MODE: Suggest what the user might naturally type next into Claude Code.]"
RECAP = "The user stepped away and is coming back. Recap in under 40 words…"


def _automatic_rt(session_key, instruction, *, system="sys", first="first prompt"):
    """The main history with the CLI's instruction as the last user message
    (cli 2.1.282 shape: block + advisor trailer)."""
    return {
        "request": {
            "headers": {"x-claude-code-session-id": session_key},
            "body": {
                "system": system,
                "messages": [
                    {"role": "user", "content": first},
                    {"role": "assistant", "content": "done"},
                    {"role": "user", "content": [
                        {"type": "text", "text": instruction},
                        {"type": "text", "text": "Never consult the advisor tool."},
                    ]},
                ],
            },
        },
        "response": {"message": {"content": [{"type": "text", "text": "commit it"}]}},
    }


@pytest.mark.parametrize("instruction, kind", [(SUGGESTION, "suggestion"), (RECAP, "recap")])
def test_automatic_side_call_with_the_main_fingerprint_is_flagged_in_its_turn(instruction, kind):
    """cli 2.1.276+: the main history as is — the fingerprint finds the main
    session; the call is flagged, opens no turn."""
    correlator = Correlator()
    _hooked_main(correlator)
    correlator.correlate_hook({"session_id": "real-1", "hook_event_name": "Stop"})

    info = correlator.correlate_round_trip(_automatic_rt("real-1", instruction))
    assert info["session_id"] == "real-1"
    assert info["subkind"] == kind
    assert info["turn_index"] == 1 and info["is_new_turn"] is False


@pytest.mark.parametrize("instruction, kind", [(SUGGESTION, "suggestion"), (RECAP, "recap")])
def test_automatic_side_call_with_a_rewritten_history_reaches_the_main_session(instruction, kind):
    """cli 2.1.219: a fingerprint of its own, shared by every side call forked
    from the same rewrite. The header names the session and nothing claims
    the fingerprint, so each side call reaches the main line on its own."""
    correlator = Correlator()
    _hooked_main(correlator)

    first = correlator.correlate_round_trip(_automatic_rt("real-1", instruction, system="sys-rewritten"))
    second = correlator.correlate_round_trip(_btw_rt("real-1", system="sys-rewritten"))
    third = correlator.correlate_round_trip(_automatic_rt("real-1", instruction, system="sys-rewritten"))
    assert [(i["session_id"], i["subkind"]) for i in (first, second, third)] == [
        ("real-1", kind), ("real-1", "btw"), ("real-1", kind),
    ]
    assert not any(i["is_new_session"] for i in (first, second, third))


def test_automatic_side_call_leaves_the_pending_prompt_alone():
    """The suggestion fires as the turn ends, possibly after the user typed
    the next prompt: the prompt stays for the round trip that answers it."""
    correlator = Correlator()
    _hooked_main(correlator)
    correlator.correlate_hook(
        {"session_id": "real-1", "hook_event_name": "UserPromptSubmit", "prompt": "next"}
    )
    correlator.correlate_round_trip(_automatic_rt("real-1", SUGGESTION, system="other"))

    main = correlator.correlate_round_trip(_rt("real-1", "sys-2", "next"))
    assert main["session_id"] == "real-1"
    assert main["turn_index"] == 2


def test_automatic_side_call_fingerprint_is_not_restored_after_a_restart(tmp_path):
    from agentspy_server.store import Store

    store = Store(tmp_path / "t.db")
    store.upsert_session("real-1", started_at=1.0)
    store.insert_event(
        session_id="real-1", kind="hook", subkind="UserPromptSubmit", turn_index=1, ts_start=1.0,
        payload={"session_id": "real-1", "hook_event_name": "UserPromptSubmit", "prompt": "p"},
    )
    store.insert_event(
        session_id="real-1", kind="round_trip", subkind="recap", turn_index=1,
        ts_start=2.0, ts_end=3.0, payload=_automatic_rt("real-1", RECAP, system="sys-rewritten"),
    )

    correlator = Correlator()
    snap = store.rehydration_snapshot(0)
    correlator.rehydrate(snap["sessions"], snap["events"])
    other = correlator.correlate_round_trip(_rt("real-1", "sys-rewritten", "first prompt"))
    assert other["session_id"].startswith("syn-")
    store.close()


def _hooked_rt(session_id, messages, ts_start):
    return {
        "timing": {"ts_start": ts_start},
        "request": {
            "headers": {"x-claude-code-session-id": session_id},
            "body": {"system": "sys", "messages": messages},
        },
        "response": {"message": {"content": []}},
    }


def test_round_trip_overtaken_by_a_prompt_keeps_its_turn():
    """Rule 8, the shape measured on rt 4289: a round trip is recorded when its
    stream ends, and the prompt that cut it (sent while it was streaming) has
    already opened the next turn. It answered the previous turn and stays there;
    the next round trip, which carries the new prompt, opens the new one."""
    corr = Correlator()
    corr.correlate_hook(
        {"session_id": "s", "hook_event_name": "UserPromptSubmit", "prompt": "first"}, ts=100.0
    )
    msgs = [{"role": "user", "content": "first"}]
    assert corr.correlate_round_trip(_hooked_rt("s", msgs, 100.1))["session_id"] == "s"
    # the second round trip starts streaming at 110; the user sends a prompt
    # at 111.5; the cut stream reaches the collector at 113
    corr.correlate_hook(
        {"session_id": "s", "hook_event_name": "UserPromptSubmit", "prompt": "second"}, ts=111.5
    )
    cut = corr.correlate_round_trip(_hooked_rt("s", msgs, 110.0))
    assert cut["turn_index"] == 1
    after = corr.correlate_round_trip(
        _hooked_rt("s", [*msgs, {"role": "user", "content": "second"}], 113.2)
    )
    assert after["turn_index"] == 2


def test_rehydrated_correlator_still_knows_when_the_turn_opened(tmp_path):
    """The prompts' timestamps come back from the snapshot (a light column), so
    a cut stream recorded after a restart keeps its turn too."""
    from agentspy_server.store import Store

    store = Store(tmp_path / "rehy8.db")
    store.upsert_session("s", started_at=100.0, ended_at=111.5, live=True)
    for turn, ts in ((1, 100.0), (2, 111.5)):
        store.insert_event(
            session_id="s", kind="hook", subkind="UserPromptSubmit", turn_index=turn,
            ts_start=ts, ts_end=ts,
            payload={"session_id": "s", "hook_event_name": "UserPromptSubmit", "prompt": f"p{turn}"},
        )
    snap = store.rehydration_snapshot(0.0)
    corr = Correlator()
    corr.rehydrate(snap["sessions"], snap["events"])
    info = corr.correlate_round_trip(_hooked_rt("s", [{"role": "user", "content": "p1"}], 110.0))
    assert info["session_id"] == "s"
    assert info["turn_index"] == 1
