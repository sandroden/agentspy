/**
 * Token totals of a series of round trips.
 *
 * Extracted from MetricCards because the player bar shows the same numbers in
 * compact form: one definition of "context", "consumed" and aggregated usage,
 * so the sticky pill and the cards can never disagree.
 */
import type { AdvisorTotals, StatsItem, Usage } from '../types'
import { mainLine } from './sideQuestion'

/** Tokens "in context" for a round trip: new input + cache read + cache write. */
export function contextTokens(s: StatsItem): number {
  return s.input_tokens + s.cache_read_tokens + s.cache_write_tokens
}

/**
 * Tokens the advisor call made inside a round trip read and wrote (0 without
 * one). They are in none of the usage fields: a second model re-reads the whole
 * conversation, so they are billed but are NOT context — `contextTokens`, the
 * gauge and the context chart never include them.
 */
export function advisorTokens(a: AdvisorTotals | null | undefined): number {
  return a ? a.input_tokens + a.cache_read_tokens + a.output_tokens : 0
}

/** Tokens consumed (contribution to the integral): context + output, plus what
 *  the advisor read and wrote — everything that round trip was billed for. */
export function consumedTokens(s: StatsItem): number {
  return contextTokens(s) + s.output_tokens + advisorTokens(s.advisor)
}

/** The advisor's share of `totalConsumed`, for the "of which advisor" lines. */
export function totalAdvisorTokens(list: StatsItem[]): number {
  return list.reduce((sum, s) => sum + advisorTokens(s.advisor), 0)
}

/** Total tokens of a session aggregate: its usage plus its advisor calls. */
export function sessionTokens(u: Usage, advisor?: AdvisorTotals[] | null): number {
  const own = u.input_tokens + u.output_tokens + u.cache_read_tokens + u.cache_write_tokens
  return (advisor ?? []).reduce((sum, a) => sum + advisorTokens(a), own)
}

/** Sums the usage of a series of round trips, cache-write tiers included: they
 *  drive the cost (1h = 2×input, 5m = 1.25×), see utils/cache.ts. */
export function aggregateUsage(list: StatsItem[]): Usage {
  return list.reduce<Usage>(
    (acc, s) => ({
      input_tokens: acc.input_tokens + s.input_tokens,
      output_tokens: acc.output_tokens + s.output_tokens,
      cache_read_tokens: acc.cache_read_tokens + s.cache_read_tokens,
      cache_write_tokens: acc.cache_write_tokens + s.cache_write_tokens,
      // summed as 0 when the tier is unreported: the unknown share stays
      // visible as the residual (cache_write - 5m - 1h)
      cache_write_5m_tokens: (acc.cache_write_5m_tokens ?? 0) + (s.cache_write_5m_tokens ?? 0),
      cache_write_1h_tokens: (acc.cache_write_1h_tokens ?? 0) + (s.cache_write_1h_tokens ?? 0),
    }),
    {
      input_tokens: 0,
      output_tokens: 0,
      cache_read_tokens: 0,
      cache_write_tokens: 0,
      cache_write_5m_tokens: 0,
      cache_write_1h_tokens: 0,
    }
  )
}

/** Total consumed tokens (the integral) of a series of round trips. */
export function totalConsumed(list: StatsItem[]): number {
  return list.reduce((sum, s) => sum + consumedTokens(s), 0)
}

/** Largest context seen across a series of round trips. Side questions (/btw)
 *  are left out: they read the main context (plus their own thread), they are
 *  not its occupancy — but they ARE billed, so `totalConsumed` keeps them. */
export function peakContext(list: StatsItem[]): number {
  const main = mainLine(list)
  return main.length ? Math.max(...main.map(contextTokens)) : 0
}
