import { describe, it, expect } from 'vitest'
import {
  advisorCost,
  estimateCost,
  formatCost,
  pricingFor,
  seriesAdvisorCost,
  seriesCost,
  sessionCost,
  sumCosts,
} from './pricing'
import type { Session, StatsItem, Usage } from '../types'

describe('pricingFor', () => {
  it('maps each family to its tier', () => {
    expect(pricingFor('claude-sonnet-5')!.input).toBe(2)
    expect(pricingFor('claude-haiku-4-5')!.input).toBe(1)
    expect(pricingFor('claude-opus-4-8')!.input).toBe(5)
    expect(pricingFor('claude-fable-5-1')!.input).toBe(10)
  })

  it('an unknown model does not inherit Claude pricing', () => {
    expect(pricingFor('mystery-model')).toBeNull()
    expect(pricingFor(null)).toBeNull()
    expect(formatCost(null)).toBe('n/a')
  })

  it('an empty usage costs nothing even without known rates', () => {
    const empty: Usage = {
      input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0,
      cache_write_5m_tokens: null, cache_write_1h_tokens: null,
    }
    expect(estimateCost(empty, null)).toBe(0)
    expect(estimateCost({ ...empty, output_tokens: 1 }, null)).toBeNull()
  })

  it('prices OpenAI models by the longest matching id', () => {
    expect(pricingFor('gpt-6-astra')).toMatchObject({ input: 10, cache_read: 1, output: 50 })
    expect(pricingFor('gpt-5.4')!.input).toBe(2.5)
    expect(pricingFor('gpt-5.4-mini')!.input).toBe(0.75)
    expect(pricingFor('gpt-5.4-2026-03-05')!.input).toBe(2.5)
    expect(pricingFor('gpt-5.1-codex-max')!.input).toBe(1.25)
    expect(pricingFor('gpt-5.1-codex-mini')!.input).toBe(0.25)
    expect(pricingFor('openai/gpt-5-mini')!.output).toBe(2)
    // no cache write on OpenAI: a write, should one be reported, is plain input
    expect(pricingFor('o3')!.cache_write_1h).toBe(2)
  })

  it('an OpenAI model outside the list stays unavailable', () => {
    expect(pricingFor('gpt-5.5-pro')).toBeNull()
    expect(pricingFor('gpt-4o')).toBeNull()
    expect(pricingFor('gpt-test')).toBeNull()
  })

  it('separates the sonnet generations: 5 is cheaper than 4.x', () => {
    expect(pricingFor('claude-sonnet-4-6')!.input).toBe(3)
    expect(pricingFor('claude-sonnet-4-6')!.cache_read).toBe(0.3)
    expect(pricingFor('claude-sonnet-5')!.cache_read).toBe(0.2)
  })

  it('prices fable 5.1 cache reads at 0.025x the input, fable 5 at 0.1x', () => {
    // the only models that break the uniform 0.1x rule
    expect(pricingFor('claude-fable-5-1')!.cache_read).toBe(0.25)
    expect(pricingFor('claude-mythos-5-1')!.cache_read).toBe(0.25)
    expect(pricingFor('claude-fable-5')!.cache_read).toBe(1)
    // same base tier either way
    expect(pricingFor('claude-fable-5')!.input).toBe(10)
    expect(pricingFor('claude-fable-5')!.output).toBe(50)
  })

  it('prices opus 5.5 below the rest of the family, cache reads at 0.05x', () => {
    expect(pricingFor('claude-opus-5-5')).toEqual({
      input: 4, output: 20, cache_read: 0.2, cache_write_5m: 5, cache_write_1h: 8,
    })
    // the other Opus generations keep the family tier
    expect(pricingFor('claude-opus-5')!.input).toBe(5)
    expect(pricingFor('claude-opus-5-5-20260901')!.input).toBe(4)
  })

  it('prices the Kimi family off its Moonshot tier', () => {
    expect(pricingFor('kimi-k3')!.input).toBe(3)
    expect(pricingFor('kimi-k3')!.output).toBe(15)
    expect(pricingFor('kimi-k3')).not.toEqual(pricingFor('claude-opus-4-8'))
  })
})

