/**
 * API cost estimate from actual tokens.
 *
 * Prices are expressed in micro-dollars per token (µ$/token), i.e.
 * dollars per million tokens: 5 µ$/token = $5/Mtoken. Didactic values
 * to compare the impact of strategies, not an official price list.
 */
import type { AdvisorTotals, Session, StatsItem, Usage } from '../types'
import { cacheWriteTiers } from './cache'
import { modelFamily } from './model'
import { aggregateUsage } from './usage'

export interface Pricing {
  /** µ$/token for new input. */
  input: number
  /** µ$/token for generated output. */
  output: number
  /** µ$/token for cache reads (cold part). */
  cache_read: number
  /** µ$/token for cache writes with the 5-minute TTL (1.25×input on Anthropic). */
  cache_write_5m: number
  /** µ$/token for cache writes with the 1-hour TTL (2×input on Anthropic). */
  cache_write_1h: number
}

/**
 * Per-generation rates, checked against the model id *before* the family
 * table below — inside the Anthropic families the tiers no longer match by
 * family alone. Same approach as `contextSizeFor()` in contextGauge.ts.
 *
 * Order matters: the more specific id wins (`fable-5-1` before `fable-5`).
 * Verified against platform.claude.com/docs/en/about-claude/pricing on
 * 2026-09-25.
 */
const VERSIONED: [RegExp, Pricing][] = [
  // Opus 5.5: cheaper than the Opus family row ($4/$20), and cache reads at
  // 0.05×input ($0.20/Mtoken) instead of the uniform 0.1×.
  [
    /opus-5-5\b/i,
    { input: 4, output: 20, cache_read: 0.2, cache_write_5m: 5, cache_write_1h: 8 },
  ],
  // Fable/Mythos 5.1: cache reads are billed at 0.025×input — with Opus 5.5
  // (0.05×) the only models that break the otherwise uniform 0.1× rule.
  [
    /(fable|mythos)-5-1\b/i,
    { input: 10, output: 50, cache_read: 0.25, cache_write_5m: 12.5, cache_write_1h: 20 },
  ],
  // Fable/Mythos 5: same tier as 5.1, but the standard 0.1× cache read.
  [
    /(fable|mythos)-5\b/i,
    { input: 10, output: 50, cache_read: 1, cache_write_5m: 12.5, cache_write_1h: 20 },
  ],
  // Sonnet 4.x (4, 4.5, 4.6) stayed on the older $3/$15 tier; Sonnet 5 is
  // cheaper and falls through to the family row.
  [
    /sonnet-4\b/i,
    { input: 3, output: 15, cache_read: 0.3, cache_write_5m: 3.75, cache_write_1h: 6 },
  ],
]

const PRICING: Record<string, Pricing> = {
  // Opus: reference baseline, unchanged from 4.5 to 5 (Opus 5.5 is cheaper,
  // see VERSIONED above).
  opus: { input: 5, output: 25, cache_read: 0.5, cache_write_5m: 6.25, cache_write_1h: 10 },
  // Sonnet: the Sonnet 5 tier ($2/$10, introductory at launch and confirmed as
  // the standard price — the increase to $3/$15 planned for 2026-09-01 was
  // cancelled). Sonnet 4.x keeps the older tier, see VERSIONED above.
  sonnet: { input: 2, output: 10, cache_read: 0.2, cache_write_5m: 2.5, cache_write_1h: 4 },
  // Haiku: cache_read = 0.1×input, cache writes 1.25×input (5m) / 2×input (1h).
  haiku: { input: 1, output: 5, cache_read: 0.1, cache_write_5m: 1.25, cache_write_1h: 2 },
  // Fable without a generation in the id: priced as the current one (5.1).
  fable: { input: 10, output: 50, cache_read: 0.25, cache_write_5m: 12.5, cache_write_1h: 20 },
  // GLM via OpenRouter (z-ai/glm-5.2, 2026-07): input $0.97/M, output $3.06/M,
  // cache read $0.18/M; cache writes are not billed separately there, so we
  // charge them as plain input at both tiers. NB family-level like the others:
  // the cheaper variants (glm-4.7-flash ≈ input $0.06/M) are overestimated here.
  glm: { input: 0.97, output: 3.06, cache_read: 0.18, cache_write_5m: 0.97, cache_write_1h: 0.97 },
  // Kimi via Moonshot (kimi-k3, 2026-07): flat list input $3/M, output $15/M,
  // cache hit (read) $0.30/M; cache writes are not billed separately, so we
  // charge them as plain input (same convention as glm). NB family-level: the
  // K2 variants (kimi-k2-thinking-turbo) are approximated at this tier.
  kimi: { input: 3, output: 15, cache_read: 0.3, cache_write_5m: 3, cache_write_1h: 3 },
}

