/**
 * Side questions (`/btw` in Claude Code): a question the user asks on the side
 * while the agent keeps working.
 *
 * The server flags the call `subkind: 'btw'` and puts it on the session it
 * reads (see the Correlator, rule 7). Its data flow is the point to teach, and
 * the opposite of a sub-agent's: the INPUT is the whole main context plus the
 * thread of the earlier side questions of the session (each one is replayed to
 * the next); the OUTPUT stays in that thread and never re-enters the main
 * context. So it sits on the session's line without being a step of it: no
 * "round trip n/m" of the turn, no point of the context line, never the
 * previous request of a Delta.
 */
import type { EventSummary, StatsItem, Usage } from '../types'
import { formatTokens } from './format'
import { isFailedRoundTrip } from './roundTrips'

/** True for a side question (works on event summaries and on stats items). */
export function isSideQuestion(e: { subkind?: string | null }): boolean {
  return e.subkind === 'btw'
}

/** The round trips of the main line: everything but the side questions. */
export function mainLine<T extends { subkind?: string | null }>(list: T[]): T[] {
  return list.filter((e) => !isSideQuestion(e))
}

/** Where a side question sits in the thread of its session. */
export interface SideQuestionPlace {
  /** 1-based: a failed attempt shares the number of the retry that follows it. */
  ordinal: number
  /** answered side questions before it: their Q/A are in its input. */
  earlier: number
  /** answered side questions in the whole session. */
  total: number
  /** the API rejected this attempt (no answer, nothing added to the thread). */
  failed: boolean
}

/**
 * The thread of side questions of a session, by event id. Only the answered
 * ones count: a rejected attempt (HTTP >= 400) adds nothing to the thread, and
 * Claude Code sends the same question again. Pass ALL the session's events, not
 * the ones visible at the playhead, so the numbers do not move while stepping.
 */
export function sideQuestionThread(
  events: Pick<EventSummary, 'id' | 'kind' | 'subkind' | 'status' | 'ts_start'>[],
): Map<number, SideQuestionPlace> {
  const btw = events
    .filter((e) => e.kind === 'round_trip' && isSideQuestion(e))
    .sort((a, b) => (a.ts_start ?? 0) - (b.ts_start ?? 0))
  const total = btw.filter((e) => !isFailedRoundTrip(e)).length
  const out = new Map<number, SideQuestionPlace>()
  let answered = 0
  for (const e of btw) {
    const failed = isFailedRoundTrip(e)
    out.set(e.id, { ordinal: answered + 1, earlier: answered, total, failed })
    if (!failed) answered++
  }
  return out
}

/** "side question #2" — the number only when the session has more than one. */
export function sideQuestionLabel(place: SideQuestionPlace | undefined): string {
  if (!place || place.total <= 1) return 'side question'
  return `side question #${place.ordinal}`
}

/** What the call reads, in words: the main context, plus the earlier side
 * questions of the thread when there are any. */
export function sideQuestionInput(earlier: number): string {
  if (earlier <= 0) return 'the main context'
  return `the main context + ${earlier} earlier side question${earlier === 1 ? '' : 's'}`
}

/** "189.4k tokens, 188.4k from cache" — what the side question read. null for a
 * failed attempt, which carries no usage. */
export function sideQuestionReadTokens(
  usage: Pick<Usage, 'input_tokens' | 'cache_read_tokens' | 'cache_write_tokens'>,
): string | null {
  const read = usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
  if (!read) return null
  return usage.cache_read_tokens > 0
    ? `${formatTokens(read)} tokens, ${formatTokens(usage.cache_read_tokens)} from cache`
    : `${formatTokens(read)} tokens, none from cache`
}

/** Fixed caption: true of every side question, whatever it asked. */
export const SIDE_QUESTION_CAPTION =
  'You asked this on the side (/btw): a separate call with no tools reads the whole conversation and answers once; the agent goes on as if nothing happened.'

/**
 * Index, in the main line `stats`, of the round trip a side question branches
 * from: the last one that started before it. -1 when it came first.
 */
export function branchIndex(main: Pick<StatsItem, 'ts_start'>[], ts: number | null): number {
  let idx = -1
  main.forEach((s, i) => {
    if (s.ts_start != null && ts != null && s.ts_start <= ts) idx = i
  })
  return idx
}

/**
 * The request a round trip's Delta compares against: the latest earlier round
 * trip of the same session ON THE MAIN LINE. In time order the previous call
 * may be a side question, whose request is the main history plus the question:
 * against it the next main round trip would "lose" the question and the
 * thread, and its delta would read as a rewrite. A side question compares
 * against the main round trip it branched from, so its delta is what it adds:
 * the thread and the question. Compaction calls and failed attempts stay in:
 * they are requests of the main line.
 */
export function previousOnMainLine<
  T extends Pick<EventSummary, 'id' | 'kind' | 'subkind' | 'session_id' | 'ts_start'>,
>(events: T[], current: Pick<EventSummary, 'id' | 'session_id' | 'ts_start'>): T | null {
  let best: T | null = null
  for (const e of events) {
    if (e.kind !== 'round_trip' || e.id === current.id || e.session_id !== current.session_id) continue
    if (isSideQuestion(e) || (e.ts_start ?? 0) >= (current.ts_start ?? 0)) continue
    if (!best || (e.ts_start ?? 0) > (best.ts_start ?? 0)) best = e
  }
  return best
}
