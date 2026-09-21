/**
 * Delta of the `messages` between two consecutive requests of a session.
 *
 * A request normally EXTENDS the previous one, but never byte for byte: Claude
 * Code moves the `cache_control` breakpoints at every request, and re-sends a
 * single-text-block content as a plain string (or the other way round). Both
 * are transport details, not a change of history, so the comparison is made on
 * a canonical form that ignores them — comparing the raw JSON finds a
 * difference on practically every round trip.
 *
 * What is left after that IS a change of history, and worth showing: a
 * rewritten earlier message invalidates the prompt cache from there on (the
 * date rolling over in the first message, thinking blocks dropped...).
 */

type AnyRecord = Record<string, any>

export interface MessageDelta {
  /** false = no delta can be given: partial context, or the history was
   *  replaced (compaction, a side call with its own messages). */
  comparable: boolean
  added: AnyRecord[]
  /** Indexes of the earlier messages that differ from the previous request. */
  rewritten: number[]
}

/** Canonical JSON of a message: no `cache_control`, string content as a text block. */
export function canonicalMessage(message: unknown): string {
  const m =
    message && typeof message === 'object' && typeof (message as AnyRecord).content === 'string'
      ? { ...(message as AnyRecord), content: [{ type: 'text', text: (message as AnyRecord).content }] }
      : message
  return JSON.stringify(m, (key, value) => (key === 'cache_control' ? undefined : value))
}

export function messageDelta(
  previous: AnyRecord | null | undefined,
  current: AnyRecord | null | undefined,
): MessageDelta {
  const none: MessageDelta = { comparable: false, added: [], rewritten: [] }
  if (!previous || !current) return none
  if (previous.context_status === 'partial' || current.context_status === 'partial') return none
  const prev: unknown[] = previous.messages ?? []
  const cur: AnyRecord[] = current.messages ?? []
  if (prev.length > cur.length) return none
  const rewritten: number[] = []
  prev.forEach((m, i) => {
    if (canonicalMessage(m) !== canonicalMessage(cur[i])) rewritten.push(i)
  })
  return { comparable: true, added: cur.slice(prev.length), rewritten }
}
