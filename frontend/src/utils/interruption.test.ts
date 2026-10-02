import { describe, it, expect } from 'vitest'
import {
  CUT,
  cutCause,
  interruptionLinks,
  isCutRoundTrip,
  markerAfter,
  rejectedTools,
  startedBlocks,
  whileWorkingText,
} from './interruption'
import type { EventSummary, InterruptionMarker, TruncatedStream } from '../types'

// Session 16d74db4 as recorded (times relative, turns after the migration):
// turn 3 asks for a Bash, the corrected prompt is sent while it runs (tool
// phase); in turn 4 the stream of 4289 is cut by the prompt that opens turn 5
// (generation phase).
type Ev = Pick<EventSummary, 'id' | 'kind' | 'subkind' | 'session_id' | 'ts_start' | 'duration_s' | 'turn_index'> & {
  truncated?: TruncatedStream | null
  interruption?: InterruptionMarker | null
  tool_use_ids?: string[]
}
const rt = (id: number, ts: number, dur: number, turn: number, extra: Partial<Ev> = {}): Ev => ({
  id, kind: 'round_trip', subkind: null, session_id: 's', ts_start: ts, duration_s: dur, turn_index: turn, ...extra,
})
const hook = (id: number, name: string, ts: number, turn: number): Ev => ({
  id, kind: 'hook', subkind: name, session_id: 's', ts_start: ts, duration_s: 0, turn_index: turn,
})
const TOOL: InterruptionMarker = {
  phase: 'tool', marker: '[Request interrupted by user for tool use]', rejected_tool_ids: ['toolu_A'], prompt: 'topic?',
}
const GEN: InterruptionMarker = {
  phase: 'generation', marker: '[Request interrupted by user]', rejected_tool_ids: [], prompt: 'my fault?',
}
const session: Ev[] = [
  hook(4280, 'UserPromptSubmit', 11.18, 3),
  rt(4282, 11.32, 5.17, 3, { tool_use_ids: ['toolu_A'] }),
  hook(4281, 'PreToolUse', 16.32, 3),
  hook(4283, 'UserPromptSubmit', 22.72, 4),
  rt(4285, 22.88, 9.12, 4, { interruption: TOOL, tool_use_ids: ['toolu_B'] }),
  rt(4287, 32.17, 4.02, 4, { tool_use_ids: ['toolu_C'] }),
  rt(4289, 36.33, 3.26, 4, { truncated: { closed_by: null, blocks: ['thinking'] } }),
  hook(4288, 'UserPromptSubmit', 37.78, 5),
  rt(4290, 39.72, 12.53, 5, { interruption: GEN }),
  rt(4292, 52.41, 2.5, 5, { subkind: 'suggestion', truncated: { closed_by: null, blocks: [] } }),
]

describe('interruptionLinks', () => {
  const links = interruptionLinks(session)

  it('ties the tool-phase marker to the round trip that asked for the tool', () => {
    const l = links.get(4285)!
    expect(l.previous?.id).toBe(4282)
    expect(l.cut).toBeNull()
    expect(l.rejectedIndexes).toEqual([0])
    expect(l.previousInterrupted).toBe(true)
    expect(l.prompt?.id).toBe(4283)
    expect(l.intoWorkS).toBeCloseTo(6.23, 1) // the tool ran ~6 s
    expect(l.whileWorking).toBe(true)
    expect(rejectedTools(links).get(4282)).toEqual([0])
  })

  it('ties the generation-phase marker to the cut stream, which the prompt overtook', () => {
    const l = links.get(4290)!
    expect(l.previous?.id).toBe(4289)
    expect(l.cut?.id).toBe(4289)
    expect(l.prompt?.id).toBe(4288)
    expect(l.intoWorkS).toBeCloseTo(1.45, 1)
    expect(l.whileWorking).toBe(true)
    expect(whileWorkingText(l)).toBe('✋ sent while Claude was working — 1.5 s into its answer')
  })

  it('does not claim "while working" for a prompt long after the last recorded step (rt 3891)', () => {
    const later = interruptionLinks([
      rt(3887, 0, 7.6, 4, { tool_use_ids: ['toolu_X'] }),
      hook(3889, 'UserPromptSubmit', 6480, 4),
      rt(3891, 6481, 30, 4, { interruption: { ...GEN, prompt: 'puoi procedere' } }),
    ]).get(3891)!
    expect(later.cut).toBeNull() // the cut round trip was not recorded
    expect(later.previousInterrupted).toBe(false) // 3887 is only the last one recorded
    expect(later.whileWorking).toBe(false)
    expect(whileWorkingText(later)).toBe('✋ sent after an interruption')
  })

  it('knows nothing of an interruption before the marker request is visible', () => {
    const before = session.filter((e) => (e.ts_start ?? 0) < 39)
    expect(interruptionLinks(before).size).toBe(1) // only the tool-phase one
    expect(cutCause(before.find((e) => e.id === 4289)!, interruptionLinks(before))).toBe('unknown')
  })
})

describe('cut round trips', () => {
  const links = interruptionLinks(session)

  it('is a main-line round trip with a truncated stream — not the cut suggestion', () => {
    expect(session.filter(isCutRoundTrip).map((e) => e.id)).toEqual([4289])
  })

  it('says who cut it: the recorded closer first, else the marker that follows', () => {
    const cut = session.find((e) => e.id === 4289)!
    expect(cutCause(cut, links)).toBe('you')
    expect(cutCause({ ...cut, id: 1, truncated: { closed_by: 'upstream_error', blocks: [] } }, links)).toBe('network')
    expect(cutCause({ ...cut, id: 1, truncated: { closed_by: 'client', blocks: [] } }, new Map())).toBe('you')
    expect(cutCause({ ...cut, id: 1 }, new Map())).toBe('unknown')
    expect(markerAfter(cut, links)?.id).toBe(4290)
  })

  it('never calls a cut stream a final answer', () => {
    for (const info of Object.values(CUT)) expect(info.outcome).not.toMatch(/final answer/i)
    expect(startedBlocks(['thinking'])).toBe('cut after it had started: thinking')
    expect(startedBlocks([])).toBe('cut before any content')
  })
})
