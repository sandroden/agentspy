/**
 * Most-recently-visited sessions, newest first. "Visiting" = selecting a
 * session in either view. The dashboard's "compare" overlays the last few of
 * them: to compare with a session you go and look at it, which is what puts it
 * in the list — no need to load every session in the store.
 */

/** How many visits are remembered (the compare count is a smaller window on it). */
export const RECENT_LIMIT = 20
export const DEFAULT_COMPARE_COUNT = 3
export const MAX_COMPARE_COUNT = 8

/** `id` moved (or added) to the front; no duplicates; capped at `limit`. */
export function touchRecent(list: string[], id: string, limit = RECENT_LIMIT): string[] {
  return [id, ...list.filter((x) => x !== id)].slice(0, limit)
}

/**
 * The `count` most recent visits worth comparing with: still existing, and not
 * in `exclude` (the featured session and its descendants, already on the chart).
 */
export function comparableRecent(
  list: string[],
  count: number,
  exists: (id: string) => boolean,
  exclude: ReadonlySet<string>,
): string[] {
  return list.filter((id) => exists(id) && !exclude.has(id)).slice(0, Math.max(0, count))
}

/** Parses a persisted compare count; anything unusable falls back to the default. */
export function parseCompareCount(raw: string | null): number {
  const n = Number(raw)
  if (raw == null || raw === '' || !Number.isInteger(n) || n < 1) return DEFAULT_COMPARE_COUNT
  return Math.min(n, MAX_COMPARE_COUNT)
}
