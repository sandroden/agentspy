/**
 * Context compactions on the dashboard chart.
 *
 * Claude Code fires a `PreCompact` hook right before it summarizes the
 * conversation (`trigger`: "auto" when the window fills up, "manual" for
 * /compact); the next round trip restarts from the summary, so the context
 * drops. The event summaries carry the hook but not its `trigger`: that comes
 * from the event detail, hence the plain "compact" fallback.
 */
import type { StatsItem } from '../types'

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

/**
 * Index of the round trip a compaction lands before: the first one that started
 * after the hook. null when no round trip followed (nothing to mark yet).
 */
export function firstRoundTripAfter(stats: Pick<StatsItem, 'ts_start'>[], ts: number): number | null {
  const idx = stats.findIndex((s) => s.ts_start != null && s.ts_start > ts)
  return idx === -1 ? null : idx
}