/** OpenAI bills no cache write: cached input is a discounted read, the rest is
 *  plain input (same convention as glm/kimi for the write tiers). */
function openai(input: number, cached: number, output: number): Pricing {
  return { input, output, cache_read: cached, cache_write_5m: input, cache_write_1h: input }
}

/**
 * OpenAI standard-tier rates by model id ($/Mtoken: input, cached input,
 * output), read from developers.openai.com/api/docs/pricing on 2026-09-22.
 * With a ChatGPT login Codex is not billed per token: as for a Claude
 * subscription, the figure is the API-equivalent cost, for comparison.
 *
 * Matched by the longest id that is the model or a `-` prefix of it, so a dated
 * snapshot (`gpt-5.4-2026-03-05`) prices like its alias and `gpt-5-mini` does
 * not price like `gpt-5`. The `-pro` variants are left out (no cached rate,
 * never used by Codex): they stay `n/a` instead of inheriting the base rate.
 */
const OPENAI: Record<string, Pricing> = {
  'gpt-6-astra': openai(10, 1, 50),
  'gpt-5.6-sol': openai(4, 0.4, 20),
  'gpt-5.6-terra': openai(2, 0.2, 12),
  'gpt-5.6-luna': openai(0.2, 0.02, 1.2),
  'gpt-5.5': openai(5, 0.5, 30),
  'gpt-5.4': openai(2.5, 0.25, 15),
  'gpt-5.4-mini': openai(0.75, 0.075, 4.5),
  'gpt-5.4-nano': openai(0.2, 0.02, 1.25),
  'gpt-5.3-codex': openai(1.75, 0.175, 14),
  'gpt-5.2': openai(1.75, 0.175, 14),
  'gpt-5.1': openai(1.25, 0.125, 10),
  'gpt-5.1-codex-mini': openai(0.25, 0.025, 2),
  'gpt-5': openai(1.25, 0.125, 10),
  'gpt-5-mini': openai(0.25, 0.025, 2),
  'gpt-5-nano': openai(0.05, 0.005, 0.4),
  'gpt-4.1': openai(2, 0.5, 8),
  'gpt-4.1-mini': openai(0.4, 0.1, 1.6),
  'gpt-4.1-nano': openai(0.1, 0.025, 0.4),
  o3: openai(2, 0.5, 8),
  'o4-mini': openai(1.1, 0.275, 4.4),
}

