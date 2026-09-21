import { describe, it, expect } from 'vitest'
import {
  advisorTokens,
  aggregateUsage,
  consumedTokens,
  contextTokens,
  peakContext,
  sessionTokens,
  totalAdvisorTokens,
  totalConsumed,
} from './usage'
import type { StatsItem } from '../types'

function rt(partial: Partial<StatsItem>): StatsItem {
  return {
    event_id: 1,
    turn_index: 1,
    ts_start: 0,
    ttfb_s: null,
    duration_s: null,
    model: 'claude-opus-4-8',
    status: 200,
    input_tokens: 0,
    output_tokens: 0,
    cache_read_tokens: 0,
    cache_write_tokens: 0,
    cache_write_5m_tokens: null,
    cache_write_1h_tokens: null,
    system_chars: null,
    tools_chars: null,
    messages_chars: null,
    ...partial,
  }
}

const A = rt({ event_id: 1, input_tokens: 100, output_tokens: 50, cache_read_tokens: 1000, cache_write_tokens: 200, cache_write_1h_tokens: 200, cache_write_5m_tokens: 0 })
const B = rt({ event_id: 2, input_tokens: 10, output_tokens: 500, cache_read_tokens: 3000, cache_write_tokens: 40, cache_write_5m_tokens: 40, cache_write_1h_tokens: 0 })

describe('token totals', () => {
  it('context = new input + cache read + cache write, consumed adds the output', () => {
    expect(contextTokens(A)).toBe(1300)
    expect(consumedTokens(A)).toBe(1350)
  })

  it('the integral sums the round trips', () => {
    expect(totalConsumed([A, B])).toBe(1350 + 3550)
  })

  it('the peak is the largest context, not the last one', () => {
    expect(peakContext([B, A])).toBe(3050)
    expect(peakContext([])).toBe(0)
  })

  it('aggregate keeps the cache-write tiers, which drive the cost', () => {
    const u = aggregateUsage([A, B])
    expect(u.cache_write_tokens).toBe(240)
    expect(u.cache_write_1h_tokens).toBe(200)
    expect(u.cache_write_5m_tokens).toBe(40)
  })

  it('an unreported tier does not become 5m: it stays the residual', () => {
    const u = aggregateUsage([rt({ cache_write_tokens: 120 })])
    expect(u.cache_write_5m_tokens).toBe(0)
    expect(u.cache_write_1h_tokens).toBe(0)
    expect(u.cache_write_tokens).toBe(120)
  })
})

describe('advisor tokens', () => {
  // event 2390 of the live DB: 97,763 read uncached + 3,926 written by the advisor
  const advisor = {
    model: 'claude-opus-5',
    calls: 1,
    input_tokens: 97763,
    cache_read_tokens: 0,
    output_tokens: 3926,
    result: 'redacted' as const,
  }
  const C = rt({ input_tokens: 2, cache_read_tokens: 95199, cache_write_tokens: 1263, output_tokens: 2304, advisor })

  it('are billed, so consumed — but never context', () => {
    expect(contextTokens(C)).toBe(96464)
    expect(peakContext([C])).toBe(96464)
    expect(consumedTokens(C)).toBe(96464 + 2304 + 101689)
    expect(totalConsumed([A, C])).toBe(1350 + 98768 + 101689)
  })

  it('stay a labelled share, out of the aggregated usage', () => {
    expect(totalAdvisorTokens([A, C, B])).toBe(101689)
    expect(totalAdvisorTokens([A, B])).toBe(0)
    expect(aggregateUsage([C]).input_tokens).toBe(2)
    expect(aggregateUsage([C]).output_tokens).toBe(2304)
  })

  it('enter a session total next to its usage', () => {
    const usage = aggregateUsage([C])
    expect(sessionTokens(usage)).toBe(98768)
    expect(sessionTokens(usage, [])).toBe(98768)
    expect(sessionTokens(usage, [advisor, { ...advisor, model: 'claude-opus-4-8' }])).toBe(98768 + 2 * 101689)
    expect(advisorTokens(null)).toBe(0)
  })
})
