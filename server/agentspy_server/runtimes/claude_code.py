"""Claude Code runtime: the conventions specific to the Claude Code CLI.

Collects in one place the strings and parsers the rest of the system would
otherwise treat as hard-wired constants: hook names, session header, MCP bridge
key, tool-name → argument maps, slash-command parsing. The context artifact
inventory (regexes "Contents of…", "Called the X tool", etc.) lives in
``claude_code_artifacts`` and is exposed here as a method.
"""

from __future__ import annotations

from typing import Any

from .base import AgentRuntime
from .claude_code_artifacts import extract_artifact_content, extract_artifacts


# Opening words of the system prompts that identify service traffic. Matched as
# a prefix, so a revision of the body of the prompt does not break recognition.
_SECURITY_MONITOR_PREFIX = "You are a security monitor for autonomous AI coding agents"
_AGENT_SDK_PREFIX = "You are a Claude agent, built on Anthropic's Claude Agent SDK"

# Title generation shares the system prompt with a real conversation: the only
# discriminant is the marker in the messages. It wraps the conversation in
# <session>…</session> and then asks for the title (in the user's language, so
# the instruction that follows is not a stable marker — the wrapper is).
_TITLE_MARKER = "<session>"

# Two side calls the CLI starts ON ITS OWN, on the main line's request (same
# system, tools, model and session header) with an instruction as the LAST user
# message. Measured on the live DB (2026-10-02: 18 suggestions, 35 recaps, cli
# 2.1.199 → 2.1.282): the instruction OPENS the first text block of that
# message — a plain string up to cli 2.1.219, a block followed by
# `Never consult the advisor tool.` from 2.1.276. The suggestion predicts the
# user's next prompt, the recap summarizes where things stand (fired ~3 minutes
# after the turn's Stop: 25 of 28 within 180-220 s). The suggestion marker is also
# QUOTED by the security monitor, inside the transcript it grades (136 round
# trips): mid-block, never opening one — and that system prompt is excluded
# anyway.
_SUGGESTION_MARKER = "[SUGGESTION MODE"
_RECAP_MARKER = "The user stepped away and is coming back"

# The compaction call is the main conversation with a summary instruction
# appended, as a text block of its own, to the LAST user message. Both phrases
# must be there: the opening line alone is shared with other "no tools" prompts,
# the task sentence alone is what a user quoting the prompt would paste.
# Measured on the live DB (4 round trips, cli 2.1.x): the block opens with
# `CRITICAL: Respond with TEXT ONLY…` and the task sentence follows at ~380.
_COMPACTION_OPENING = "Respond with TEXT ONLY"
_COMPACTION_TASK = "Your task is to create a detailed summary of the conversation so far"

# The side question (`/btw`) is the main conversation with a reminder appended to
# the LAST user message, as a text block opening with this sentence, and then
# the question the user typed. Measured on the live DB (6 round trips,
# 2026-10-02): cli 2.1.219 writes the question in the same block, after
# `</system-reminder>`; cli 2.1.282 sends it as a block of its own, followed by
# a third block with the trailer below. The reminder says what the call is: "a
# separate, lightweight agent", "You have NO tools available", one response.
_SIDE_QUESTION_MARKER = "<system-reminder>This is a side question from the user"
_SIDE_QUESTION_TRAILER = "Never consult the advisor tool."
_REMINDER_CLOSE = "</system-reminder>"

# What Claude Code sends after the user interrupts it — Esc, or a prompt sent
# while it works (C-x C-s). The API never learns of the interruption when it
# happens: the marker rides in the NEXT request, as a text block of its own in
# the LAST user message, after the tool results and before the new prompt —
# one message, appended to the context like any other. Measured on the live DB
# (2026-10-02, 3 requests, cli 2.1.278 / 2.1.287): `[Request interrupted by
# user for tool use]` when a tool was running, its `tool_result` replaced by
# the rejection below (is_error, no output of the command); `[Request
# interrupted by user]` when Claude was writing, and then nothing of the cut
# answer comes back — the request is the previous one plus this message.
_INTERRUPTION_MARKER = "[Request interrupted by user"
_INTERRUPTION_TOOL_MARKER = "[Request interrupted by user for tool use]"
_TOOL_REJECTED = "The user doesn't want to"

# The marker opens its block; scanning the whole transcript (tens of thousands
# of characters per request) to find it elsewhere would cost more than it gives.
_MARKER_WINDOW = 200


