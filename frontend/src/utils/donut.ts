/**
 * Token-distribution donut of ONE model pass: the four usage buckets as pie
 * slices plus the share of the input context that came from cache.
 *
 * Extracted from DetailPanel because a round trip can hold more than one pass
 * worth showing: the main model's first pass (the context occupancy the columns
 * carry, ~99% from cache on a long conversation) and the advisor's (the same
 * conversation read by a second model, 0% from cache). Same function, same
 * colours: the contrast between the two donuts is the point.
 */
export interface PassTokens {
  input_tokens: number
  output_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
}

export interface DonutSlice {
  key: 'cache_read' | 'cache_write' | 'input' | 'output'
  label: string
  value: number
  /** a theme token (no hardcoded dark), so the donut follows light/dark. */
  color: string
}

export interface Donut {
  gradient: string
  slices: DonutSlice[]
  /** share of the input context (input + cache read + cache write) read from cache. */
  cachePct: number
}

/** null when the pass recorded no tokens at all (e.g. a failed call). */
export function usageDonut(u: PassTokens | null | undefined): Donut | null {
  if (!u) return null
  const slices: DonutSlice[] = [
    { key: 'cache_read', label: 'cache_read', value: u.cache_read_tokens, color: 'var(--c-user)' },
    { key: 'cache_write', label: 'cache_write', value: u.cache_write_tokens, color: 'var(--c-assistant)' },
    { key: 'input', label: 'new input', value: u.input_tokens, color: 'var(--c-llm)' },
    { key: 'output', label: 'output', value: u.output_tokens, color: 'var(--c-tool)' },
  ].map((s) => ({ ...s, value: Math.max(0, s.value || 0) })) as DonutSlice[]
  const total = slices.reduce((sum, s) => sum + s.value, 0)
  if (total <= 0) return null
  let acc = 0
  const stops = slices.map((s) => {
    const start = (acc / total) * 100
    acc += s.value
    return `${s.color} ${start}% ${(acc / total) * 100}%`
  })
  const inputContext = slices[0].value + slices[1].value + slices[2].value
  return {
    gradient: `conic-gradient(${stops.join(', ')})`,
    slices,
    cachePct: inputContext > 0 ? Math.round((slices[0].value / inputContext) * 100) : 0,
  }
}
