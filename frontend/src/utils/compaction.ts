/**
 * Context compactions on the dashboard chart.
 *
 * Claude Code fires a `PreCompact` hook right before it summarizes the
 * conversation (`trigger`: "auto" when the window fills up, "manual" for
 * /compact), then makes the compaction call — the whole history plus a summary
 * instruction, a round trip of the session flagged `subkind: 'compaction'` —
 * and the next round trip restarts from the summary, so the context drops. The
 * event summaries carry the hook but not its `trigger`: that comes from the
 * event detail, hence the plain "compact" fallback.
 */
import type { StatsItem } from '../types'
import { isFailedRoundTrip } from './roundTrips'
import { isSideCall } from './sideCall'

/** A compaction of the featured session: when it started and how to label it. */
export interface Compaction {
  ts: number
  label: string
}

/** Marker label from the PreCompact payload's `trigger` (unknown → "compact"). */
export function compactLabel(trigger: unknown): string {
  if (trigger === 'auto') return 'auto-compact'
  if (trigger === 'manual') return '/compact'
  return 'compact'
}

/** True for the call that summarizes the conversation (see the server's
 * `AgentRuntime.is_compaction`): a real point of the series, not an ordinary one. */
export function isCompactionCall(s: Pick<StatsItem, 'subkind'>): boolean {
  return s.subkind === 'compaction'
}

/**
 * Index of the round trip a compaction LANDS on: the first successful one after
 * the hook that is not the compaction call itself. The context falls on the
 * segment that ends there, so that is where the marker goes — between this
 * round trip and the one before it, which is the compaction call (the last of
 * them, when a rejected one was retried) or, on data where the call is not in
 * the series (recorded before it was recognized), the last round trip before
 * the hook. A failed round trip cannot be the landing: it has no usage and
 * hangs at the height of the point before it, so the segment towards it is
 * flat. Nor can a side call (/btw, suggestion, recap): it reads the context,
 * it is not a point of it. null while nothing has landed yet (live session, mid-compaction).
 */
export function landingRoundTrip(
  stats: Pick<StatsItem, 'ts_start' | 'subkind' | 'status'>[],
  ts: number,
): number | null {
  const idx = stats.findIndex(
    (s) =>
      s.ts_start != null &&
      s.ts_start > ts &&
      !isCompactionCall(s) &&
      !isFailedRoundTrip(s) &&
      !isSideCall(s),
  )
  return idx === -1 ? null : idx
}

/**
 * Index of the last successful compaction call after the hook, for the marker
 * of a compaction nothing has landed from: a session that ended on its
 * /compact, or a live one whose next prompt has not come yet. null when the
 * call is not in the series (in flight, rejected, or not recognized).
 */
export function lastCompactionCallAfter(
  stats: Pick<StatsItem, 'ts_start' | 'subkind' | 'status'>[],
  ts: number,
): number | null {
  for (let i = stats.length - 1; i >= 0; i--) {
    const s = stats[i]
    if (s.ts_start == null || s.ts_start <= ts) continue
    if (isCompactionCall(s) && !isFailedRoundTrip(s)) return i
  }
  return null
}
