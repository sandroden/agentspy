"""OpenAI Responses wire format, translated without changing forwarded bytes."""
from __future__ import annotations

import codecs
import copy
import json
from collections import Counter

from .base import ProviderAdapter, StreamCollector
from .anthropic import analyze_request_body


def content_blocks(content):
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if content is not None and not isinstance(content, list):
        return [{"type": "unknown", "raw": content}]
    blocks = []
    for part in content if isinstance(content, list) else []:
        if not isinstance(part, dict):
            blocks.append({"type": "unknown", "raw": part})
        elif part.get("type") in ("input_text", "output_text", "summary_text", "text"):
            blocks.append({"type": "text", "text": part.get("text", "")})
        elif part.get("type") == "input_image":
            url = part.get("image_url", "")
            if isinstance(url, str) and url.startswith("data:") and ";base64," in url:
                media, data = url[5:].split(";base64,", 1)
                blocks.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": data}})
            else:
                blocks.append({"type": "image", "source": {"type": "url", "url": url}, "raw": part})
        else:
            blocks.append({"type": "unknown", "raw": part})
    return blocks


def item_message(item):
    """One Responses item -> a message in the display/correlation model."""
    if not isinstance(item, dict):
        return {"role": "unknown", "content": [{"type": "unknown", "raw": item}]}
    kind = item.get("type", "message")
    if kind == "message":
        return {"role": item.get("role", "user"), "content": content_blocks(item.get("content"))}
    if kind in ("function_call", "custom_tool_call"):
        args = item.get("arguments", item.get("input", ""))
        if kind == "function_call" and isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                pass
        return {"role": "assistant", "content": [{"type": "tool_use", "id": item.get("call_id", item.get("id")), "name": item.get("name"), "input": args}]}
    if kind in ("function_call_output", "custom_tool_call_output"):
        blocks = content_blocks(item.get("output"))
        # An all-text output is one string, as a tool_result is on the Anthropic
        # wire: the UI shows a string as text and a list as a JSON tree.
        if blocks and all(b.get("type") == "text" for b in blocks):
            blocks = "".join(b["text"] for b in blocks)
        return {"role": "user", "content": [{"type": "tool_result", "tool_use_id": item.get("call_id"), "content": blocks}]}
    if kind == "reasoning":
        blocks = [{"type": "thinking", "thinking": p.get("text", "")} for p in item.get("summary", []) if isinstance(p, dict)]
        # Encrypted reasoning is not readable text. Keep it visible as opaque data.
        if item.get("encrypted_content") or not blocks:
            blocks.append({"type": "unknown", "raw": item})
        return {"role": "assistant", "content": blocks}
    return {"role": "assistant", "content": [{"type": "unknown", "raw": item}]}


def flatten_tools(tools):
    """Tool definitions in the display model. Codex groups them in namespaces
    (``{"type": "namespace", "name": ..., "tools": [...]}``): the nested tools
    are listed one by one, the namespace kept as a field."""
    out = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        if tool.get("type") == "namespace":
            for nested in flatten_tools(tool.get("tools")):
                out.append({**nested, "namespace": tool.get("name")})
        else:
            out.append({**tool, "input_schema": tool.get("parameters", {})})
    return out


def normalize_request(body):
    items = body.get("input", [])
    if isinstance(items, str):
        items = [{"role": "user", "content": items}]
    items = items if isinstance(items, list) else []
    tools = flatten_tools(body.get("tools"))
    system = [b for b in content_blocks(body.get("instructions")) if b.get("text")]
    messages = []
    # In an incremental request a leading developer message is a turn of the
    # conversation (the instructions were sent with its predecessors).
    incremental = bool(body.get("previous_response_id") or body.get("conversation"))
    for item in items:
        # Observed with a ChatGPT login (CLI 0.155.1): no `tools` / `instructions`
        # fields, the tools come as an `additional_tools` input item and the
        # instructions as `developer` messages ahead of the conversation. They
        # are the request's tools and system, not turns of the conversation.
        if isinstance(item, dict) and item.get("type") == "additional_tools":
            tools.extend(flatten_tools(item.get("tools")))
        elif (not messages and not incremental and isinstance(item, dict)
              and item.get("type", "message") == "message"
              and item.get("role") in ("developer", "system")):
            system.extend(content_blocks(item.get("content")))
        else:
            messages.append(item_message(item))
    return {"model": body.get("model"), "stream": body.get("stream", False),
            "system": system, "messages": messages, "tools": tools,
            "context_status": "partial" if body.get("previous_response_id") or body.get("conversation") else "captured",
            "previous_response_id": body.get("previous_response_id")}


def response_summary(body):
    if not isinstance(body, dict):
        return {}
    blocks = [b for item in body.get("output", []) or [] for b in item_message(item)["content"]]
    status = body.get("status")
    error = body.get("error") or body.get("detail")
    stop = "tool_use" if any(b.get("type") == "tool_use" for b in blocks) else "end_turn"
    if status in ("failed", "cancelled", "incomplete", "in_progress", "queued") or error:
        stop = "error" if status == "failed" or error else status
    result = {"message": {"id": body.get("id"), "role": "assistant", "content": blocks},
              "usage": body.get("usage") or {}, "stop_reason": stop, "body": body}
    if error:
        result["error"] = error
    return result


