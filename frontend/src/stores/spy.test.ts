import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { fetchEventDetail, fetchSessionEvents, fetchSessionStats } from '../api/client'
import type { EventSummary } from '../types'
import { useSpyStore } from './spy'

vi.mock('../api/client', async (importOriginal) => ({
  ...await importOriginal<typeof import('../api/client')>(),
  fetchEventDetail: vi.fn(),
  fetchSessionEvents: vi.fn(),
  fetchSessionStats: vi.fn(),
}))

function roundTrip(id: number): EventSummary {
  return {
    id, kind: 'round_trip', subkind: null, session_id: 'A',
    turn_index: 1, agent_id: null, ts_start: id,
    duration_s: null, ttfb_s: null, model: null, status: 200,
    stop_reason: null, tool_names: [], snippet: '', input_snippet: '',
    usage: {
      input_tokens: 0, output_tokens: 0, cache_read_tokens: 0,
      cache_write_tokens: 0, cache_write_5m_tokens: null,
      cache_write_1h_tokens: null,
    },
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.stubGlobal('localStorage', { getItem: () => null })
  vi.mocked(fetchEventDetail).mockReset().mockResolvedValue({ ...roundTrip(1), ts_end: null, payload: {} })
  vi.mocked(fetchSessionEvents).mockReset().mockResolvedValue([])
  vi.mocked(fetchSessionStats).mockReset().mockResolvedValue([])
})

afterEach(() => vi.unstubAllGlobals())

describe('stats loading', () => {
  it('shares one /stats request among concurrent callers for the same session', async () => {
    const spy = useSpyStore()
    const opened = spy.openSession('A')
    const again = Promise.all([spy.loadStatsFor('A', true), spy.loadStatsFor('A', true)])
    await Promise.all([opened, again])
    expect(fetchSessionStats).toHaveBeenCalledTimes(1)

    await spy.loadStatsFor('A', true)
    expect(fetchSessionStats).toHaveBeenCalledTimes(2)
  })
})

describe('session selection', () => {
  it('explicitly opening a timeline selects it, even if it was already loaded', async () => {
    const spy = useSpyStore()
    await spy.openSession('A')
    expect(spy.featuredSessionId).toBe('A')
    spy.featuredSessionId = 'B'
    await spy.openSession('A')
    expect(spy.featuredSessionId).toBe('A')
    await spy.openSession('B')
    expect(spy.featuredSessionId).toBe('B')
    expect(spy.currentSessionId).toBe('B')
  })

  it.each(['A', 'B'])('reconnect refreshes the paused timeline without changing selection %s', async (selected) => {
    const spy = useSpyStore()
    spy.onWsMessage({ type: 'hello', sessions: [] })
    vi.mocked(fetchSessionEvents).mockResolvedValueOnce([roundTrip(1), roundTrip(2)])
    await spy.openSession('A')
    spy.setCursor(0)
    spy.featuredSessionId = selected

    vi.mocked(fetchSessionEvents).mockResolvedValueOnce([
      roundTrip(1), roundTrip(2), roundTrip(3),
    ])
    spy.onWsMessage({ type: 'hello', sessions: [] })

    await vi.waitFor(() => expect(spy.events.map((e) => e.id)).toEqual([1, 2, 3]))
    expect(fetchSessionEvents).toHaveBeenLastCalledWith('A')
    expect(fetchSessionStats).toHaveBeenLastCalledWith('A')
    expect(spy.currentSessionId).toBe('A')
    expect(spy.featuredSessionId).toBe(selected)
    expect(spy.live).toBe(false)
    expect(spy.cursorEvent?.id).toBe(1)
  })

  it('re-entering the open timeline keeps the paused round trip; another session resets to live', async () => {
    const spy = useSpyStore()
    vi.mocked(fetchSessionEvents).mockResolvedValueOnce([roundTrip(1), roundTrip(2), roundTrip(3)])
    await spy.openSession('A')
    spy.setCursor(0)
    expect([spy.live, spy.cursorEvent?.id]).toEqual([false, 1])

    // back from the dashboard, with a round trip recorded meanwhile
    vi.mocked(fetchSessionEvents).mockResolvedValueOnce([
      roundTrip(1), roundTrip(2), roundTrip(3), roundTrip(4),
    ])
    await spy.openSession('A', true)
    expect([spy.live, spy.cursorEvent?.id]).toEqual([false, 1])

    // opening a different session stays a full reset to the live edge
    vi.mocked(fetchSessionEvents).mockResolvedValueOnce([roundTrip(5), roundTrip(6)])
    await spy.openSession('B')
    expect([spy.live, spy.cursorEvent?.id]).toEqual([true, 6])
  })
})

describe('detail focus', () => {
  it('the advisor sub-card selects the round trip AND its advisor pass; any other selection resets it', async () => {
    const spy = useSpyStore()
    await spy.select(1, 'advisor')
    expect([spy.selectedEventId, spy.detailFocus]).toEqual([1, 'advisor'])

    await spy.select(1) // the round trip card, or "inside round trip #n"
    expect([spy.selectedEventId, spy.detailFocus]).toEqual([1, null])

    await spy.select(1, 'advisor')
    spy.clearSelection()
    expect([spy.selectedEventId, spy.detailFocus]).toEqual([null, null])
    expect(fetchEventDetail).toHaveBeenCalledTimes(1) // one payload, two views of it
  })
})