def _system_starts_with(body: dict, prefix: str) -> bool:
    """True if a system block opens with ``prefix``.

    Checked block by block, not on their concatenation: Claude Code sends
    `system` as a list whose FIRST block is the billing header
    (`x-anthropic-billing-header: …`), so the prompt that identifies the
    traffic is never at offset 0. Also accepts the plain-string shape.
    """
    system = body.get("system")
    if isinstance(system, str):
        return system.startswith(prefix)
    if not isinstance(system, list):
        return False
    return any(
        isinstance(b, dict) and isinstance(b.get("text"), str) and b["text"].startswith(prefix)
        for b in system
    )


def _has_marker(body: dict, marker: str) -> bool:
    """True if a message block opens with ``marker`` (see _MARKER_WINDOW)."""
    for message in body.get("messages") or []:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        blocks = content if isinstance(content, list) else [content]
        for block in blocks:
            text = block.get("text") if isinstance(block, dict) else block
            if isinstance(text, str) and marker in text[:_MARKER_WINDOW]:
                return True
    return False


def _extract_tag(text: str, tag: str) -> str | None:
    open_t, close_t = f"<{tag}>", f"</{tag}>"
    i = text.find(open_t)
    if i == -1:
        return None
    j = text.find(close_t, i + len(open_t))
    if j == -1:
        return None
    return text[i + len(open_t) : j].strip()


