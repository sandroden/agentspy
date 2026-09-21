"""Codex CLI conventions, observed on 0.155.1; Responses is a separate layer."""
import json
import re
from .base import AgentRuntime


class CodexRuntime(AgentRuntime):
    name = "codex"
    session_id_header = "thread-id"
    hook_user_prompt = "UserPromptSubmit"
    hook_pre_tool_use = "PreToolUse"
    hook_post_tool_use = "PostToolUse"
    hook_subagent_start = "SubagentStart"
    hook_subagent_stop = "SubagentStop"
    hook_stop = "Stop"
    native_child_sessions = True
    # Openings of the blocks Codex injects around the user's words.
    PREAMBLES = ("# AGENTS.md instructions for ", "<environment_context>",
                 "<permissions instructions>", "<recommended_plugins>", "<user_instructions>")

    def child_session_id(self, agent_id):
        return agent_id

    def is_session_end(self, name):
        return name == "SessionEnd" or super().is_session_end(name)

    def request_identity(self, record):
        headers = {k.lower(): v for k, v in (record.get("request", {}).get("headers") or {}).items()}
        try:
            meta = json.loads(headers.get("x-codex-turn-metadata", "{}"))
        except (ValueError, TypeError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        # On a reused WebSocket, handshake headers describe only its first turn.
        # Codex repeats current identifiers in each response.create frame.
        client = (record.get("request", {}).get("body") or {}).get("client_metadata") or {}
        if isinstance(client, dict):
            try:
                frame_meta = json.loads(client.get("x-codex-turn-metadata", "{}"))
            except (ValueError, TypeError):
                frame_meta = {}
            if isinstance(frame_meta, dict):
                meta.update(frame_meta)
            for key in ("thread_id", "session_id", "turn_id"):
                if isinstance(client.get(key), str) and client[key]:
                    meta[key] = client[key]
        sid = meta.get("thread_id") or meta.get("session_id") or headers.get("thread-id") or headers.get("session-id")
        body = record.get("request", {}).get("body") or {}
        kind = "warmup" if body.get("generate") is False else meta.get("request_kind")
        # Auxiliary calls must not inflate the user's conversation.
        if sid and kind and kind != "turn":
            return {"session_id": f"codex-service:{sid}:{kind}", "parent_session_id": sid,
                    "turn_id": meta.get("turn_id"), "service_kind": kind}
        return {"session_id": sid, "turn_id": meta.get("turn_id")} if sid else None

    def last_user_message(self, messages):
        for m in reversed(messages):
            if isinstance(m, dict) and m.get("role") == "user":
                blocks = m.get("content")
                if isinstance(blocks, list) and blocks and all(self.is_system_reminder(b.get("text", "")) for b in blocks if isinstance(b, dict)):
                    continue
                return m
        return None

    def is_system_reminder(self, text):
        return isinstance(text, str) and text.startswith(self.PREAMBLES)

    def tool_hint(self, name, tool_input):
        if isinstance(tool_input, str):
            return tool_input[:200]
        if isinstance(tool_input, dict):
            for key in ("cmd", "command", "path", "query", "message"):
                value = tool_input.get(key)
                if isinstance(value, str):
                    return " ".join(value.split())[:200]
        return ""

    def command_snippet(self, text):
        return None

    def _artifacts(self, body):
        if not isinstance(body, dict):
            return []
        out = []
        def add(kind, label, text, path=None):
            if text:
                out.append({"kind": kind, "label": label, "path": path, "chars": len(text),
                            "format": "markdown", "content": text, "images": []})
        system = body.get("system", [])
        if isinstance(system, str):
            system = [{"type": "text", "text": system}]
        # One entry per instruction block, named after its opening tag
        # (<skills_instructions>, <permissions instructions>...): what Codex
        # carries along is a stack of separately maintained blocks.
        for block in system:
            text = block.get("text", "") if isinstance(block, dict) else ""
            tag = re.match(r"<([A-Za-z][\w -]*)>", text)
            add("system", tag[1].replace("_", " ") if tag else "Instructions", text)
        image_count = 0
        for msg_index, msg in enumerate(body.get("messages", [])):
            content = msg.get("content", [])
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            for block in content:
                text = block.get("text", "")
                match = re.match(r"# AGENTS\.md instructions for ([^\n]+)", text)
                if match:
                    add("claude-md", "AGENTS.md", text, match[1].strip().rstrip("/") + "/AGENTS.md")
                elif msg.get("role") in ("system", "developer"):
                    add("system", f"{msg['role'].title()} instructions {msg_index + 1}", text)
                elif "<skill>" in text and "SKILL.md" in text:
                    add("skill", "Skill instructions", text)
                if block.get("type") == "image":
                    source = block.get("source", {})
                    # Only embed captured data URIs; never fetch external image URLs.
                    image_count += 1
                    label = f"Image {image_count}"
                    uri = f"data:{source.get('media_type', 'image/png')};base64,{source['data']}" if source.get("type") == "base64" else None
                    out.append({"kind": "image", "label": label, "path": None,
                                "chars": len(source.get("data", "")), "format": "image",
                                "content": None, "images": [uri] if uri else []})
        tools = body.get("tools", [])
        if tools:
            add("tools", "Tool definitions", json.dumps(tools, ensure_ascii=False))
            out[-1].update(format="json", count=len(tools))
        # The key is kind|path-or-label: a repeated label would hide an entry.
        seen = {}
        for a in out:
            key = (a["kind"], a["path"] or a["label"])
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > 1:
                a["label"] = f"{a['label']} ({seen[key]})"
        return out

    def extract_artifacts(self, body):
        return [{k: v for k, v in a.items() if k not in ("content", "format", "images")} for a in self._artifacts(body)]

    def extract_artifact_content(self, body, key):
        return next((a for a in self._artifacts(body) if f"{a['kind']}|{a['path'] or a['label']}" == key), None)
