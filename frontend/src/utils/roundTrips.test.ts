import { describe, it, expect } from 'vitest'
import { anchorIndex, isFailedRoundTrip, okRuns } from './roundTrips'

const s = (...codes: (number | null)[]) => codes.map((status) => ({ status }))

describe('isFailedRoundTrip', () => {
  it('is true from 400 up, false for 2xx/3xx and for an unknown status', () => {
    expect(isFailedRoundTrip({ status: 529 })).toBe(true)
    expect(isFailedRoundTrip({ status: 400 })).toBe(true)
    expect(isFailedRoundTrip({ status: 200 })).toBe(false)
    expect(isFailedRoundTrip({ status: null })).toBe(false)
  })
})

describe('okRuns', () => {
  it('is a single run when nothing failed', () => {
    expect(okRuns(s(200, 200, null))).toEqual([[0, 1, 2]])
  })

  it('breaks the series around the failed round trips', () => {
    expect(okRuns(s(200, 200, 529, 529, 200))).toEqual([[0, 1], [4]])
  })

  it('drops leading and trailing failures', () => {
    expect(okRuns(s(529, 200, 529))).toEqual([[1]])
    expect(okRuns(s(529, 529))).toEqual([])
  })
})

describe('anchorIndex', () => {
  it('hangs a failed round trip from the last successful one before it', () => {
    expect(anchorIndex(s(200, 200, 529, 529), 3)).toBe(1)
  })

  it('falls back to the next successful one, then to null', () => {
    expect(anchorIndex(s(529, 200), 0)).toBe(1)
    expect(anchorIndex(s(529, 529), 1)).toBeNull()
  })
})