class ClaudeCodeRuntime(AgentRuntime):
    name = "claude-code"

    # Claude Code (cli >= 2.x) sends this header on EVERY request with the
    # session id: it tells apart concurrent runs with the same first prompt.
    session_id_header = "x-claude-code-session-id"

    hook_user_prompt = "UserPromptSubmit"
    hook_pre_tool_use = "PreToolUse"
    hook_post_tool_use = "PostToolUse"
    hook_subagent_start = "SubagentStart"
    hook_subagent_stop = "SubagentStop"
    hook_stop = "Stop"
    hook_session_start = "SessionStart"
    hook_pre_compact = "PreCompact"
    compaction_hint = _COMPACTION_TASK
    # The suggestion and recap hints are the markers OPENING a JSON string, as
    # the store serializes payloads (``json.dumps`` default separators): the
    # same marker quoted inside another string has its quotes escaped and does
    # not match. Measured on the live DB (2026-10-02, 1524 round trips): the
    # bare markers let 421 payloads (684 MB) through to the JSON parser — the
    # security monitor's transcripts and the conversations about these calls
    # — these let 63 through, every side call among them.
    side_call_hints = (
        "This is a side question from the user",
        '": "' + _SUGGESTION_MARKER,
        '": "' + _RECAP_MARKER,
    )
    # The marker OPENING a JSON string, as for the suggestion: quoted inside
    # another string (a conversation about interruptions) its quotes are escaped.
    interruption_hint = '": "' + _INTERRUPTION_MARKER

    # The tool_use id of the API conversation travels in the params._meta of
    # the JSON-RPC tools/call towards the MCP servers.
    mcp_tool_use_id_key = "claudecode/toolUseId"

    system_reminder_prefix = "<system-reminder>"

    # The safety monitor without a stop sequence: the family is certain, the
    # stage is not. Measured: it coexists with the sharper variant in the same
    # session (43 round trips at `</block>` + 1 with no stop sequence), so
    # without this the label would depend on which one arrived first.
    generic_service_labels = frozenset({"security monitor"})

    def last_user_message(self, messages: list[Any]) -> dict | None:
        """Last message with role='user'. messages[-1] is NOT enough: Claude Code
        (cli >= 2.1) appends to the request a message with role='system' (e.g. the
        deferred tools reminder), which would mask the user prompt both from the
        binding via prompt and from the turn heuristic."""
        for m in reversed(messages):
            if isinstance(m, dict) and m.get("role") == "user":
                return m
        return None

    def tool_hint(self, name: str | None, tool_input: Any) -> str:
        """Compact hint of a tool call's argument, for the timeline badges: path
        for file tools, start of the command for Bash, url/query for the web
        tools, pattern for searches. Best-effort, empty string if not
        recognised."""
        if not isinstance(tool_input, dict):
            return ""
        try:
            for key in ("file_path", "notebook_path", "path"):
                v = tool_input.get(key)
                if isinstance(v, str) and v:
                    return v
            if name == "Bash":
                v = tool_input.get("command")
            elif name in ("Grep", "Glob"):
                v = tool_input.get("pattern")
            elif name == "WebFetch":
                v = tool_input.get("url")
            elif name == "WebSearch":
                v = tool_input.get("query")
            elif name in ("Task", "Agent"):
                v = tool_input.get("description") or tool_input.get("prompt")
            elif name == "Skill":
                v = tool_input.get("skill")
            else:
                # generic fallback (mcp__* included): the first string value
                v = next((x for x in tool_input.values() if isinstance(x, str) and x), None)
            if isinstance(v, str):
                v = " ".join(v.split())  # on one line
                return v[:200]
        except Exception:
            pass
        return ""

    def command_snippet(self, text: str) -> str | None:
        """If the text is the expansion of a slash-command / skill
        (`<command-name>…`), returns a clean `/name args` snippet instead of the
        wrapper XML + the injected SKILL.md. Otherwise None."""
        if "<command-name>" not in text:
            return None
        name = _extract_tag(text, "command-name")
        if not name:
            return None
        args = _extract_tag(text, "command-args") or ""
        return f"{name} {args}".strip()[:160]

    def is_compaction(self, body: Any) -> bool:
        """True for the call that summarizes the conversation (auto-compact or
        /compact).

        STATELESS on purpose, read off the request alone: the hooks around a
        compaction (PreCompact … SessionStart source=compact) arrive
        asynchronously, the proxy records a round trip when its response ENDS
        (~100 s later), and a failed compaction is retried — a state window
        opened and closed by hooks would be fragile on all three counts.

        Only the LAST user message is read, and only a text block that OPENS
        with the instruction: after a compaction the summary instruction is
        gone from the history, but a conversation *about* compaction (or a user
        pasting the prompt mid-message) carries the same sentences elsewhere.
        """
        if not isinstance(body, dict):
            return False
        messages = body.get("messages")
        if not isinstance(messages, list):
            return False
        last = self.last_user_message(messages)
        if last is None:
            return False
        content = last.get("content")
        blocks = content if isinstance(content, list) else [content]
        for block in blocks:
            if isinstance(block, dict):
                text = block.get("text") if block.get("type") == "text" else None
            else:
                text = block
            if (
                isinstance(text, str)
                and _COMPACTION_OPENING in text[:_MARKER_WINDOW]
                and _COMPACTION_TASK in text
            ):
                return True
        return False

    def _last_user_texts(self, body: Any) -> list[str]:
        """The text blocks of the last user message (a plain string counts as
        one block); [] for a malformed body."""
        if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
            return []
        last = self.last_user_message(body["messages"])
        if last is None:
            return []
        content = last.get("content")
        blocks = content if isinstance(content, list) else [content]
        texts = []
        for block in blocks:
            if isinstance(block, dict):
                text = block.get("text") if block.get("type") == "text" else None
            else:
                text = block
            if isinstance(text, str):
                texts.append(text)
        return texts

    def _side_call(self, body: Any) -> tuple[str, list[str]] | None:
        """The kind of side call and the text blocks of the last user message
        from its marker onwards, or None."""
        if not isinstance(body, dict) or _system_starts_with(body, _SECURITY_MONITOR_PREFIX):
            return None
        texts = self._last_user_texts(body)
        for i, text in enumerate(texts):
            if _SIDE_QUESTION_MARKER in text[:_MARKER_WINDOW]:
                return "btw", texts[i:]
            opening = text.lstrip()
            if opening.startswith(_SUGGESTION_MARKER):
                return "suggestion", texts[i:]
            if opening.startswith(_RECAP_MARKER):
                return "recap", texts[i:]
        return None

    def side_call_kind(self, body: Any) -> str | None:
        """``'btw'``, ``'suggestion'``, ``'recap'`` or None.

        Stateless and read off the LAST user message only, like
        ``is_compaction``: from the second side question of a session on, the
        earlier ones may sit in the history (the thread of side questions is
        replayed to the next one), and a conversation ABOUT these calls quotes
        their markers elsewhere. Only a block that OPENS with the marker counts
        (the `/btw` reminder within ``_MARKER_WINDOW``, as measured). The
        security monitor is excluded by its system prompt: the transcript it
        grades is its last user message, and it quotes the markers.
        """
        found = self._side_call(body)
        return found[0] if found else None

    def side_question_text(self, body: Any) -> str | None:
        """The question as the user typed it: what follows the reminder in its
        own block (cli 2.1.219) and the text blocks after it (cli 2.1.282),
        without the advisor trailer and other reminders. None when the request
        is not a side question or the question cannot be found."""
        found = self._side_call(body)
        if found is None or found[0] != "btw":
            return None
        tail = found[1]
        head = tail[0]
        close = head.find(_REMINDER_CLOSE)
        parts = [head[close + len(_REMINDER_CLOSE):] if close != -1 else ""]
        parts += [
            t for t in tail[1:]
            if t.strip() != _SIDE_QUESTION_TRAILER and not self.is_system_reminder(t.lstrip())
        ]
        question = "\n".join(p.strip() for p in parts if p.strip())
        return question or None

    def interruption(self, body: Any) -> dict | None:
        """What the LAST user message says of an interruption, or None.

        Read off the last user message only, like the side calls: once sent,
        the marker stays in the history of every later request. Only a text
        block that OPENS with the marker counts. Keys: ``phase`` — ``"tool"``
        (a tool was running) or ``"generation"`` (Claude was writing);
        ``marker``, the block as sent; ``rejected_tool_ids``, the tool calls
        whose ``tool_result`` in that message is the rejection (the command's
        output never reached the model); ``prompt``, what the user typed after
        the marker (reminders left out), None when nothing follows it.
        """
        if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
            return None
        if _system_starts_with(body, _SECURITY_MONITOR_PREFIX):
            return None  # its transcript is the last user message: it may quote one
        last = self.last_user_message(body["messages"])
        if last is None:
            return None
        content = last.get("content")
        blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
        marker_at = next(
            (
                i for i, b in enumerate(blocks)
                if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
                and b["text"].lstrip().startswith(_INTERRUPTION_MARKER)
            ),
            None,
        )
        if marker_at is None:
            return None
        marker = blocks[marker_at]["text"].strip()
        rejected = []
        for b in blocks[:marker_at]:
            if not (isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error")):
                continue
            result = b.get("content")
            if isinstance(result, list):
                result = " ".join(
                    x.get("text", "") for x in result if isinstance(x, dict) and x.get("type") == "text"
                )
            if isinstance(result, str) and result.lstrip().startswith(_TOOL_REJECTED) and b.get("tool_use_id"):
                rejected.append(b["tool_use_id"])
        typed = []
        for b in blocks[marker_at + 1:]:
            text = b.get("text") if isinstance(b, dict) and b.get("type") == "text" else None
            if isinstance(text, str) and text.strip() and not self.is_system_reminder(text.lstrip()):
                typed.append(text.strip())
        # the marker block may carry the prompt itself, after the bracket
        rest = marker[marker.find("]") + 1:].strip() if "]" in marker else ""
        if rest:
            marker = marker[: marker.find("]") + 1]
            typed.insert(0, rest)
        return {
            "phase": "tool" if marker.startswith(_INTERRUPTION_TOOL_MARKER) else "generation",
            "marker": marker,
            "rejected_tool_ids": rejected,
            "prompt": "\n".join(typed)[:500] or None,
        }

    def service_label(self, body: Any) -> str | None:
        """Which piece of CLI machinery this request belongs to.

        Every discriminant below was read off the live DB, never guessed: see
        the table in the OKF note (/design/service-traffic.md). The order
        matters — the safety monitor is recognized by its own system prompt,
        while title generation runs on the SAME `You are Claude Code…` prompt
        as a real conversation and is only told apart by the marker in the
        messages. The compaction and the side calls come before it: they are
        read off the last user message only, while the title marker is
        searched in the WHOLE history — which those calls carry in full.
        """
        if not isinstance(body, dict):
            return None

        if _system_starts_with(body, _SECURITY_MONITOR_PREFIX):
            # Two-stage design, stated by the prompt itself: stage 1 grades the
            # harm of the action alone and stops at </severity>; stage 2 weighs
            # user intent and stops at </block>. A variant with no stop sequence
            # stays generic rather than being forced into one of the two.
            stops = body.get("stop_sequences") or []
            if "</severity>" in stops:
                return "security 1"
            if "</block>" in stops:
                return "security 2"
            return "security monitor"

        if _system_starts_with(body, _AGENT_SDK_PREFIX):
            return "agent sdk"

        # A single output token: the CLI is not asking for text, it is probing
        # (the message body is literally "quota").
        if body.get("max_tokens") == 1:
            return "quota"

        # A safety net: a compaction under a hooked parent is attributed to
        # that parent (see Correlator.correlate_round_trip) and never gets a
        # title. What reaches this line is the label backfill, on calls
        # recorded before that rule, and live the retry of a call recorded
        # while its parent was not yet known via hooks.
        if self.is_compaction(body):
            return "compaction"

        # Same reason, same place: a side call (`btw`, `suggestion`, `recap`)
        # carries the whole history, where the title marker may well sit. It is
        # attributed to the session it reads; this label names a call that
        # could not be. It replaces the old `suggestions`, which searched the
        # WHOLE history for the suggestion marker: a session it named held
        # suggestions, recaps and side questions alike (one rewritten history,
        # one fingerprint — cli 2.1.219).
        side = self.side_call_kind(body)
        if side:
            return side

        if _has_marker(body, _TITLE_MARKER):
            return "title"

        # Everything else stays unrecognized ON PURPOSE: a synthetic session not
        # yet bound to its parent carries a normal conversation, byte for byte,
        # and inventing a label for it would be worse than the generic one.
        return None

    def extract_artifacts(self, body: Any) -> list[dict[str, Any]]:
        return extract_artifacts(body)

    def extract_artifact_content(self, body: Any, key: str) -> dict[str, Any] | None:
        return extract_artifact_content(body, key)
