import { describe, it, expect } from 'vitest'
import {
  branchIndex,
  countSideCalls,
  isAutomaticSideCall,
  isInterruptedSideCall,
  isSideCall,
  mainLine,
  previousOnMainLine,
  SIDE_CALLS,
  sideCallCountParts,
  sideCallKind,
  sideCallReadTokens,
} from './sideCall'
import { normalizeUsage } from '../api/client'
import { landingRoundTrip } from './compaction'
import { mechanicalCaption } from './caption'
import { peakContext } from './usage'
import type { EventSummary, StatsItem } from '../types'

const ev = (id: number, ts: number, subkind: string | null = null, status: number | null = 200) => ({
  id,
  kind: 'round_trip' as const,
  subkind,
  status,
  ts_start: ts,
})

describe('sideCallKind', () => {
  it('reads the three kinds off the subkind, nothing else', () => {
    expect(sideCallKind({ subkind: 'btw' })).toBe('btw')
    expect(sideCallKind({ subkind: 'suggestion' })).toBe('suggestion')
    expect(sideCallKind({ subkind: 'recap' })).toBe('recap')
    expect(sideCallKind({ subkind: 'compaction' })).toBeNull()
    expect(sideCallKind({ subkind: 'suggestions' })).toBeNull() // the old session label, not a subkind
    expect(sideCallKind({})).toBeNull()
  })

  it('tells who starts them: the user (/btw) or Claude Code on its own', () => {
    expect(isAutomaticSideCall({ subkind: 'btw' })).toBe(false)
    expect(isAutomaticSideCall({ subkind: 'suggestion' })).toBe(true)
    expect(isAutomaticSideCall({ subkind: 'recap' })).toBe(true)
    expect(SIDE_CALLS.btw.startedBy).toBe('user')
    expect(SIDE_CALLS.suggestion.startedBy).toBe('claude-code')
    expect(SIDE_CALLS.recap.startedBy).toBe('claude-code')
    expect(isSideCall({ subkind: null })).toBe(false)
  })

  it('never says the answer re-enters the context', () => {
    for (const info of Object.values(SIDE_CALLS)) expect(info.out).toContain('never')
  })
})

describe('mainLine', () => {
  it('keeps everything but the side calls, compaction calls included', () => {
    const list = [ev(1, 1), ev(2, 2, 'btw'), ev(3, 3, 'compaction'), ev(4, 4, 'suggestion'), ev(5, 5, 'recap')]
    expect(mainLine(list).map((e) => e.id)).toEqual([1, 3])
  })
})

describe('counts', () => {
  it('counts per kind, a rejected attempt once with its retry', () => {
    // session 20103e96 of the live DB: 400 attempts followed by their retry
    const counts = countSideCalls([
      ev(2723, 1, 'suggestion', 400),
      ev(2724, 2, 'suggestion'),
      ev(2726, 3, 'recap', 400),
      ev(2727, 4, 'recap', 400),
      ev(2728, 5, 'recap'),
      ev(2729, 6),
      { kind: 'hook' as const, subkind: 'Stop', status: null },
    ])
    expect(counts).toEqual({ btw: 0, suggestion: 1, recap: 1 })
  })

  it('names the non-zero kinds in a fixed order', () => {
    expect(sideCallCountParts({ btw: 1, suggestion: 2, recap: 0 }).map((p) => p.text)).toEqual([
      '💬 1 side question',
      '🔮 2 suggestions',
    ])
    expect(sideCallCountParts({ btw: 0, suggestion: 0, recap: 1 }).map((p) => p.text)).toEqual(['🔁 1 recap'])
    expect(sideCallCountParts({ btw: 0, suggestion: 0, recap: 0 })).toEqual([])
  })
})

