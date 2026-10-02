"""Recognition of CLI service traffic.

The cases below are not invented: each corresponds to a shape actually measured
on the live DB (see the table in .okf/design/service-traffic.md). The negative
case is the important one — a real conversation shares its system prompt with
the suggestions, and must never end up labelled.
"""

import pytest

from agentspy_server.runtimes.claude_code import ClaudeCodeRuntime
from agentspy_server.store import Store

def title_of(store, session_id):
    """Title as recorded (Store exposes the sessions as a list)."""
    return next(s["title"] for s in store.get_sessions() if s["id"] == session_id)


BILLING = {"type": "text", "text": "x-anthropic-billing-header: cc_version=2.1.219.076;"}
SECURITY = "You are a security monitor for autonomous AI coding agents.\n\n## Context\n\n…"
CLAUDE_CODE = "You are Claude Code, Anthropic's official CLI for Claude.\n\n# Harness\n…"
AGENT_SDK = "You are a Claude agent, built on Anthropic's Claude Agent SDK.\n…"


def body(system=None, *, max_tokens=64000, stop=None, messages=None):
    """Request in the shape Claude Code sends: system as a list of blocks, with
    the billing header ALWAYS first — the prompt is never at offset 0."""
    out = {"max_tokens": max_tokens, "messages": messages or []}
    if system is not None:
        out["system"] = [BILLING, {"type": "text", "text": system}]
    if stop is not None:
        out["stop_sequences"] = stop
    return out


def user(text):
    return [{"role": "user", "content": [{"type": "text", "text": text}]}]


# The summary instruction as measured (cli 2.1.x): its own text block, opening
# with the "no tools" line, the task sentence ~380 characters in.
COMPACT_PROMPT = (
    "CRITICAL: Respond with TEXT ONLY. Do NOT call any tools.\n\n"
    + "- Do NOT use Read, Bash, Grep, Glob, Edit, Write, or ANY other tool.\n" * 5
    + "\nYour task is to create a detailed summary of the conversation so far, paying close"
    " attention to the user's explicit requests and your previous actions.\n…"
)


