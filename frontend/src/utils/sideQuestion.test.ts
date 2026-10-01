import { describe, it, expect } from 'vitest'
import {
  branchIndex,
  isSideQuestion,
  mainLine,
  previousOnMainLine,
  sideQuestionInput,
  sideQuestionLabel,
  sideQuestionReadTokens,
  sideQuestionThread,
} from './sideQuestion'
import { landingRoundTrip } from './compaction'
import { peakContext } from './usage'
import type { StatsItem } from '../types'

const ev = (id: number, ts: number, subkind: string | null = null, status: number | null = 200) => ({
  id,
  kind: 'round_trip' as const,
  subkind,
  status,
  ts_start: ts,
})

describe('isSideQuestion / mainLine', () => {
  it('reads the subkind', () => {
    expect(isSideQuestion({ subkind: 'btw' })).toBe(true)
    expect(isSideQuestion({ subkind: 'compaction' })).toBe(false)
    expect(isSideQuestion({})).toBe(false)
  })

  it('keeps everything but the side questions, compaction calls included', () => {
    const list = [ev(1, 1), ev(2, 2, 'btw'), ev(3, 3, 'compaction')]
    expect(mainLine(list).map((e) => e.id)).toEqual([1, 3])
  })
})

describe('sideQuestionThread', () => {
  it('numbers the answered side questions and counts what each one reads', () => {
    // the July capture: a 400 attempt and its retry, twice; main round trips around
    const thread = sideQuestionThread([
      ev(10, 1),
      ev(3156, 2, 'btw', 400),
      ev(3160, 3, 'btw'),
      ev(11, 4),
      ev(3196, 5, 'btw', 400),
      ev(3206, 6, 'btw'),
      { id: 12, kind: 'hook' as const, subkind: 'SubagentStop', status: null, ts_start: 7 },
    ])
    expect([...thread.keys()]).toEqual([3156, 3160, 3196, 3206])
    expect(thread.get(3156)).toEqual({ ordinal: 1, earlier: 0, total: 2, failed: true })
    expect(thread.get(3160)).toEqual({ ordinal: 1, earlier: 0, total: 2, failed: false })
    expect(thread.get(3196)).toEqual({ ordinal: 2, earlier: 1, total: 2, failed: true })
    expect(thread.get(3206)).toEqual({ ordinal: 2, earlier: 1, total: 2, failed: false })
  })

  it('orders by time, not by arrival', () => {
    const thread = sideQuestionThread([ev(2, 20, 'btw'), ev(1, 10, 'btw')])
    expect(thread.get(1)?.ordinal).toBe(1)
    expect(thread.get(2)?.ordinal).toBe(2)
  })
})

describe('labels', () => {
  it('numbers only when the session has more than one', () => {
    expect(sideQuestionLabel(undefined)).toBe('side question')
    expect(sideQuestionLabel({ ordinal: 1, earlier: 0, total: 1, failed: false })).toBe('side question')
    expect(sideQuestionLabel({ ordinal: 2, earlier: 1, total: 2, failed: false })).toBe('side question #2')
  })

  it('names what the call reads', () => {
    expect(sideQuestionInput(0)).toBe('the main context')
    expect(sideQuestionInput(1)).toBe('the main context + 1 earlier side question')
    expect(sideQuestionInput(3)).toBe('the main context + 3 earlier side questions')
  })

  it('weighs the reading, cache included; nothing for a failed attempt', () => {
    // rt 4205 of the live DB
    expect(
      sideQuestionReadTokens({ input_tokens: 445, cache_read_tokens: 188366, cache_write_tokens: 590 }),
    ).toBe('189.4k tokens, 188.4k from cache')
    expect(sideQuestionReadTokens({ input_tokens: 10, cache_read_tokens: 0, cache_write_tokens: 0 })).toBe(
      '10 tokens, none from cache',
    )
    expect(sideQuestionReadTokens({ input_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0 })).toBeNull()
  })
})

describe('branchIndex', () => {
  it('is the last main round trip that started before the side question', () => {
    const main = [{ ts_start: 1 }, { ts_start: 5 }, { ts_start: 9 }]
    expect(branchIndex(main, 6)).toBe(1)
    expect(branchIndex(main, 0.5)).toBe(-1)
    expect(branchIndex(main, 20)).toBe(2)
    expect(branchIndex(main, null)).toBe(-1)
  })
})

describe('side questions stay out of the main context', () => {
  const stat = (ts: number, ctx: number, subkind: string | null = null): StatsItem =>
    ({
      event_id: ts,
      subkind,
      turn_index: 1,
      ts_start: ts,
      status: 200,
      input_tokens: ctx,
      output_tokens: 0,
      cache_read_tokens: 0,
      cache_write_tokens: 0,
    }) as StatsItem

  it('is not the peak context', () => {
    expect(peakContext([stat(1, 100), stat(2, 150, 'btw'), stat(3, 120)])).toBe(120)
  })

  it('is not where a compaction lands', () => {
    const stats = [stat(1, 100, 'compaction'), stat(2, 150, 'btw'), stat(3, 20)]
    expect(landingRoundTrip(stats, 0.5)).toBe(2)
  })
})

describe('previousOnMainLine', () => {
  const rt = (id: number, ts: number, subkind: string | null = null, session_id = 's') => ({
    id,
    kind: 'round_trip' as const,
    subkind,
    session_id,
    ts_start: ts,
  })
  // session ded55732: main 4203, side question 4205, main 4208
  const events = [
    rt(4203, 1),
    { id: 4204, kind: 'hook' as const, subkind: 'Stop', session_id: 's', ts_start: 2 },
    rt(4205, 3, 'btw'),
    rt(9, 3.5, null, 'other'),
    rt(4208, 4),
  ]

  it('skips the side question in between', () => {
    expect(previousOnMainLine(events, rt(4208, 4))?.id).toBe(4203)
  })

  it('compares a side question with the round trip it branched from', () => {
    expect(previousOnMainLine(events, rt(4205, 3, 'btw'))?.id).toBe(4203)
  })

  it('keeps the compaction call: a request of the main line', () => {
    expect(previousOnMainLine([rt(1, 1), rt(2, 2, 'compaction'), rt(3, 3)], rt(3, 3))?.id).toBe(2)
  })

  it('is null for the first round trip', () => {
    expect(previousOnMainLine(events, rt(4203, 1))).toBeNull()
  })
})
