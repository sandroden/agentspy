import { describe, expect, it } from 'vitest'
import {
  DEFAULT_COMPARE_COUNT,
  MAX_COMPARE_COUNT,
  comparableRecent,
  parseCompareCount,
  touchRecent,
} from './recentSessions'

describe('touchRecent', () => {
  it('puts a new visit in front', () => {
    expect(touchRecent(['a', 'b'], 'c')).toEqual(['c', 'a', 'b'])
  })

  it('moves a revisited session to the front without duplicating it', () => {
    expect(touchRecent(['a', 'b', 'c'], 'c')).toEqual(['c', 'a', 'b'])
  })

  it('caps the list', () => {
    expect(touchRecent(['a', 'b', 'c'], 'd', 3)).toEqual(['d', 'a', 'b'])
  })
})

describe('comparableRecent', () => {
  const exists = (id: string) => id !== 'gone'

  it('takes the most recent visits, skipping the featured family and deleted sessions', () => {
    const list = ['featured', 'child', 'x', 'gone', 'y', 'z', 'w']
    expect(comparableRecent(list, 3, exists, new Set(['featured', 'child']))).toEqual(['x', 'y', 'z'])
  })

  it('returns fewer when there are not enough visits', () => {
    expect(comparableRecent(['featured', 'x'], 3, exists, new Set(['featured']))).toEqual(['x'])
  })
})

describe('parseCompareCount', () => {
  it('falls back to the default on missing or unusable values', () => {
    for (const raw of [null, '', 'abc', '0', '-2', '2.5']) {
      expect(parseCompareCount(raw)).toBe(DEFAULT_COMPARE_COUNT)
    }
  })

  it('accepts a positive integer, capped', () => {
    expect(parseCompareCount('5')).toBe(5)
    expect(parseCompareCount('99')).toBe(MAX_COMPARE_COUNT)
  })
})
