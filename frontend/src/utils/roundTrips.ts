/**
 * Failed round trips in a per-round-trip series.
 *
 * A call the API rejected (HTTP >= 400: 529 overloaded, 429 quota, …) carries
 * no usage. Plotted as it is, it reads as "the context dropped to 0": the
 * charts keep its slot on the X axis but draw it as an error mark, and break
 * the line around it. One definition, shared by the dashboard charts.
 */
import type { StatsItem } from '../types'

/** True for a round trip whose HTTP status says the call failed. */
export function isFailedRoundTrip(s: Pick<StatsItem, 'status'>): boolean {
  return s.status != null && s.status >= 400
}

/**
 * Indexes of the series split into runs of consecutive successful round trips:
 * one line (or area) per run, nothing drawn across a failed one.
 */
export function okRuns(stats: Pick<StatsItem, 'status'>[]): number[][] {
  const runs: number[][] = []
  let cur: number[] = []
  stats.forEach((s, i) => {
    if (isFailedRoundTrip(s)) {
      if (cur.length) runs.push(cur)
      cur = []
    } else {
      cur.push(i)
    }
  })
  if (cur.length) runs.push(cur)
  return runs
}

/**
 * Index of the successful round trip a failed one "hangs" from: the closest
 * one before it, otherwise the closest after; null when the whole series
 * failed. It gives the error mark a height that does not read as zero.
 */
export function anchorIndex(stats: Pick<StatsItem, 'status'>[], i: number): number | null {
  for (let j = i - 1; j >= 0; j--) if (!isFailedRoundTrip(stats[j])) return j
  for (let j = i + 1; j < stats.length; j++) if (!isFailedRoundTrip(stats[j])) return j
  return null
}
