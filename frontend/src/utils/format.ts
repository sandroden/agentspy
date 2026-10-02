/** Formatting of numbers/durations/times for the UI. */

export function formatTokens(n: number | null | undefined): string {
  const value = n ?? 0
  const abs = Math.abs(value)
  if (abs >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`
  if (abs >= 1_000) return `${(value / 1_000).toFixed(1)}k`
  return String(value)
}

/**
 * Duration in the coarsest unit that fits: ms, s with two decimals, then
 * "Xm SSs" and "Xh MMm SSs". The value is rounded to the unit's resolution
 * *before* picking the unit, so a carry moves up a unit instead of showing
 * an impossible value: 119.6 s is "2m 00s" (not "1m 60s"), 59.999 s is
 * "1m 00s" (not "60.00s"), 0.9996 s is "1.00s" (not "1000ms").
 */
export function formatDuration(s: number | null | undefined): string {
  if (s == null) return '—'
  const ms = Math.round(s * 1000)
  if (ms < 1000) return `${ms}ms`
  const cs = Math.round(s * 100)
  if (cs < 6000) return `${(cs / 100).toFixed(2)}s`
  const total = Math.round(s)
  const pad = (n: number) => String(n).padStart(2, '0')
  const seconds = total % 60
  const minutes = Math.floor(total / 60) % 60
  const hours = Math.floor(total / 3600)
  if (hours === 0) return `${minutes}m ${pad(seconds)}s`
  return `${hours}h ${pad(minutes)}m ${pad(seconds)}s`
}

/** Local HH:MM:SS time from an epoch timestamp in seconds. */
export function formatTime(ts: number | null | undefined): string {
  if (ts == null) return '--:--:--'
  const d = new Date(ts * 1000)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}