describe('isInterruptedSideCall', () => {
  // session 16d74db4: suggestion 4292 dropped by the client (HTTP 200, usage {}),
  // 4298 answered; a main round trip cut by the user (4289) is not a side call
  const raw = (input: number | null, cache: number | null = input) => ({
    input_tokens: input, cache_read_tokens: cache, cache_write_tokens: input,
  })

  it('is a side call that read nothing and has no stop reason', () => {
    expect(isInterruptedSideCall({ subkind: 'suggestion', status: 200, stop_reason: null, usage: raw(null) })).toBe(true)
    expect(isInterruptedSideCall({ subkind: 'suggestion', status: 200, stop_reason: 'end_turn', usage: raw(506, 83627) })).toBe(false)
    expect(isInterruptedSideCall({ subkind: null, status: 200, stop_reason: null, usage: raw(null) })).toBe(false)
    expect(isInterruptedSideCall({ subkind: 'recap', status: 400, stop_reason: null, usage: raw(null) })).toBe(false)
  })

  it('holds on the usage as the components get it: normalized to 0 by api/client', () => {
    const usage = normalizeUsage({ input_tokens: null, output_tokens: null, cache_read_tokens: null, cache_write_tokens: null })
    expect(usage.input_tokens).toBe(0)
    expect(isInterruptedSideCall({ subkind: 'suggestion', status: 200, stop_reason: null, usage })).toBe(true)
  })

  it('reads the stats shape too: no mark at 0 on the chart', () => {
    expect(isInterruptedSideCall({ subkind: 'suggestion', status: 200, ...raw(null) })).toBe(true)
    expect(isInterruptedSideCall({ subkind: 'suggestion', status: 200, ...raw(0) })).toBe(true)
    expect(isInterruptedSideCall({ subkind: 'suggestion', status: 200, ...raw(506, 83627) })).toBe(false)
  })

  it('is not counted among the answers', () => {
    const rt = (subkind: string, input: number, stop: string | null) => ({
      kind: 'round_trip' as const, subkind, status: 200, stop_reason: stop,
      usage: { input_tokens: input, output_tokens: 0, cache_read_tokens: input * 100, cache_write_tokens: 0 } as EventSummary['usage'],
    })
    expect(countSideCalls([rt('suggestion', 506, 'end_turn'), rt('suggestion', 0, null), rt('recap', 96, 'end_turn')]))
      .toEqual({ btw: 0, suggestion: 1, recap: 1 })
  })
})

describe('sideCallReadTokens', () => {
  it('weighs the reading, cache included; nothing for a failed attempt', () => {
    // rt 4229 of the live DB: a recap reading the whole context from cache
    expect(sideCallReadTokens({ input_tokens: 108, cache_read_tokens: 70482, cache_write_tokens: 0 })).toBe(
      '70.6k tokens, 70.5k from cache',
    )
    expect(sideCallReadTokens({ input_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0 })).toBeNull()
  })
})

describe('captions', () => {
  const rt = (subkind: string) => ({ kind: 'round_trip', subkind, tool_names: [] }) as unknown as EventSummary

  it('says who started each one', () => {
    expect(mechanicalCaption(rt('suggestion'))).toContain('Claude Code, on its own')
    expect(mechanicalCaption(rt('recap'))).toContain('Claude Code, on its own')
    expect(mechanicalCaption(rt('btw'))).toContain('You asked')
  })
})

describe('branchIndex', () => {
  it('is the last main round trip that started before the side call', () => {
    const main = [{ ts_start: 1 }, { ts_start: 5 }, { ts_start: 9 }]
    expect(branchIndex(main, 6)).toBe(1)
    expect(branchIndex(main, 0.5)).toBe(-1)
    expect(branchIndex(main, 20)).toBe(2)
    expect(branchIndex(main, null)).toBe(-1)
  })
})

describe('side calls stay out of the main context', () => {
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
    expect(peakContext([stat(1, 100), stat(2, 150, 'btw'), stat(3, 120), stat(4, 160, 'suggestion'), stat(5, 161, 'recap')])).toBe(120)
  })

  it('is not where a compaction lands', () => {
    const stats = [stat(1, 100, 'compaction'), stat(2, 150, 'btw'), stat(3, 150, 'recap'), stat(4, 20)]
    expect(landingRoundTrip(stats, 0.5)).toBe(3)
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

  it('skips the automatic side calls too', () => {
    // session 52ea4eab: main 4225, suggestion 4227, recap 4229, next main 4230
    const list = [rt(4225, 1), rt(4227, 2, 'suggestion'), rt(4229, 3, 'recap'), rt(4230, 4)]
    expect(previousOnMainLine(list, rt(4230, 4))?.id).toBe(4225)
    expect(previousOnMainLine(list, rt(4229, 3, 'recap'))?.id).toBe(4225)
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
