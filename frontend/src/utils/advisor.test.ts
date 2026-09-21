import { describe, it, expect } from 'vitest'
import type { AdvisorCall } from '../types'
import {
  advisorPassTokens,
  advisorResult,
  advisorTooltip,
  hasAdvisor,
  splitAdvisorResponse,
  usageIterations,
} from './advisor'

// event 2390 of the live DB: the whole context re-read uncached, advice encrypted
const call: AdvisorCall = {
  model: 'claude-opus-5',
  calls: 1,
  input_tokens: 97763,
  cache_read_tokens: 0,
  output_tokens: 3926,
  result: 'redacted',
}

describe('hasAdvisor', () => {
  it('reads the record the server puts on the round trip', () => {
    expect(hasAdvisor({ advisor: call })).toBe(true)
    expect(hasAdvisor({ advisor: null })).toBe(false)
    expect(hasAdvisor({})).toBe(false)
  })
})

describe('advisorTooltip', () => {
  it('say what was re-read, that it was uncached, and what was written', () => {
    expect(advisorTooltip(call)).toBe('advisor re-read 97.8k tokens (uncached) · wrote 3.9k')
  })

  it('do not claim "uncached" if a provider ever reports a cache read', () => {
    const cached = { ...call, input_tokens: 763, cache_read_tokens: 97000 }
    expect(advisorTooltip(cached)).toBe('advisor re-read 97.8k tokens (97.0k from cache) · wrote 3.9k')
  })
})

describe('usageIterations', () => {
  const iterations = [
    { type: 'message', input_tokens: 2, cache_read_input_tokens: 95199, cache_creation_input_tokens: 1263, output_tokens: 26 },
    { type: 'advisor_message', model: 'claude-opus-5', input_tokens: 97763, cache_read_input_tokens: 0, output_tokens: 3926 },
    { type: 'message', input_tokens: 2, cache_read_input_tokens: 96462, cache_creation_input_tokens: 958, output_tokens: 2278 },
  ]

  it('lists message → advisor_message → message with neutral token names', () => {
    const rows = usageIterations({ iterations })
    expect(rows.map((r) => r.type)).toEqual(['message', 'advisor_message', 'message'])
    expect(rows[1]).toEqual({
      type: 'advisor_message',
      model: 'claude-opus-5',
      input_tokens: 97763,
      cache_read_tokens: 0,
      cache_write_tokens: 0,
      output_tokens: 3926,
    })
    expect(rows[2].cache_read_tokens).toBe(96462)
  })

  it('sums the advisor pass(es) for the second donut', () => {
    expect(advisorPassTokens(usageIterations({ iterations }))).toEqual({
      model: 'claude-opus-5',
      calls: 1,
      input_tokens: 97763,
      cache_read_tokens: 0,
      cache_write_tokens: 0,
      output_tokens: 3926,
    })
    const twice = usageIterations({ iterations: [...iterations, iterations[1], iterations[2]] })
    expect(advisorPassTokens(twice)).toMatchObject({ calls: 2, input_tokens: 2 * 97763, output_tokens: 2 * 3926 })
    expect(advisorPassTokens(usageIterations({ iterations: [iterations[0], iterations[2]] }))).toBeNull()
    expect(advisorPassTokens([])).toBeNull()
  })

  it('is empty for an ordinary round trip: one iteration repeats the usage', () => {
    expect(usageIterations({ iterations: [iterations[0]] })).toEqual([])
    expect(usageIterations({})).toEqual([])
    expect(usageIterations(null)).toEqual([])
  })
})

describe('advisorResult', () => {
  it('returns the readable advice', () => {
    expect(advisorResult({ type: 'advisor_result', text: 'keep it small' })).toEqual({
      kind: 'readable',
      text: 'keep it small',
    })
  })

  it('reports only the size of an encrypted result', () => {
    expect(advisorResult({ type: 'advisor_redacted_result', encrypted_content: 'x'.repeat(3600) })).toEqual({
      kind: 'redacted',
      chars: 3600,
    })
  })

  it('accepts the content as a JSON string (seen in some payloads)', () => {
    expect(advisorResult(JSON.stringify({ type: 'advisor_result', text: 'ok' }))).toEqual({ kind: 'readable', text: 'ok' })
    expect(advisorResult('not json')).toEqual({ kind: 'unknown' })
    expect(advisorResult(undefined)).toEqual({ kind: 'unknown' })
  })
})

describe('splitAdvisorResponse', () => {
  const thinking = { type: 'thinking', thinking: '', signature: 'sig' }
  const text = (t: string) => ({ type: 'text', text: t })
  const call = (id: string) => ({ type: 'server_tool_use', id, name: 'advisor', input: {} })
  const result = (id: string, content: unknown) => ({ type: 'advisor_tool_result', tool_use_id: id, content })
  const bash = { type: 'tool_use', id: 'toolu_1', name: 'Bash', input: { command: 'ls' } }

  it('separates what Claude wrote before the call, the call, the result and what came after', () => {
    // event 1987 of the live DB
    const advice = { type: 'advisor_result', text: 'do not over-build' }
    const [x, ...rest] = splitAdvisorResponse([
      thinking, text('Ho il quadro completo.'), call('srv1'), result('srv1', advice), thinking, text('Procedo.'), bash,
    ])
    expect(rest).toEqual([])
    expect(x.before).toEqual([thinking, text('Ho il quadro completo.')])
    expect(x.call.id).toBe('srv1')
    expect(advisorResult(x.result?.content)).toEqual({ kind: 'readable', text: 'do not over-build' })
    expect(x.after).toEqual([thinking, text('Procedo.'), bash])
  })

  it('has nothing before when the call opens the response (event 2390), and takes a JSON-string result', () => {
    const redacted = JSON.stringify({ type: 'advisor_redacted_result', encrypted_content: 'EvsU' })
    const [x] = splitAdvisorResponse([call('srv1'), result('srv1', redacted), text('Lavoro completato.')])
    expect(x.before).toEqual([])
    expect(advisorResult(x.result?.content)).toEqual({ kind: 'redacted', chars: 4 })
    expect(x.after).toEqual([text('Lavoro completato.')])
  })

  it('is empty without an advisor call; another server tool is an ordinary block', () => {
    expect(splitAdvisorResponse([text('hi'), bash])).toEqual([])
    expect(splitAdvisorResponse(undefined)).toEqual([])
    const search = { type: 'server_tool_use', id: 'srv0', name: 'web_search', input: { query: 'x' } }
    const [x] = splitAdvisorResponse([search, call('srv1'), result('srv1', {})])
    expect(x.before).toEqual([search])
  })

  it('splits two calls: the blocks between them follow the first and precede the second', () => {
    const between = text('One more doubt.')
    const [a, b] = splitAdvisorResponse([
      text('First doubt.'), call('srv1'), result('srv1', {}), between, call('srv2'), result('srv2', {}), bash,
    ])
    expect(a.before).toEqual([text('First doubt.')])
    expect(a.after).toEqual([between])
    expect(b.before).toEqual([between])
    expect(b.after).toEqual([bash])
  })

  it('keeps a call whose result never came (cut stream), and does not pair a foreign result', () => {
    const [x] = splitAdvisorResponse([call('srv1')])
    expect(x.result).toBeNull()
    const [y] = splitAdvisorResponse([call('srv1'), result('other', {}), text('t')])
    expect(y.result).toBeNull()
    expect(y.after).toEqual([result('other', {}), text('t')]) // nothing is dropped
  })
})