describe('estimateCost', () => {
  // cache write with the TTL not reported by the provider: priced at the 5m tier
  const usage: Usage = {
    input_tokens: 1000,
    output_tokens: 200,
    cache_read_tokens: 10_000,
    cache_write_tokens: 500,
    cache_write_5m_tokens: null,
    cache_write_1h_tokens: null,
  }

  it('sums the four buckets at the model tier (dollars)', () => {
    // opus: 1000*5 + 200*25 + 10000*0.5 + 500*6.25 = 18125 µ$ = $0.018125
    expect(estimateCost(usage, 'claude-opus-4-8')).toBeCloseTo(0.018125, 9)
  })

  it('scales down for the cheaper sonnet tier', () => {
    // sonnet 5: 1000*2 + 200*10 + 10000*0.2 + 500*2.5 = 7250 µ$
    expect(estimateCost(usage, 'claude-sonnet-5')).toBeCloseTo(0.00725, 9)
    expect(estimateCost(usage, 'claude-sonnet-5')).toBeLessThan(
      estimateCost(usage, 'claude-opus-4-8')!
    )
  })

  it('makes the cheap cache read of fable 5.1 visible against fable 5', () => {
    // same tier apart from the cache read: 10000 * (1 - 0.25) = 7500 µ$ less
    const delta = estimateCost(usage, 'claude-fable-5')! - estimateCost(usage, 'claude-fable-5-1')!
    expect(delta).toBeCloseTo(0.0075, 9)
  })

  it('prices a 1h cache write at twice the input, a 5m one at 1.25x', () => {
    const base = { input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 1000 }
    const oneHour: Usage = { ...base, cache_write_5m_tokens: 0, cache_write_1h_tokens: 1000 }
    const fiveMin: Usage = { ...base, cache_write_5m_tokens: 1000, cache_write_1h_tokens: 0 }
    // opus input 5 µ$/token: 1h = 10, 5m = 6.25
    expect(estimateCost(oneHour, 'claude-opus-4-8')).toBeCloseTo(0.01, 9)
    expect(estimateCost(fiveMin, 'claude-opus-4-8')).toBeCloseTo(0.00625, 9)
    // the unreported tier stays at the cheaper price: it must not inflate
    expect(estimateCost({ ...base, cache_write_5m_tokens: null, cache_write_1h_tokens: null }, 'claude-opus-4-8'))
      .toBeCloseTo(0.00625, 9)
  })

  it('mixes the tiers within a single round trip', () => {
    const mixed: Usage = {
      input_tokens: 0,
      output_tokens: 0,
      cache_read_tokens: 0,
      cache_write_tokens: 1000,
      cache_write_5m_tokens: 400,
      cache_write_1h_tokens: 600,
    }
    // 400*6.25 + 600*10 = 8500 µ$
    expect(estimateCost(mixed, 'claude-opus-4-8')).toBeCloseTo(0.0085, 9)
  })

  it('zero usage costs nothing', () => {
    const empty: Usage = {
      input_tokens: 0,
      output_tokens: 0,
      cache_read_tokens: 0,
      cache_write_tokens: 0,
      cache_write_5m_tokens: 0,
      cache_write_1h_tokens: 0,
    }
    expect(estimateCost(empty, 'claude-opus-4-8')).toBe(0)
  })
})

describe('formatCost', () => {
  it('picks precision by scale', () => {
    expect(formatCost(0)).toBe('$0')
    expect(formatCost(-1)).toBe('$0')
    expect(formatCost(0.0001234)).toBe('$0.0001')
    expect(formatCost(0.018125)).toBe('$0.018')
    expect(formatCost(12.345)).toBe('$12.35')
  })
})

