import { describe, it, expect } from 'vitest'
import { compactLabel, firstRoundTripAfter } from './compaction'

describe('compactLabel', () => {
  it('names the trigger of the PreCompact hook', () => {
    expect(compactLabel('auto')).toBe('auto-compact')
    expect(compactLabel('manual')).toBe('/compact')
  })

  it('falls back to a plain label when the trigger is unknown', () => {
    expect(compactLabel(undefined)).toBe('compact')
    expect(compactLabel('whatever')).toBe('compact')
  })
})

describe('firstRoundTripAfter', () => {
  const stats = [{ ts_start: 100 }, { ts_start: 200 }, { ts_start: null }, { ts_start: 300 }]

  it('is the first round trip that started after the hook', () => {
    expect(firstRoundTripAfter(stats, 150)).toBe(1)
    expect(firstRoundTripAfter(stats, 200)).toBe(3)
  })

  it('is null when nothing followed the compaction', () => {
    expect(firstRoundTripAfter(stats, 300)).toBeNull()
    expect(firstRoundTripAfter([], 1)).toBeNull()
  })
})