def compaction_messages(last_block, *, trailing_system=True):
    """History + the instruction appended to the LAST user message, after
    ``last_block`` (a tool_result for an auto-compact, the user's own text for a
    /compact); Claude Code then appends a role:"system" message."""
    messages = [
        {"role": "user", "content": [{"type": "text", "text": "first prompt"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
        {"role": "user", "content": [last_block, {"type": "text", "text": COMPACT_PROMPT}]},
    ]
    if trailing_system:
        messages.append({"role": "system", "content": "deferred tools reminder"})
    return messages


TOOL_RESULT = {"type": "tool_result", "tool_use_id": "toolu_1", "content": "done"}

HISTORY = [
    {"role": "user", "content": [{"type": "text", "text": "first prompt"}]},
    {"role": "assistant", "content": [{"type": "text", "text": "done"}]},
]
# The two instructions as measured (2026-10-02), verbatim but abridged.
SUGGESTION_PROMPT = (
    "[SUGGESTION MODE: Suggest what the user might naturally type next into Claude Code.]\n\n"
    "FIRST: Look at the user's recent messages and original request.\n\nYour job …"
)
RECAP_PROMPT = (
    "The user stepped away and is coming back. Recap in under 40 words, 1-2 plain"
    " sentences, no markdown. Lead with the overall goal and current task, then the one"
    " next action. …"
)


@pytest.mark.parametrize(
    "case, request_body, expected",
    [
        (
            "security stage 1: grades the harm, stops at the severity tag",
            body(SECURITY, max_tokens=64, stop=["</severity>"]),
            "security 1",
        ),
        (
            "security stage 2: weighs user intent, stops at the block tag",
            body(SECURITY, max_tokens=64, stop=["</block>"]),
            "security 2",
        ),
        (
            "security variant without a stop sequence: stays generic, not forced",
            body(SECURITY, max_tokens=8192),
            "security monitor",
        ),
        ("Agent SDK traffic", body(AGENT_SDK), "agent sdk"),
        ("probe: one output token", body(None, max_tokens=1, messages=user("quota")), "quota"),
        (
            "suggestion: same prompt as a conversation, told apart by the marker",
            body(CLAUDE_CODE, messages=user("[SUGGESTION MODE: Suggest what the user might…]")),
            "suggestion",
        ),
        (
            "recap: same prompt as a conversation, told apart by the marker",
            body(CLAUDE_CODE, messages=HISTORY + user(RECAP_PROMPT)),
            "recap",
        ),
        (
            "title generation: the conversation wrapped in <session>",
            body(CLAUDE_CODE, messages=user("<session>\nping\n</session>\n\nWrite the title in ita")),
            "title",
        ),
        (
            "real conversation: NOT service traffic",
            body(CLAUDE_CODE, messages=user("ping")),
            None,
        ),
        (
            "conversation merely mentioning the marker deep in the transcript",
            body(CLAUDE_CODE, messages=user("x" * 400 + "[SUGGESTION MODE")),
            None,
        ),
        (
            "compaction left in a synthetic session: named, not generic",
            body(CLAUDE_CODE, messages=compaction_messages(TOOL_RESULT)),
            "compaction",
        ),
        (
            "compaction of a history that holds a title marker: the last message wins",
            body(
                CLAUDE_CODE,
                messages=user("<session>\nping\n</session>") + compaction_messages(TOOL_RESULT),
            ),
            "compaction",
        ),
        ("system as a plain string", body(None, messages=[]) | {"system": SECURITY}, "security monitor"),
        ("malformed body", None, None),
        ("empty body", {}, None),
    ],
)
def test_service_label(case, request_body, expected):
    assert ClaudeCodeRuntime().service_label(request_body) == expected, case


@pytest.mark.parametrize(
    "case, messages, expected",
    [
        ("auto-compact: appended after a tool_result", compaction_messages(TOOL_RESULT), True),
        (
            "/compact: appended after the user's own text",
            compaction_messages({"type": "text", "text": "one more question"}, trailing_system=False),
            True,
        ),
        ("ordinary conversation", user("ping"), False),
        (
            "the instruction quoted in an OLDER message (a conversation about compaction)",
            compaction_messages(TOOL_RESULT, trailing_system=False)
            + [{"role": "assistant", "content": "…"}]
            + user("and now?"),
            False,
        ),
        (
            "the user pasting the prompt inside a longer message: it does not OPEN the block",
            user("x" * 400 + COMPACT_PROMPT),
            False,
        ),
        (
            "the opening line alone (other 'no tools' prompts share it)",
            user("CRITICAL: Respond with TEXT ONLY. Do NOT call any tools."),
            False,
        ),
        ("no messages", [], False),
    ],
)
def test_is_compaction(case, messages, expected):
    assert ClaudeCodeRuntime().is_compaction(body(CLAUDE_CODE, messages=messages)) is expected, case


def test_is_compaction_survives_a_malformed_body():
    runtime = ClaudeCodeRuntime()
    assert runtime.is_compaction(None) is False
    assert runtime.is_compaction({"messages": "nope"}) is False
    assert runtime.is_compaction({"messages": [{"role": "user", "content": None}]}) is False


def test_other_runtimes_have_no_compaction_call():
    """The base contract answers False: their traffic is correlated as before."""
    from agentspy_server.runtimes.opencode import OpencodeRuntime

    assert OpencodeRuntime().is_compaction(body(CLAUDE_CODE, messages=compaction_messages(TOOL_RESULT))) is False


def test_other_runtimes_may_ignore_the_question():
    """The base contract returns None: a runtime is not required to know."""
    from agentspy_server.runtimes.opencode import OpencodeRuntime

    assert OpencodeRuntime().service_label(body(SECURITY, stop=["</severity>"])) is None


# -- side question (/btw) ----------------------------------------------------

# The reminder as measured (abridged): a text block of the LAST user message
# opens with it. cli 2.1.282 sends the question as a block of its own, then a
# trailer; cli 2.1.219 writes the question after `</system-reminder>`, in the
# same block (and in a plain-string message once).
BTW_REMINDER = (
    "<system-reminder>This is a side question from the user. You must answer this question"
    " directly in a single response.\n\nIMPORTANT CONTEXT:\n- You are a separate, lightweight"
    " agent spawned to answer this one question\n…\n- You have NO tools available…"
    "</system-reminder>"
)


def btw_new(question="what did the fix change?"):
    """cli 2.1.282: reminder, question, trailer — three blocks."""
    return HISTORY + [{"role": "user", "content": [
        {"type": "text", "text": BTW_REMINDER + "\n\n"},
        {"type": "text", "text": question + "\n"},
        {"type": "text", "text": "Never consult the advisor tool."},
    ]}]


def btw_old(question="what is the problem?"):
    """cli 2.1.219: the question inside the reminder's block, after the
    user's previous text; Claude Code then appends a role:"system" message."""
    return HISTORY + [
        {"role": "user", "content": [
            {"type": "text", "text": "go on\n"},
            {"type": "text", "text": BTW_REMINDER + "\n\n" + question},
        ]},
        {"role": "system", "content": "deferred tools reminder"},
    ]


@pytest.mark.parametrize(
    "case, messages, expected, question",
    [
        ("cli 2.1.282: three blocks", btw_new(), True, "what did the fix change?"),
        ("cli 2.1.219: question after the reminder", btw_old(), True, "what is the problem?"),
        (
            "cli 2.1.219: plain-string message",
            HISTORY + [{"role": "user", "content": BTW_REMINDER + "\n\nhow will it show?"}],
            True,
            "how will it show?",
        ),
        (
            "the second side question: the first one sits in the history too",
            btw_new("first?") + [{"role": "assistant", "content": "answer"}] + btw_new("second?")[-1:],
            True,
            "second?",
        ),
        (
            "the reminder only in the HISTORY: the main line after an old-style thread",
            btw_new() + [{"role": "assistant", "content": "answer"}] + user("ordinary prompt"),
            False,
            None,
        ),
        (
            "a conversation about /btw quoting the reminder mid-block",
            user("x" * 400 + BTW_REMINDER),
            False,
            None,
        ),
        ("ordinary conversation", user("ping"), False, None),
        ("no messages", [], False, None),
    ],
)
def test_is_side_question(case, messages, expected, question):
    runtime = ClaudeCodeRuntime()
    request_body = body(CLAUDE_CODE, messages=messages)
    assert runtime.is_side_question(request_body) is expected, case
    assert runtime.side_question_text(request_body) == question, case


def test_is_side_question_survives_a_malformed_body():
    runtime = ClaudeCodeRuntime()
    for bad in (None, {"messages": "nope"}, {"messages": [{"role": "user", "content": None}]}):
        assert runtime.is_side_question(bad) is False
        assert runtime.side_question_text(bad) is None


def test_side_question_is_labelled_before_the_markers_of_its_history():
    """It carries the whole history, where a suggestion marker may sit: left in
    a synthetic session, it must read `btw`, not `suggestions`."""
    messages = user("[SUGGESTION MODE: Suggest what the user might…]") + btw_old()
    assert ClaudeCodeRuntime().service_label(body(CLAUDE_CODE, messages=messages)) == "btw"


# -- side calls: suggestion and recap -----------------------------------------


def automatic(prompt, *, plain=False):
    """The instruction as the LAST user message: a plain string up to cli
    2.1.219, a block followed by the advisor trailer from 2.1.276."""
    if plain:
        return HISTORY + [{"role": "user", "content": prompt}]
    return HISTORY + [{"role": "user", "content": [
        {"type": "text", "text": prompt},
        {"type": "text", "text": "Never consult the advisor tool."},
    ]}]


def monitor_transcript(at):
    """The security monitor grades a transcript sent as ITS last user message;
    measured on 136 round trips, the transcript quotes the suggestion marker
    (here: a tool call that edits the runtime). ``at`` = where it sits."""
    quoted = '{"Edit":{"file_path":"claude_code.py","adds":"_SUGGESTION_MARKER = \\"[SUGGESTION MODE\\""}}'
    blocks = [{"type": "text", "text": "<transcript>"}, {"type": "text", "text": quoted}]
    if at == "opening":  # never measured, the system prompt excludes it anyway
        blocks.append({"type": "text", "text": SUGGESTION_PROMPT})
    return [{"role": "user", "content": blocks}]


@pytest.mark.parametrize(
    "case, request_body, expected",
    [
        ("suggestion, cli 2.1.282: block + trailer", body(CLAUDE_CODE, messages=automatic(SUGGESTION_PROMPT)), "suggestion"),
        ("suggestion, cli 2.1.219: plain string", body(CLAUDE_CODE, messages=automatic(SUGGESTION_PROMPT, plain=True)), "suggestion"),
        ("recap, cli 2.1.282: block + trailer", body(CLAUDE_CODE, messages=automatic(RECAP_PROMPT)), "recap"),
        ("recap, cli 2.1.199: plain string", body(CLAUDE_CODE, messages=automatic(RECAP_PROMPT, plain=True)), "recap"),
        ("/btw: still the side question", body(CLAUDE_CODE, messages=btw_new()), "btw"),
        (
            "security monitor quoting the marker in the transcript it grades",
            body(SECURITY, max_tokens=64, stop=["</block>"], messages=monitor_transcript("quoted")),
            None,
        ),
        (
            "security monitor, even with a block opening with the marker",
            body(SECURITY, max_tokens=64, stop=["</severity>"], messages=monitor_transcript("opening")),
            None,
        ),
        (
            "the marker mid-block: a conversation about suggestions",
            body(CLAUDE_CODE, messages=user("look at this: " + SUGGESTION_PROMPT)),
            None,
        ),
        (
            "the marker in the HISTORY only: the main line after a suggestion",
            body(CLAUDE_CODE, messages=automatic(SUGGESTION_PROMPT)
                 + [{"role": "assistant", "content": "fix it"}] + user("ordinary prompt")),
            None,
        ),
        ("ordinary conversation", body(CLAUDE_CODE, messages=user("ping")), None),
        ("malformed body", None, None),
    ],
)
def test_side_call_kind(case, request_body, expected):
    runtime = ClaudeCodeRuntime()
    assert runtime.side_call_kind(request_body) == expected, case
    assert runtime.is_side_question(request_body) is (expected == "btw"), case
    if expected in ("suggestion", "recap"):
        assert runtime.side_question_text(request_body) is None, case


def test_security_monitor_quoting_the_marker_keeps_its_label():
    request_body = body(SECURITY, max_tokens=64, stop=["</block>"], messages=monitor_transcript("opening"))
    assert ClaudeCodeRuntime().service_label(request_body) == "security 2"


def test_other_runtimes_have_no_side_question():
    from agentspy_server.runtimes.opencode import OpencodeRuntime

    assert OpencodeRuntime().is_side_question(body(CLAUDE_CODE, messages=btw_new())) is False
    assert OpencodeRuntime().side_question_text(body(CLAUDE_CODE, messages=btw_new())) is None
    assert OpencodeRuntime().side_call_kind(body(CLAUDE_CODE, messages=automatic(RECAP_PROMPT))) is None


# -- persistence: the label must not regress -------------------------------


def _round_trip(store, session_id, request_body, ts):
    store.insert_event(
        session_id=session_id,
        kind="round_trip",
        turn_index=1,
        ts_start=ts,
        ts_end=ts + 1,
        payload={"request": {"body": request_body}, "response": {}},
    )


def test_weak_title_never_overwrites_a_recognized_one(tmp_path):
    """The marker is not on every round trip (measured: 11 of 13): the generic
    label must not drag the session back."""
    store = Store(tmp_path / "weak.db")
    store.upsert_session("syn-1", title="suggestions", started_at=1.0)
    store.upsert_session("syn-1", title="service", title_weak=True, started_at=2.0)
    assert title_of(store, "syn-1") == "suggestions"

    # a strong title still wins, otherwise the label could never be corrected
    store.upsert_session("syn-1", title="security 1", started_at=3.0)
    assert title_of(store, "syn-1") == "security 1"
    store.close()


def test_weak_title_fills_an_empty_field(tmp_path):
    store = Store(tmp_path / "fill.db")
    store.upsert_session("syn-2", started_at=1.0)
    store.upsert_session("syn-2", title="service", title_weak=True, started_at=2.0)
    assert title_of(store, "syn-2") == "service"
    store.close()


def test_backfill_relabels_existing_sessions(tmp_path):
    """Sessions already recorded as generic are relabelled at startup, reading
    the payload that has always held the discriminant."""
    db = tmp_path / "backfill.db"
    store = Store(db)
    store.upsert_session("syn-3", title="service", started_at=1.0)
    # first round trip unrecognizable, the second carries the marker: scanning
    # in order, the session must still end up labelled
    _round_trip(store, "syn-3", body(CLAUDE_CODE, messages=user("no marker here")), 1.0)
    _round_trip(store, "syn-3", body(CLAUDE_CODE, messages=user("[SUGGESTION MODE: …]")), 2.0)
    store.upsert_session("syn-4", title="service", started_at=1.0)
    _round_trip(store, "syn-4", body(SECURITY, max_tokens=64, stop=["</block>"]), 1.0)
    # a real session must be left alone
    store.upsert_session("real", tag="demo", started_at=1.0)
    _round_trip(store, "real", body(CLAUDE_CODE, messages=user("ping")), 1.0)
    store.close()

    reopened = Store(db)  # the migration runs on open
    assert title_of(reopened, "syn-3") == "suggestion"
    assert title_of(reopened, "syn-4") == "security 2"
    assert title_of(reopened, "real") is None
    reopened.close()

    # idempotent: reopening changes nothing
    again = Store(db)
    assert title_of(again, "syn-3") == "suggestion"
    again.close()


def test_backfill_renames_the_obsolete_suggestions_label(tmp_path):
    """`suggestions` named a session by any suggestion marker in its history:
    a session left with its side calls (no parent row to move them to) is
    named by the first one, as ingest would name it today."""
    db = tmp_path / "obsolete.db"
    store = Store(db)
    store.upsert_session("syn-7", title="suggestions", started_at=1.0)
    _round_trip(store, "syn-7", body(CLAUDE_CODE, messages=automatic(RECAP_PROMPT, plain=True)), 1.0)
    _round_trip(store, "syn-7", body(CLAUDE_CODE, messages=automatic(SUGGESTION_PROMPT, plain=True)), 2.0)
    store._conn.execute("PRAGMA user_version = 2")  # as left by the /btw-only scan
    store._conn.commit()
    store.close()

    reopened = Store(db)
    assert title_of(reopened, "syn-7") == "recap"
    assert {e["subkind"] for e in reopened.get_session_events("syn-7")} == {"recap", "suggestion"}
    reopened.close()


@pytest.mark.parametrize("order", ["generic first", "specific first"])
def test_family_label_never_wins_over_the_stage(tmp_path, order):
    """Measured on the live DB: a monitor session holds 43 round trips at
    `</block>` PLUS one with no stop sequence. The family-only label must not
    make the name depend on which one is scanned first."""
    db = tmp_path / f"family-{order.replace(' ', '-')}.db"
    store = Store(db)
    store.upsert_session("syn-6", title="service", started_at=1.0)
    variants = [
        body(SECURITY, max_tokens=8192),  # family only: "security monitor"
        body(SECURITY, max_tokens=64, stop=["</block>"]),  # the stage
    ]
    if order == "specific first":
        variants.reverse()
    for i, request_body in enumerate(variants):
        _round_trip(store, "syn-6", request_body, 1.0 + i)
    store.close()

    reopened = Store(db)
    assert title_of(reopened, "syn-6") == "security 2"
    reopened.close()


def test_ingest_and_backfill_agree_on_the_family_label(tmp_path):
    """Same rule on the live path: a weak family label fills the field but is
    then superseded by the stage, in either order."""
    store = Store(tmp_path / "ingest.db")
    store.upsert_session("syn-7", title="security monitor", title_weak=True, started_at=1.0)
    store.upsert_session("syn-7", title="security 2", started_at=2.0)
    assert title_of(store, "syn-7") == "security 2"

    store.upsert_session("syn-8", title="security 2", started_at=1.0)
    store.upsert_session("syn-8", title="security monitor", title_weak=True, started_at=2.0)
    assert title_of(store, "syn-8") == "security 2"
    store.close()


def test_backfill_survives_a_malformed_payload(tmp_path):
    """A non-JSON payload must not stop the migration (nor startup)."""
    db = tmp_path / "malformed.db"
    store = Store(db)
    store.upsert_session("syn-5", title="service", started_at=1.0)
    _round_trip(store, "syn-5", body(SECURITY, max_tokens=64, stop=["</severity>"]), 2.0)
    store.close()

    import sqlite3

    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO events (session_id, kind, ts_start, payload) VALUES (?,?,?,?)",
                 ("syn-5", "round_trip", 1.0, "not json at all"))
    conn.commit()
    conn.close()

    reopened = Store(db)
    assert title_of(reopened, "syn-5") == "security 1"
    reopened.close()
