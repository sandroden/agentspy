import { describe, it, expect } from 'vitest'
import type { EventSummary } from '../types'
import { mechanicalCaption } from './caption'

const rt = (over: Partial<EventSummary>): EventSummary =>
  ({ kind: 'round_trip', subkind: null, tool_names: [], ...over }) as EventSummary

const advisor = {
  model: 'claude-opus-5',
  calls: 1,
  input_tokens: 97763,
  cache_read_tokens: 0,
  output_tokens: 3926,
  result: 'redacted' as const,
}

describe('mechanicalCaption', () => {
  it('describes the client tools of an ordinary round trip', () => {
    expect(mechanicalCaption(rt({ tool_names: ['Bash'] }))).toBe('Runs a shell command.')
    expect(mechanicalCaption(rt({}))).toBe('No tool this time — writes the answer directly.')
  })

  it('puts the advisor first: a server tool, absent from tool_names', () => {
    expect(mechanicalCaption(rt({ advisor, tool_names: ['Bash'] }))).toBe(
      'Consults the advisor first: a second model re-reads the whole conversation (its pass is the pink card). Runs a shell command.',
    )
    expect(mechanicalCaption(rt({ advisor }))).toContain('Then writes the answer, with no other tool.')
  })

  it('never calls a side question a final answer: it answers off the main line', () => {
    const caption = mechanicalCaption(rt({ subkind: 'btw' }))
    expect(caption).toContain('/btw')
    expect(caption).not.toContain('writes the answer directly')
  })
})
