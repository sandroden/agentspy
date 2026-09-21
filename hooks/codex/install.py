#!/usr/bin/env python3
"""Generate or merge AgentSpy hooks; no files are written without --output."""
import argparse
import json
from pathlib import Path
import shlex
import sys

EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
          "SubagentStart", "SubagentStop", "PreCompact", "PostCompact", "Stop",
          "Interrupt", "SessionEnd")


def merge_hooks(config, command):
    hooks = config.setdefault("hooks", {})
    for event in EVENTS:
        groups = hooks.setdefault(event, [])
        if any(h.get("command") == command for group in groups for h in group.get("hooks", [])):
            continue
        groups.append({"hooks": [{"type": "command", "command": command, "timeout": 1}]})
    return config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, help='merge into this hooks.json (existing hooks preserved)')
    args = parser.parse_args()
    script = Path(__file__).with_name('agentspy_hook.py').resolve()
    command = shlex.join([sys.executable, str(script)])
    config = json.loads(args.output.read_text()) if args.output and args.output.exists() else {}
    text = json.dumps(merge_hooks(config, command), indent=2) + '\n'
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text)
    else:
        print(text, end='')


if __name__ == '__main__':
    main()
