import { describe, it, expect } from 'vitest'
import { usageDonut } from './donut'

describe('usageDonut', () => {
  // event 2390 of the live DB: the same conversation, seen by the two models
  const firstPass = { input_tokens: 2, cache_read_tokens: 95199, cache_write_tokens: 1263, output_tokens: 2304 }
  const advisorPass = { input_tokens: 97763, cache_read_tokens: 0, cache_write_tokens: 0, output_tokens: 3926 }

  it('the main model reads its context from cache, the advisor reads none of it', () => {
    expect(usageDonut(firstPass)?.cachePct).toBe(99)
    expect(usageDonut(advisorPass)?.cachePct).toBe(0)
  })

  it('keeps the four buckets in a fixed order, so two donuts compare slice by slice', () => {
    const d = usageDonut(advisorPass)!
    expect(d.slices.map((s) => [s.key, s.value])).toEqual([
      ['cache_read', 0],
      ['cache_write', 0],
      ['input', 97763],
      ['output', 3926],
    ])
    expect(d.gradient).toContain('var(--c-llm) 0% 96.1')
    expect(d.gradient.startsWith('conic-gradient(var(--c-user) 0% 0%')).toBe(true)
  })

  it('the cache share is over the input context: the output does not dilute it', () => {
    expect(usageDonut({ input_tokens: 50, cache_read_tokens: 50, cache_write_tokens: 0, output_tokens: 900 })?.cachePct).toBe(50)
  })

  it('is null without tokens (failed call, missing usage) and ignores negatives', () => {
    expect(usageDonut({ input_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0, output_tokens: 0 })).toBeNull()
    expect(usageDonut(null)).toBeNull()
    expect(usageDonut({ input_tokens: -5, cache_read_tokens: 10, cache_write_tokens: 0, output_tokens: 0 })?.cachePct).toBe(100)
  })
})
