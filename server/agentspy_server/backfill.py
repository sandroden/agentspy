"""``agentspy-backfill``: builds the event summaries that are still missing.

Events recorded before the ``event_summaries`` table existed (or summarized by
an older ``SUMMARY_VERSION``) are otherwise summarized lazily, the first time
their session is listed. This command does it for the whole DB in one go: one
payload in memory at a time, commit in batches, safe to interrupt and re-run
(it resumes from what is still missing) and to run while the server is up.

``--check`` only reports: it is what ``just up`` runs after the start, so that
whoever upgrades from a version without summaries is told, with the command.
"""

from __future__ import annotations

import argparse
import sys
import time

from .store import Store, count_stale_summaries, default_db_path


def check(db_path: str) -> int:
    """Read-only report; silent when there is nothing to do. Never fails the
    caller (``just up``): a DB that cannot be read is not this command's news."""
    try:
        stale = count_stale_summaries(db_path)
    except Exception as exc:
        print(f"agentspy-backfill: cannot check {db_path}: {exc}", file=sys.stderr)
        return 0
    if stale:
        print(
            f"NOTE: {stale} events in {db_path} were recorded by a previous version and have"
            " no summary yet.\n"
            "  They are summarized on the fly the first time their session is opened, which"
            " is slow\n"
            "  on large sessions. To build them all now (a few seconds, safe with the"
            " collector up):\n\n"
            f"      cd server && uv run agentspy-backfill --db {db_path}\n"
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agentspy-backfill",
        description="Build the missing/outdated event summaries of an agentspy DB.",
    )
    parser.add_argument(
        "--db", default=None,
        help="path of the SQLite DB (default: $AGENTSPY_DB or ./agentspy.db)",
    )
    parser.add_argument("-q", "--quiet", action="store_true", help="no progress output")
    parser.add_argument(
        "--check", action="store_true",
        help="do not write: say how many events lack a summary, and how to build them",
    )
    args = parser.parse_args(argv)

    db_path = args.db or default_db_path()
    if args.check:
        return check(db_path)
    started = time.monotonic()

    def progress(done: int, total: int) -> None:
        if not args.quiet:
            print(f"\r{done}/{total} events", end="", file=sys.stderr, flush=True)

    store = Store(db_path)
    try:
        counts = store.backfill_summaries(progress)
    finally:
        store.close()
    if not args.quiet and counts["stale"]:
        print(file=sys.stderr)
    print(
        f"{db_path}: {counts['stale']} events to summarize, {counts['summarized']} done,"
        f" {counts['failed']} unreadable payloads, {time.monotonic() - started:.1f}s"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
