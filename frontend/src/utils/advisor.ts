/**
 * The advisor: a SERVER-side tool of the Anthropic API.
 *
 * When the model calls it, the API runs a second model over the WHOLE
 * transcript inside the same HTTP round trip: the tool input is `{}` — there is
 * no question, the entire conversation is forwarded. In the payload it shows as
 * a `server_tool_use` block followed by an `advisor_tool_result`, and
 * `usage.iterations` reads message → advisor_message → message. The usage
 * columns describe the main model only, so the advisor's tokens reach the lists
 * as a record of their own (`AdvisorCall`, built by the server).
 */
import type { AdvisorCall } from '../types'
import { formatTokens } from './format'

/** True for a round trip that called the advisor. */
export function hasAdvisor(s: { advisor?: AdvisorCall | null }): boolean {
  return s.advisor != null
}

/** Chart tooltip line: what the advisor read and wrote. */
export function advisorTooltip(a: AdvisorCall): string {
  const read = a.input_tokens + a.cache_read_tokens
  const how = a.cache_read_tokens > 0 ? `${formatTokens(a.cache_read_tokens)} from cache` : 'uncached'
  return `advisor re-read ${formatTokens(read)} tokens (${how}) · wrote ${formatTokens(a.output_tokens)}`
}

/** Timeline caption, in plain words. No figures: they are on the advisor's own
 *  card, right above the caption. */
export const ADVISOR_CAPTION =
  'Consults the advisor first: a second model re-reads the whole conversation (its pass is the pink card).'


/** One row of `usage.iterations`, for the detail panel's table. */
export interface UsageIteration {
  type: string
  /** only the advisor iteration names its model: the others run the round trip's. */
  model: string | null
  input_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  output_tokens: number
}

function num(v: unknown): number {
  return typeof v === 'number' && Number.isFinite(v) ? v : 0
}

/**
 * The passes the API made inside one round trip, from the raw `response.usage`.
 * Empty unless there was more than one: a single `message` iteration only
 * repeats the usage shown above it.
 */
export function usageIterations(usage: unknown): UsageIteration[] {
  const list = (usage as { iterations?: unknown } | null | undefined)?.iterations
  if (!Array.isArray(list) || list.length < 2) return []
  return list
    .filter((it): it is Record<string, unknown> => it != null && typeof it === 'object')
    .map((it) => ({
      type: typeof it.type === 'string' ? it.type : '?',
      model: typeof it.model === 'string' ? it.model : null,
      input_tokens: num(it.input_tokens),
      cache_read_tokens: num(it.cache_read_input_tokens),
      cache_write_tokens: num(it.cache_creation_input_tokens),
      output_tokens: num(it.output_tokens),
    }))
}

/**
 * The advisor's own pass(es) summed, in the shape the donut takes (utils/donut);
 * null when the round trip made no advisor call.
 */
export function advisorPassTokens(
  iterations: UsageIteration[],
): (Omit<UsageIteration, 'type'> & { calls: number }) | null {
  const calls = iterations.filter((it) => it.type === 'advisor_message')
  if (calls.length === 0) return null
  const sum = (key: 'input_tokens' | 'cache_read_tokens' | 'cache_write_tokens' | 'output_tokens') =>
    calls.reduce((n, it) => n + it[key], 0)
  return {
    model: calls.find((it) => it.model)?.model ?? null,
    calls: calls.length,
    input_tokens: sum('input_tokens'),
    cache_read_tokens: sum('cache_read_tokens'),
    cache_write_tokens: sum('cache_write_tokens'),
    output_tokens: sum('output_tokens'),
  }
}

/** What an `advisor_tool_result` block carries. */
export type AdvisorResult =
  | { kind: 'readable'; text: string }
  /** encrypted: only its size can be shown, never the blob. */
  | { kind: 'redacted'; chars: number }
  | { kind: 'unknown' }

/** Reads the block's `content`: an object, but in some payloads a JSON string. */
export function advisorResult(content: unknown): AdvisorResult {
  let c = content
  if (typeof c === 'string') {
    try {
      c = JSON.parse(c)
    } catch {
      return { kind: 'unknown' }
    }
  }
  if (c == null || typeof c !== 'object') return { kind: 'unknown' }
  const r = c as Record<string, unknown>
  if (r.type === 'advisor_result' && typeof r.text === 'string') {
    return { kind: 'readable', text: r.text }
  }
  if (r.type === 'advisor_redacted_result') {
    return { kind: 'redacted', chars: typeof r.encrypted_content === 'string' ? r.encrypted_content.length : 0 }
  }
  return { kind: 'unknown' }
}

type Block = Record<string, unknown>

/**
 * One advisor call inside a response, with what surrounds it. The advisor gets
 * no question (input `{}`): it receives the whole transcript, and the last
 * thing in it is what Claude wrote in THIS response before the call — the
 * de-facto question. What follows the result shows the effect of the advice,
 * the only trace of it when the advice itself comes back encrypted.
 */
export interface AdvisorExchange {
  /** assistant blocks of this response before the call (after the previous one, if any). */
  before: Block[]
  /** the `server_tool_use` block named `advisor`. */
  call: Block
  /** its `advisor_tool_result`, null if the response ended before it (error, cut stream). */
  result: Block | null
  /** assistant blocks after the result, up to the next advisor call or the end. */
  after: Block[]
}

function isAdvisorCall(b: Block): boolean {
  return b.type === 'server_tool_use' && b.name === 'advisor'
}

/**
 * Splits a response's content blocks around its advisor call(s). With more than
 * one call the blocks between two calls are both the `after` of the first and
 * the `before` of the second. Another server tool (web_search…) is an ordinary
 * block here. Empty when the response made no advisor call.
 */
export function splitAdvisorResponse(content: unknown): AdvisorExchange[] {
  const blocks = (Array.isArray(content) ? content : []).filter(
    (b): b is Block => b != null && typeof b === 'object',
  )
  const out: AdvisorExchange[] = []
  let segment: Block[] = []
  for (const b of blocks) {
    const open = out[out.length - 1]
    if (isAdvisorCall(b)) {
      const exchange: AdvisorExchange = { before: segment, call: b, result: null, after: [] }
      out.push(exchange)
      segment = exchange.after // nothing is dropped, whether or not the result comes
    } else if (
      b.type === 'advisor_tool_result' &&
      open &&
      open.result == null &&
      (b.tool_use_id == null || b.tool_use_id === open.call.id)
    ) {
      open.result = b
    } else {
      segment.push(b)
    }
  }
  return out
}
