/**
 * Side calls: requests that read the WHOLE main context and answer OUTSIDE it.
 *
 * The server flags them with their `subkind` and puts them on the session they
 * read (see the Correlator, rule 7). Claude Code has three, and what tells
 * them apart, for the reader, is WHO starts them:
 *  - `btw` — the side question: the user asks it with /btw while the agent
 *    works (see utils/sideQuestion for its thread);
 *  - `suggestion` — Claude Code, on its own, as the turn ends: it predicts the
 *    user's next prompt;
 *  - `recap` — Claude Code, on its own, ~3 minutes after the turn ended with
 *    no new prompt: it summarizes where things stand for a user coming back.
 *
 * Their data flow is the point to teach: the input is the main context, the
 * output never re-enters it. So each one sits on the session's line without
 * being a step of it: no "round trip n/m" of the turn, no point of the context
 * line, never the previous request of a Delta. And each one is PAID: the two
 * automatic ones re-read the whole context (mostly from cache) at every turn
 * end or pause, without anybody asking.
 */
import type { EventSummary, StatsItem, Usage } from '../types'
import { formatTokens } from './format'
import { isFailedRoundTrip } from './roundTrips'

export type SideCallKind = 'btw' | 'suggestion' | 'recap'

export const SIDE_CALL_KINDS: readonly SideCallKind[] = ['btw', 'suggestion', 'recap']

/** The side-call kind of an event or stats item, null for anything else. */
export function sideCallKind(e: { subkind?: string | null }): SideCallKind | null {
  const s = e.subkind
  return s === 'btw' || s === 'suggestion' || s === 'recap' ? s : null
}

/** True for any side call (works on event summaries and on stats items). */
export function isSideCall(e: { subkind?: string | null }): boolean {
  return sideCallKind(e) !== null
}

/** True for the side calls Claude Code starts on its own (not the user). */
export function isAutomaticSideCall(e: { subkind?: string | null }): boolean {
  const k = sideCallKind(e)
  return k === 'suggestion' || k === 'recap'
}

/** What the UI says about each kind. Only claims measured on the payloads. */
export interface SideCallInfo {
  emoji: string
  /** badge text */
  badge: string
  /** singular / plural noun, for counts */
  noun: string
  nouns: string
  /** title of the DetailPanel */
  title: string
  /** who starts it: the user, or Claude Code on its own */
  startedBy: 'user' | 'claude-code'
  /** when it fires */
  when: string
  /** label of what it answers, in the compact row and the detail ("predicts:") */
  outLabel: string
  /** where the answer goes — never into the main context */
  out: string
  /** one-sentence caption (timeline tooltip, mechanical caption) */
  caption: string
}

export const SIDE_CALLS: Record<SideCallKind, SideCallInfo> = {
  btw: {
    emoji: '💬',
    badge: '/btw',
    noun: 'side question',
    nouns: 'side questions',
    title: 'side question (/btw)',
    startedBy: 'user',
    when: 'when you ask it, while the agent works',
    outLabel: 'answer',
    out: 'the answer stays in the side thread — never added to the main context',
    caption:
      'You asked this on the side (/btw): a separate call with no tools reads the whole conversation and answers once; the agent goes on as if nothing happened.',
  },
  suggestion: {
    emoji: '💡',
    badge: 'suggestion',
    noun: 'suggestion',
    nouns: 'suggestions',
    title: 'prompt suggestion',
    startedBy: 'claude-code',
    when: 'as the turn ends, on its own',
    outLabel: 'predicted prompt',
    out: 'offered to you as your next prompt — never added to the main context; if you send it, it enters as your own prompt',
    caption:
      'Claude Code, on its own: as the turn ends it re-reads the whole conversation to guess what you will type next. Nobody asked; it is paid, mostly from cache.',
  },
  recap: {
    emoji: '🔁',
    badge: 'recap',
    noun: 'recap',
    nouns: 'recaps',
    title: 'recap',
    startedBy: 'claude-code',
    when: 'about 3 minutes after the turn ended with no new prompt, on its own',
    outLabel: 'recap',
    out: 'shown to you when you come back — never sent back to the model, no later request carries it',
    caption:
      'Claude Code, on its own: after a pause it re-reads the whole conversation to summarize, for when you come back, where things stand. Nobody asked; it is paid, mostly from cache.',
  },
}

/** The round trips of the main line: everything but the side calls. */
export function mainLine<T extends { subkind?: string | null }>(list: T[]): T[] {
  return list.filter((e) => !isSideCall(e))
}

export type SideCallCounts = Record<SideCallKind, number>

/** Side calls per kind, a rejected attempt (HTTP >= 400, retried by Claude
 * Code) not counted: one question, suggestion or recap is one call. */
export function countSideCalls(
  events: Pick<EventSummary, 'kind' | 'subkind' | 'status'>[],
): SideCallCounts {
  const out: SideCallCounts = { btw: 0, suggestion: 0, recap: 0 }
  for (const e of events) {
    const k = e.kind === 'round_trip' ? sideCallKind(e) : null
    if (k && !isFailedRoundTrip(e)) out[k]++
  }
  return out
}

/** "💬 1 side question · 💡 2 suggestions" — the non-zero kinds, in fixed order. */
export function sideCallCountParts(counts: SideCallCounts): { kind: SideCallKind; text: string }[] {
  return SIDE_CALL_KINDS.filter((k) => counts[k] > 0).map((k) => ({
    kind: k,
    text: `${SIDE_CALLS[k].emoji} ${counts[k]} ${counts[k] === 1 ? SIDE_CALLS[k].noun : SIDE_CALLS[k].nouns}`,
  }))
}

/** "189.4k tokens, 188.4k from cache" — what a side call read. null for a
 * failed attempt, which carries no usage. */
export function sideCallReadTokens(
  usage: Pick<Usage, 'input_tokens' | 'cache_read_tokens' | 'cache_write_tokens'>,
): string | null {
  const read = usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
  if (!read) return null
  return usage.cache_read_tokens > 0
    ? `${formatTokens(read)} tokens, ${formatTokens(usage.cache_read_tokens)} from cache`
    : `${formatTokens(read)} tokens, none from cache`
}

/**
 * Index, in the main line `stats`, of the round trip a side call branches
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
 * may be a side call, whose request is the main history plus an instruction
 * (and, for a /btw, the thread): against it the next main round trip would
 * "lose" them, and its delta would read as a rewrite. A side call compares
 * against the main round trip it branched from, so its delta is what it adds.
 * Compaction calls and failed attempts stay in: they are requests of the main
 * line.
 */
export function previousOnMainLine<
  T extends Pick<EventSummary, 'id' | 'kind' | 'subkind' | 'session_id' | 'ts_start'>,
>(events: T[], current: Pick<EventSummary, 'id' | 'session_id' | 'ts_start'>): T | null {
  let best: T | null = null
  for (const e of events) {
    if (e.kind !== 'round_trip' || e.id === current.id || e.session_id !== current.session_id) continue
    if (isSideCall(e) || (e.ts_start ?? 0) >= (current.ts_start ?? 0)) continue
    if (!best || (e.ts_start ?? 0) > (best.ts_start ?? 0)) best = e
  }
  return best
}
