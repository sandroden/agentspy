#!/usr/bin/env python3
"""Observe Codex lifecycle events without adding instructions or blocking work."""
import json
import os
import sys
import time
import urllib.request


def main():
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            return
        body = {"ts": time.time(), "tag": os.environ.get("AGENTSPY_TAG"), "payload": payload}
        url = os.environ.get("AGENTSPY_URL", "http://127.0.0.1:8085").rstrip("/")
        req = urllib.request.Request(url + "/ingest/hook", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=0.5):
            pass
    except Exception:
        if os.environ.get("AGENTSPY_DEBUG") == "1":
            print("agentspy: Codex hook delivery failed", file=sys.stderr)
    finally:
        # Stop/SubagentStop require JSON rather than plain stdout. Empty JSON
        # leaves the agent's behavior unchanged for every supported event.
        print("{}")


if __name__ == "__main__":
    main()
