import { describe, it, expect } from 'vitest'
import { canonicalMessage, messageDelta } from './messageDelta'

const user = (text: string, extra: Record<string, unknown> = {}) => ({
  role: 'user',
  content: [{ type: 'text', text, ...extra }],
})

describe('canonicalMessage', () => {
  it('ignores cache_control at any depth', () => {
    const nested = {
      role: 'user',
      content: [
        {
          type: 'tool_result',
          tool_use_id: 't1',
          content: [{ type: 'text', text: 'out', cache_control: { type: 'ephemeral' } }],
          cache_control: { type: 'ephemeral', ttl: '1h' },
        },
      ],
    }
    const plain = {
      role: 'user',
      content: [{ type: 'tool_result', tool_use_id: 't1', content: [{ type: 'text', text: 'out' }] }],
    }
    expect(canonicalMessage(nested)).toBe(canonicalMessage(plain))
  })

  it('a string content equals its single text block', () => {
    expect(canonicalMessage({ role: 'system', content: 'hello' })).toBe(
      canonicalMessage({ role: 'system', content: [{ type: 'text', text: 'hello' }] }),
    )
  })

  it('a different text is a different message', () => {
    expect(canonicalMessage(user('a'))).not.toBe(canonicalMessage(user('b')))
  })
})

describe('messageDelta', () => {
  it('Claude Code moving the cache breakpoint is not a change of history', () => {
    const previous = { messages: [user('one', { cache_control: { type: 'ephemeral' } })] }
    const current = {
      messages: [user('one'), { role: 'assistant', content: [{ type: 'text', text: 'two' }] },
        user('three', { cache_control: { type: 'ephemeral' } })],
    }
    const d = messageDelta(previous, current)
    expect(d.comparable).toBe(true)
    expect(d.rewritten).toEqual([])
    expect(d.added).toHaveLength(2)
  })

  it('reports rewritten earlier messages and still gives the added tail', () => {
    const d = messageDelta(
      { messages: [user('date 07-30'), user('q')] },
      { messages: [user('date 07-31'), user('q'), user('new')] },
    )
    expect(d).toMatchObject({ comparable: true, rewritten: [0] })
    expect(d.added).toEqual([user('new')])
  })

  it('a shorter history (compaction, side call) is not comparable', () => {
    expect(messageDelta({ messages: [user('a'), user('b')] }, { messages: [user('summary')] }).comparable).toBe(false)
  })

  it('a partial context on either side is not comparable', () => {
    expect(messageDelta({ messages: [] }, { messages: [user('a')], context_status: 'partial' }).comparable).toBe(false)
    expect(messageDelta({ messages: [], context_status: 'partial' }, { messages: [user('a')] }).comparable).toBe(false)
  })

  it('a reconstructed context is comparable', () => {
    const d = messageDelta(
      { messages: [user('a')], context_status: 'reconstructed' },
      { messages: [user('a'), user('b')], context_status: 'reconstructed' },
    )
    expect(d.comparable).toBe(true)
    expect(d.added).toHaveLength(1)
  })

  it('no previous request → not comparable', () => {
    expect(messageDelta(null, { messages: [user('a')] }).comparable).toBe(false)
  })
})
