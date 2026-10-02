/**
 * User interruptions: Esc, or a prompt sent while Claude works (C-x C-s).
 *
 * Not a call of their own — the model API never hears of one when it happens.
 * The server recognizes the two traces it leaves (see service-traffic, "User
 * interruptions"):
 *  - `truncated` on the round trip whose stream Claude Code closed while the
 *    model was writing: it READ the whole context (real, billed), and nothing
 *    of its partial answer enters the context;
 *  - `interruption` on the NEXT request: the CLI's marker in its last user
 *    message, after the tool results (a running tool's result replaced by a
 *    rejection) and before the new prompt — one message appended to the same
 *    context, not a new conversation.
 * Here the two are tied together, with the prompt that caused them.
 */
import type { ComputedRef, InjectionKey } from 'vue'
import type { EventSummary, InterruptionMarker } from '../types'
import { isSideCall, previousOnMainLine } from './sideCall'

type Ev = Pick<EventSummary, 'id' | 'kind' | 'subkind' | 'session_id' | 'ts_start'> &
  Partial<
    Pick<EventSummary, 'duration_s' | 'turn_index' | 'truncated' | 'interruption' | 'tool_use_ids' | 'snippet'>
  >

/** A round trip of the main line whose stream was cut before the end of the message. */
export function isCutRoundTrip(e: Pick<EventSummary, 'kind' | 'subkind'> & Partial<Pick<EventSummary, 'truncated'>>): boolean {
  return e.kind === 'round_trip' && !isSideCall(e) && !!e.truncated
}

/**
 * Above this many seconds between the start of the interrupted work and the
 * prompt, the prompt is not said to be sent "while Claude was working": Claude
 * Code fires its idle notification after 60 s, and a prompt long after an Esc
 * (measured: rt 3891, 1 h 48 min later) carries the same marker.
 */
export const WORKING_GAP_S = 60

export interface InterruptionLink<T extends Ev = Ev> {
  /** the request carrying the marker (and the new prompt) */
  marker: T
  info: InterruptionMarker
  /** the main-line round trip recorded right before it — usually the one whose work was interrupted */
  previous: T | null
  /**
   * `previous` IS the interrupted round trip: the cut stream, or the one whose
   * tool calls were rejected. False when the interrupted one was not recorded
   * (measured: rt 3891, whose history holds a tool call no recorded round trip made).
   */
  previousInterrupted: boolean
  /** generation phase: the cut round trip, when it was recorded (it is `previous`) */
  cut: T | null
  /** positions, in `previous.tool_uses`, of the tool calls whose result is the rejection */
  rejectedIndexes: number[]
  /** the UserPromptSubmit hook that sent the new prompt, if any */
  prompt: T | null
  /** seconds from the start of the interrupted work (the cut stream, or the tool) to the prompt */
  intoWorkS: number | null
  /** the prompt was sent while Claude was still working (else: after an Esc, or a long pause) */
  whileWorking: boolean
}

function endOf(e: Ev): number {
  return (e.ts_start ?? 0) + (e.duration_s ?? 0)
}

/**
 * Every interruption of a session's events, keyed by the id of the request
 * that carries the marker. Only the events passed are known: without the
 * marker request (not arrived yet, or a slice before it) a cut stream has no
 * confirmed cause.
 */
export function interruptionLinks<T extends Ev>(events: T[]): Map<number, InterruptionLink<T>> {
  const out = new Map<number, InterruptionLink<T>>()
  for (const e of events) {
    if (e.kind !== 'round_trip' || !e.interruption || isSideCall(e)) continue
    const info = e.interruption
    const previous = previousOnMainLine(events, e)
    const cut = info.phase === 'generation' && previous?.truncated ? previous : null
    const ids = previous?.tool_use_ids ?? []
    const rejectedIndexes = info.rejected_tool_ids.map((id) => ids.indexOf(id)).filter((i) => i >= 0)
    let prompt: T | null = null
    for (const h of events) {
      if (h.kind !== 'hook' || h.subkind !== 'UserPromptSubmit' || h.session_id !== e.session_id) continue
      if ((h.ts_start ?? 0) <= (e.ts_start ?? 0) && (!prompt || (h.ts_start ?? 0) >= (prompt.ts_start ?? 0))) prompt = h
    }
    const previousInterrupted = !!cut || rejectedIndexes.length > 0
    let intoWorkS: number | null = null
    let whileWorking = false
    if (prompt && cut) {
      // the prompt arrived while the stream was open: that is what closed it
      intoWorkS = (prompt.ts_start ?? 0) - (cut.ts_start ?? 0)
      whileWorking = (prompt.ts_start ?? 0) <= endOf(cut) + 1
    } else if (prompt && previous && previousInterrupted) {
      // the tool (or the unrecorded answer) started when `previous` ended
      intoWorkS = (prompt.ts_start ?? 0) - endOf(previous)
      whileWorking = intoWorkS >= 0 && intoWorkS < WORKING_GAP_S
    }
    out.set(e.id, { marker: e, info, previous, previousInterrupted, cut, rejectedIndexes, prompt, intoWorkS, whileWorking })
  }
  return out
}

