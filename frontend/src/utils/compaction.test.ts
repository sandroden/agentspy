import { describe, it, expect } from 'vitest'
import { compactLabel, isCompactionCall, landingRoundTrip, lastCompactionCallAfter } from './compaction'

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

describe('isCompactionCall', () => {
  it('reads the subkind of the round trip', () => {
    expect(isCompactionCall({ subkind: 'compaction' })).toBe(true)
    expect(isCompactionCall({ subkind: null })).toBe(false)
    expect(isCompactionCall({})).toBe(false)
  })
})

describe('landingRoundTrip', () => {
  const rt = (ts_start: number | null, subkind: string | null = null, status: number | null = 200) => ({
    ts_start,
    subkind,
    status,
  })

  it('skips the compaction call: the marker goes on the segment after it', () => {
    // prompt → PreCompact (150) → compaction call → first round trip on the summary
    const stats = [rt(100), rt(160, 'compaction'), rt(300), rt(400)]
    expect(landingRoundTrip(stats, 150)).toBe(2)
  })

  it('without the call in the series it is the first round trip after the hook', () => {
    // data recorded before the call was recognized: it sits in a child session
    const stats = [rt(100), rt(200), rt(null), rt(300)]
    expect(landingRoundTrip(stats, 150)).toBe(1)
    expect(landingRoundTrip(stats, 200)).toBe(3)
  })

  it('skips a rejected compaction and its retry alike', () => {
    const stats = [rt(100), rt(160, 'compaction', 400), rt(165, 'compaction'), rt(300)]
    expect(landingRoundTrip(stats, 150)).toBe(3)
  })

  it('does not land on a failed round trip: it hangs at the old height', () => {
    const stats = [rt(100), rt(160, 'compaction'), rt(300, null, 529), rt(310)]
    expect(landingRoundTrip(stats, 150)).toBe(3)
  })

  it('is null while nothing has landed yet', () => {
    expect(landingRoundTrip([rt(100)], 150)).toBeNull() // hook just fired
    expect(landingRoundTrip([rt(100), rt(160, 'compaction')], 150)).toBeNull() // call in flight / done
    expect(landingRoundTrip([rt(100), rt(160, 'compaction', 400)], 150)).toBeNull() // rejected, no retry yet
    expect(landingRoundTrip([], 1)).toBeNull()
  })
})

describe('lastCompactionCallAfter', () => {
  const rt = (ts_start: number | null, subkind: string | null = null, status: number | null = 200) => ({
    ts_start,
    subkind,
    status,
  })

  it('is the successful call of a compaction nothing has landed from', () => {
    // a session that ended on its /compact: rejected once, then done
    const stats = [rt(100), rt(160, 'compaction', 400), rt(165, 'compaction')]
    expect(landingRoundTrip(stats, 150)).toBeNull()
    expect(lastCompactionCallAfter(stats, 150)).toBe(2)
  })

  it('ignores the calls of an earlier compaction, and rejected ones', () => {
    const stats = [rt(100, 'compaction'), rt(200), rt(260, 'compaction', 400)]
    expect(lastCompactionCallAfter(stats, 250)).toBeNull()
    expect(lastCompactionCallAfter([rt(100)], 150)).toBeNull()
  })
})