describe('advisor cost', () => {
  const stat = (partial: Partial<StatsItem>): StatsItem => ({
    event_id: 1, turn_index: 1, ts_start: 0, ttfb_s: null, duration_s: null, model: 'claude-sonnet-5',
    status: 200, input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0,
    cache_write_5m_tokens: null, cache_write_1h_tokens: null, system_chars: null, tools_chars: null,
    messages_chars: null, ...partial,
  })
  // event 2390 of the live DB
  const advisor = { model: 'claude-opus-5', calls: 1, input_tokens: 97763, cache_read_tokens: 0, output_tokens: 3926 }

  it('is the whole conversation at the full input price of the ADVISOR model, plus its output', () => {
    // 97,763 × $5/M + 3,926 × $25/M — not the $0.5/M of a cache read
    expect(advisorCost(advisor)).toBeCloseTo(0.488815 + 0.09815, 6)
    expect(advisorCost(null)).toBe(0)
  })

  it('uses an explicit fallback only for a missing model and preserves unknown prices', () => {
    const anonymous = { ...advisor, model: null }
    expect(advisorCost(anonymous, 'claude-sonnet-5')).toBeCloseTo((97763 * 2 + 3926 * 10) / 1e6, 6)
    expect(advisorCost(anonymous)).toBeNull()
    expect(advisorCost({ ...advisor, model: 'some-new-model' })).toBeNull()
  })

  it('would price a cached read as a cache read, should one ever appear', () => {
    const cached = { ...advisor, input_tokens: 763, cache_read_tokens: 97000 }
    expect(advisorCost(cached)).toBeCloseTo((763 * 5 + 97000 * 0.5 + 3926 * 25) / 1e6, 6)
  })

  it('is ADDED to the usage cost of a series, each at its own rates', () => {
    const plain = stat({ input_tokens: 1000, output_tokens: 100 })
    const withAdvisor = stat({ input_tokens: 1000, output_tokens: 100, advisor: { ...advisor, result: 'redacted' } })
    const usageOnly = seriesCost([plain, plain], 'claude-sonnet-5')
    expect(usageOnly).toBeCloseTo((2000 * 2 + 200 * 10) / 1e6, 9)
    expect(seriesAdvisorCost([plain, withAdvisor], 'claude-sonnet-5')).toBeCloseTo(advisorCost(advisor)!, 9)
    expect(seriesCost([plain, withAdvisor], 'claude-sonnet-5')).toBeCloseTo(usageOnly! + advisorCost(advisor)!, 9)
  })

  it('enters a session aggregate the same way, and tolerates an older collector', () => {
    const usage: Usage = {
      input_tokens: 1000, output_tokens: 100, cache_read_tokens: 0, cache_write_tokens: 0,
      cache_write_5m_tokens: 0, cache_write_1h_tokens: 0,
    }
    const session = { model: 'claude-sonnet-5', usage } as Session
    expect(sessionCost(session)).toBeCloseTo(estimateCost(usage, 'claude-sonnet-5')!, 9)
    expect(sessionCost({ ...session, advisor: [advisor, advisor] })).toBeCloseTo(
      estimateCost(usage, 'claude-sonnet-5')! + 2 * advisorCost(advisor)!, 9,
    )
  })

  it('keeps advisor and session totals unavailable when a model has no known rates', () => {
    const unknownAdvisor = { ...advisor, model: 'gpt-test' }
    const turn = stat({ advisor: { ...unknownAdvisor, result: 'redacted' } })
    expect(seriesAdvisorCost([turn], 'claude-sonnet-5')).toBeNull()
    expect(seriesCost([turn], 'claude-sonnet-5')).toBeNull()
    const usage: Usage = {
      input_tokens: 100, output_tokens: 10, cache_read_tokens: 0, cache_write_tokens: 0,
      cache_write_5m_tokens: null, cache_write_1h_tokens: null,
    }
    expect(sessionCost({ model: 'claude-sonnet-5', usage, advisor: [unknownAdvisor] } as Session)).toBeNull()
    expect(sessionCost({ model: 'gpt-test', usage, advisor: [advisor] } as Session)).toBeNull()
    expect(formatCost(seriesCost([turn], 'claude-sonnet-5'))).toBe('n/a')
  })
})

it('propagates unavailable prices through combined costs', () => {
  expect(sumCosts(1, null, 2)).toBeNull()
  expect(sumCosts(1, 2)).toBe(3)
  expect(sumCosts()).toBe(0)
})