/** Round trip id → positions of its tool calls the user interrupted. */
export function rejectedTools(links: Map<number, InterruptionLink>): Map<number, number[]> {
  const out = new Map<number, number[]>()
  for (const l of links.values()) if (l.previous && l.rejectedIndexes.length) out.set(l.previous.id, l.rejectedIndexes)
  return out
}

export type CutCause = 'you' | 'network' | 'unknown'

/**
 * Who cut a stream. The proxy records it (`closed_by`) since this was
 * recognized; for an older capture the marker in the next request is the
 * proof that it was the user. A stream still running is never in the list:
 * the proxy records a round trip when its stream ends.
 */
export function cutCause(e: Ev, links: Map<number, InterruptionLink>): CutCause {
  const by = e.truncated?.closed_by
  if (by === 'upstream_error') return 'network'
  if (by === 'client') return 'you'
  for (const l of links.values()) if (l.cut?.id === e.id) return 'you'
  return 'unknown'
}

/** The marker request that confirms (and follows) a cut round trip, if any. */
export function markerAfter<T extends Ev>(e: Ev, links: Map<number, InterruptionLink<T>>): T | null {
  for (const l of links.values()) if (l.previousInterrupted && l.previous?.id === e.id) return l.marker
  return null
}

export interface CutInfo {
  badge: string
  title: string
  /** tools column, when the stream had not started a tool call */
  outcome: string
}

/** What the timeline says of a cut round trip, by cause. */
export const CUT: Record<CutCause, CutInfo> = {
  you: {
    badge: '✋ interrupted by you',
    title:
      'You interrupted Claude while it was writing (Esc, or a prompt sent meanwhile): Claude Code closed the stream. What it read is real and billed; nothing of its answer enters the context.',
    outcome: '✋ Cut off — no answer, no tool',
  },
  network: {
    badge: '✂ cut by a network error',
    title: 'The connection to the API broke while the answer streamed: HTTP 200, but the message never ended.',
    outcome: '✂ Cut off — no answer, no tool',
  },
  unknown: {
    badge: '✂ stream cut',
    title:
      'The stream ended before the message did (HTTP 200, no stop reason, no error), and no later request says why: who closed it was not recorded.',
    outcome: '✂ Cut off — no answer, no tool',
  },
}

/** "a thinking block", "some text" — what the cut stream had started, for the card. */
export function startedBlocks(blocks: string[]): string {
  if (!blocks.length) return 'cut before any content'
  const names = blocks.map((b) => (b === 'thinking' ? 'thinking' : b === 'tool_use' ? 'a tool call' : b === 'text' ? 'text' : b))
  return `cut after it had started: ${[...new Set(names)].join(', ')}`
}

/** "6 s into the tool" / "1.5 s into the answer" — for the trigger bubble's note. */
export function whileWorkingText(link: InterruptionLink): string {
  const s = link.intoWorkS
  const into = s == null ? '' : `${s < 10 ? s.toFixed(1) : Math.round(s)} s into `
  if (link.whileWorking) return `✋ sent while Claude was working — ${into}${link.info.phase === 'tool' ? 'the tool' : 'its answer'}`
  return '✋ sent after an interruption'
}

/** Provided by TimelineView, read by the rows: the interruptions of the events shown. */
export const INTERRUPTIONS: InjectionKey<ComputedRef<Map<number, InterruptionLink<EventSummary>>>> =
  Symbol('interruptions')