class ResponsesCollector(StreamCollector):
    """SSE decoder; accepts arbitrarily split UTF-8, CRLF and partial outputs."""
    def __init__(self):
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.buffer = ""
        self.data = []
        self.response = {}
        self.items = {}
        self.counts = Counter()
        self.terminal = False
        self.error = None

    def feed(self, chunk):
        self.buffer += self.decoder.decode(chunk)
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            self._line(line.rstrip("\r"))

    def _line(self, line):
        if line.startswith("data:"):
            self.data.append(line[5:].lstrip(" "))
        elif not line and self.data:
            data, self.data = "\n".join(self.data), []
            if data == "[DONE]":
                return
            try:
                self.feed_event(json.loads(data))
            except (ValueError, TypeError):
                self.error = {"message": "Malformed Responses stream event"}

    def feed_event(self, event):
        if not isinstance(event, dict):
            return
        kind = event.get("type", "unknown")
        self.counts[kind] += 1
        if isinstance(event.get("response"), dict):
            self.response.update(copy.deepcopy(event["response"]))
        index = event.get("output_index", 0)
        if kind in ("response.output_item.added", "response.output_item.done"):
            self.items[index] = copy.deepcopy(event.get("item") or {})
        elif kind == "response.output_text.delta":
            item = self.items.setdefault(index, {"type": "message", "role": "assistant", "content": []})
            parts = item.setdefault("content", [])
            ci = event.get("content_index", 0)
            while len(parts) <= ci:
                parts.append({"type": "output_text", "text": ""})
            parts[ci]["text"] = parts[ci].get("text", "") + event.get("delta", "")
        elif kind == "response.reasoning_summary_text.delta":
            item = self.items.setdefault(index, {"type": "reasoning", "summary": []})
            parts = item.setdefault("summary", [])
            si = event.get("summary_index", 0)
            while len(parts) <= si:
                parts.append({"type": "summary_text", "text": ""})
            parts[si]["text"] += event.get("delta", "")
        elif kind in ("response.function_call_arguments.delta", "response.custom_tool_call_input.delta"):
            item = self.items.setdefault(index, {"type": "function_call"})
            key = "input" if "custom_tool" in kind else "arguments"
            item[key] = item.get(key, "") + event.get("delta", "")
        if kind in ("response.completed", "response.failed", "response.incomplete", "response.cancelled"):
            self.terminal = True
        if kind == "error":
            self.error = event
            self.terminal = True

    def finalize(self):
        self.buffer += self.decoder.decode(b"", final=True)
        if self.buffer:
            self._line(self.buffer.rstrip("\r"))
            self.buffer = ""
        self._line("")
        body = copy.deepcopy(self.response)
        if not body.get("output"):
            body["output"] = [self.items[i] for i in sorted(self.items)]
        result = {"type": "sse", **response_summary(body), "events_count": dict(self.counts)}
        if self.error:
            result.update(error=self.error, stop_reason="error")
        elif not self.terminal:
            result.update(stop_reason="interrupted", error={"message": "Stream ended before a terminal response event"})
        return result


class OpenAIResponsesAdapter(ProviderAdapter):
    name = "openai-responses"

    def is_model_call(self, path, body):
        return path.rstrip("/").endswith("/responses") and isinstance(body, dict)

    def normalize_request(self, body):
        return normalize_request(body)

    def prepare_record(self, record, lookup):
        request = record["request"]
        body = request["body"]
        view = normalize_request(body)
        previous = body.get("previous_response_id")
        if previous:
            prior = lookup(previous)
            if prior:
                from ..request_view import request_view
                older = request_view(prior)
                output = (prior.get("response", {}).get("body") or {}).get("output", [])
                view["messages"] = older.get("messages", []) + [item_message(i) for i in output] + view["messages"]
                # An incremental request repeats neither instructions nor tools.
                view["system"] = view["system"] or older.get("system", [])
                view["tools"] = view["tools"] or older.get("tools", [])
                view["context_status"] = "reconstructed" if older.get("context_status") in ("captured", "reconstructed") else "partial"
        request["normalized"] = view
        request["context_analysis"] = analyze_request_body(view)

    def analyze_request(self, body):
        return analyze_request_body(normalize_request(body))

    def is_streaming_response(self, path, body, status, content_type):
        # Observed on the ChatGPT Codex backend: successful SSE may omit
        # Content-Type. Explicit JSON errors must still use the JSON path.
        return super().is_streaming_response(path, body, status, content_type) or (
            not content_type and 200 <= status < 300 and self.is_model_call(path, body)
            and body.get("stream") is True
        )

    def stream_collector(self):
        return ResponsesCollector()

    def json_response_summary(self, body):
        return response_summary(body)

    def normalize_usage(self, usage):
        total = usage.get("input_tokens")
        cached = (usage.get("input_tokens_details") or {}).get("cached_tokens", 0)
        return {"input_tokens": max(0, total - cached) if total is not None else None,
                "cache_read_tokens": cached if total is not None else None,
                "cache_write_tokens": 0 if total is not None else None,
                "output_tokens": usage.get("output_tokens"),
                "cache_write_5m_tokens": None, "cache_write_1h_tokens": None}