function openaiPricing(model: string): Pricing | null {
  const id = model.toLowerCase().replace(/^.*\//, '')
  if (/-pro(-|$)/.test(id)) return null
  let best: string | null = null
  for (const key of Object.keys(OPENAI)) {
    if ((id === key || id.startsWith(key + '-')) && (!best || key.length > best.length)) best = key
  }
  return best ? OPENAI[best] : null
}

export function pricingFor(model: string | null | undefined): Pricing | null {
  if (model) {
    for (const [re, pricing] of VERSIONED) {
      if (re.test(model)) return pricing
    }
    if (modelFamily(model) === 'openai') return openaiPricing(model)
  }
  return PRICING[modelFamily(model)] ?? null
}

/**
 * Estimated cost in dollars for a given Usage and model.
 *
 * NB: the token columns carry *context occupancy* (the prompt as seen at
 * message_start), which is what the gauge and the fill charts need. On turns
 * with extended thinking the API bills a larger cache-read *throughput* (the
 * prompt re-read across passes, reported in message_delta); on those rare turns
 * the cost here is therefore approximated on the prompt size, slightly below the
 * billed figure. A deliberate trade-off for a didactic tool — see the
 * _PROMPT_USAGE_KEYS note in server/agentspy_server/providers/anthropic.py.
 *
 * A round trip that calls the advisor is the same case, with one exception:
 * the third pass (the main model re-reading the prompt after the advice, a
 * cache read) is throughput and stays out, but the advisor pass itself is NOT
 * in `usage` at all and is far too big to ignore — see `advisorCost`. Use
 * `seriesCost` / `sessionCost` for a total: they add the two.
 */
export function estimateCost(usage: Usage, model: string | null | undefined): number | null {
  const p = pricingFor(model)
  // Nothing to price costs nothing, whatever the rates: a session that has not
  // made a round trip yet (no model either) is $0, not n/a.
  if (!p) return Object.values(usage).some((v) => typeof v === 'number' && v > 0) ? null : 0
  const tiers = cacheWriteTiers(usage)
  const microDollars =
    usage.input_tokens * p.input +
    usage.output_tokens * p.output +
    usage.cache_read_tokens * p.cache_read +
    tiers.m5 * p.cache_write_5m +
    tiers.h1 * p.cache_write_1h +
    // TTL not reported by the provider: priced at the cheaper 5m tier, so an
    // unknown tier never inflates the estimate.
    tiers.unknown * p.cache_write_5m
  return microDollars / 1_000_000
}

/**
 * Estimated cost in dollars of advisor calls: a second model re-reads the whole
 * conversation as plain input — uncached, so at the full input price (cache
 * read 0 in every capture; priced as a cache read should it ever appear) — and
 * writes its advice as output. Priced at the ADVISOR's model, which need not be
 * the session's; missing identities may use the fallback, unknown rates stay unavailable.
 * Kept apart from `estimateCost`: these tokens are not in any Usage.
 */
export function advisorCost(
  a: AdvisorTotals | null | undefined,
  fallbackModel?: string | null,
): number | null {
  if (!a) return 0
  const p = pricingFor(a.model ?? fallbackModel)
  if (!p) return null
  return (a.input_tokens * p.input + a.cache_read_tokens * p.cache_read + a.output_tokens * p.output) / 1_000_000
}

/** The advisor's share of `seriesCost`, for the "of which advisor" lines. */
export function seriesAdvisorCost(list: StatsItem[], model: string | null | undefined): number | null {
  return sumCosts(...list.map((s) => advisorCost(s.advisor, s.model ?? model)))
}

/** Estimated cost of a series of round trips: their usage at the session's
 *  rates, plus the advisor calls made inside them at the advisor's. */
export function seriesCost(list: StatsItem[], model: string | null | undefined): number | null {
  return sumCosts(estimateCost(aggregateUsage(list), model), seriesAdvisorCost(list, model))
}

/** Estimated cost of a session aggregate (own usage + own advisor calls). */
export function sessionCost(s: Session, fallbackModel?: string | null): number | null {
  const model = s.model ?? fallbackModel
  return sumCosts(estimateCost(s.usage, model), ...(s.advisor ?? []).map((a) => advisorCost(a, model)))
}

/** Unknown rates must propagate through totals instead of looking free. */
export function sumCosts(...costs: (number | null)[]): number | null {
  if (costs.some((cost) => cost == null)) return null
  return costs.reduce<number>((sum, cost) => sum + cost!, 0)
}

/** Formats a cost in dollars with precision suited to its scale. */
export function formatCost(dollars: number | null): string {
  if (dollars == null) return 'n/a'

  if (dollars <= 0) return '$0'
  if (dollars < 0.01) return `$${dollars.toFixed(4)}`
  if (dollars < 1) return `$${dollars.toFixed(3)}`
  return `$${dollars.toFixed(2)}`
}
