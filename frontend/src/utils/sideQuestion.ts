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
 * previous request of a Delta. It is one of the side calls (utils/sideCall),
 * the only one the USER starts and the only one with a thread.
 */
import type { EventSummary } from '../types'
import { isFailedRoundTrip } from './roundTrips'
import { SIDE_CALLS, sideCallKind, sideCallReadTokens } from './sideCall'

/** True for a side question (works on event summaries and on stats items). */
export function isSideQuestion(e: { subkind?: string | null }): boolean {
  return sideCallKind(e) === 'btw'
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

/** What the side question read (see ``sideCallReadTokens``). */
export const sideQuestionReadTokens = sideCallReadTokens

/** Fixed caption: true of every side question, whatever it asked. */
export const SIDE_QUESTION_CAPTION = SIDE_CALLS.btw.caption
