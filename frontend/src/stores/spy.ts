import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'
import {
  deleteSessions as apiDeleteSessions,
  fetchEventDetail,
  fetchSessionEvents,
  fetchSessionStats,
  fetchSessions,
  openStream,
  type StreamHandle,
} from '../api/client'
import type { ContextArtifact, EventDetail, EventSummary, Session, StatsItem, WsMessage } from '../types'
import { MAX_COMPARE_COUNT, parseCompareCount, touchRecent } from '../utils/recentSessions'

/** Identity key of an artifact, for the "first appearance" computation. */
function artifactKey(a: ContextArtifact): string {
  return `${a.kind}|${a.path ?? a.label}`
}

export interface SessionNode extends Session {
  children: SessionNode[]
}

const SHOW_HOOKS_KEY = 'agentspy.showHooks'
const RECENT_SESSIONS_KEY = 'agentspy.recentSessions'
const COMPARE_COUNT_KEY = 'agentspy.compareCount'

/** Persisted list of visited session ids; a corrupt value is just an empty list. */
function loadRecentSessions(): string[] {
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(RECENT_SESSIONS_KEY) ?? '[]')
    return Array.isArray(raw) ? raw.filter((x): x is string => typeof x === 'string') : []
  } catch {
    return []
  }
}

/** Best effort: a full or unavailable localStorage must not break selection. */
function persist(key: string, value: string) {
  try {
    localStorage.setItem(key, value)
  } catch {
    /* ignore */
  }
}

/** An entity inside the selected event that the detail panel can show on its own. */
export type DetailFocus = 'advisor' | null

export const useSpyStore = defineStore('spy', () => {
  // -- state ------------------------------------------------------------
  const sessions = ref<Record<string, Session>>({})
  const currentSessionId = ref<string | null>(null)
  /** The session the user selected, common to both views: the dashboard charts
   * it, and the Timeline/Dashboard toggle carries it across. Written by a
   * sidebar click on the dashboard (no route change) and by `openSession`;
   * `currentSessionId` is only "what the timeline has loaded". */
  const featuredSessionId = ref<string | null>(null)
  /** Visited (= selected) sessions, newest first, persisted: the dashboard's
   * "compare" overlays the last `compareCount` of them instead of every session
   * in the store — to compare with a session, go and look at it. */
  const recentSessionIds = ref<string[]>(loadRecentSessions())
  const compareCount = ref(parseCompareCount(localStorage.getItem(COMPARE_COUNT_KEY)))
  /** events of the open session, sorted by ascending ts_start. */
  const events = ref<EventSummary[]>([])
  const stats = ref<StatsItem[]>([])
  /** per-session stats cache, used by the dashboard (independent of `stats`). */
  const statsBySession = ref<Record<string, StatsItem[]>>({})
  const live = ref(true)
  /** index (in `events`) of the last visible event. */
  const cursor = ref(-1)
  const selectedEventId = ref<number | null>(null)
  /** What of the selected event the detail panel shows: null = the event,
   *  'advisor' = the advisor's pass inside that round trip (the panel's
   *  ADVISOR-PASS mode, opened by the timeline's advisor sub-card). Every
   *  selection sets it, so any other click goes back to the event. */
  const detailFocus = ref<DetailFocus>(null)
  const detailCache = ref<Record<number, EventDetail>>({})
  const detailLoading = ref(false)
  /** true when the last fetchEventDetail for the selected event failed (lets the
   * UI show a retry affordance instead of a permanent spinner). */
  const detailError = ref(false)
  const wsConnected = ref(false)
  /** unseen event counter per session (for the sidebar badge); reset when opening the session. */
  const unseenCounts = ref<Record<string, number>>({})
  /** "what the context carries along" modal: opened by clicking a chip. */
  const contextInventoryOpen = ref(false)
  /** show the hooks (SessionStart, Stop, ...) as markers in the timeline;
   * off by default: the player skips them so as not to produce steps with no
   * visible change (and other runtimes — opencode, codex — have no hooks at all). */
  const showHooks = ref(localStorage.getItem(SHOW_HOOKS_KEY) === '1')

  let streamHandle: StreamHandle | null = null
  /** request token for openSession: guards against out-of-order fetch results
   * when the user switches session quickly (click A → B before A resolves). */
  let openSeq = 0
  /** whether the first WS 'hello' has been seen: the initial hello is redundant
   * with the route's own openSession, only reconnection hellos need a reload. */
  let helloSeen = false
  /** /stats requests in flight, by session id (see loadStatsFor). */
  const statsInFlight = new Map<string, Promise<StatsItem[]>>()

  // -- getters ------------------------------------------------------------
  const sessionTree = computed<SessionNode[]>(() => {
    const byParent = new Map<string | null, Session[]>()
    for (const s of Object.values(sessions.value)) {
      const key = s.parent_session_id
      const bucket = byParent.get(key)
      if (bucket) bucket.push(s)
      else byParent.set(key, [s])
    }
    const sortDesc = (a: Session, b: Session) => (b.started_at ?? 0) - (a.started_at ?? 0)
    const build = (parentId: string | null): SessionNode[] =>
      (byParent.get(parentId) ?? [])
        .slice()
        .sort(sortDesc)
        .map((s) => ({ ...s, children: build(s.id) }))
    return build(null)
  })

  const currentSession = computed<Session | null>(() =>
    currentSessionId.value ? (sessions.value[currentSessionId.value] ?? null) : null
  )

  const visibleEvents = computed<EventSummary[]>(() =>
    live.value ? events.value : events.value.slice(0, cursor.value + 1)
  )

  const selectedDetail = computed<EventDetail | null>(() =>
    selectedEventId.value != null ? (detailCache.value[selectedEventId.value] ?? null) : null
  )

  /** Indices (in `events`) of the events that are real player steps: with the
   *  hooks hidden the raw indices would jump. Here and not in TimeControls
   *  because the timeline metrics too need to know "which step we are on". */
  const playerSteps = computed<number[]>(() => {
    const out: number[] = []
    events.value.forEach((e, i) => {
      if (isPlayerStep(e)) out.push(i)
    })
    return out
  })

  /** Event the player is stopped on (in LIVE: the last one that arrived). */
  const cursorEvent = computed<EventSummary | null>(() => {
    if (events.value.length === 0) return null
    const i = Math.min(Math.max(cursor.value, 0), events.value.length - 1)
    return events.value[i] ?? null
  })

  /** 0-based position of the current step and total steps (for "event N/M"). */
  const playerPosition = computed<{ index: number; total: number }>(() => {
    const max = Math.max(events.value.length - 1, 0)
    const current = Math.min(Math.max(cursor.value, 0), max)
    let pos = -1
    for (const idx of playerSteps.value) {
      if (idx > current) break
      pos++
    }
    return { index: Math.max(pos, 0), total: playerSteps.value.length }
  })

  /**
   * For each round trip, the context elements seen for the FIRST time in that
   * round trip ("the house that Jack built", rendered inline): the first RT
   * shows the context baseline, the following ones only the additions. Maps
   * event_id → new artifacts, computed by walking `stats` in chronological order.
   */
  const newArtifactsByEvent = computed<Record<number, ContextArtifact[]>>(() => {
    const seen = new Set<string>()
    const out: Record<number, ContextArtifact[]> = {}
    for (const s of stats.value) {
      const fresh: ContextArtifact[] = []
      for (const a of s.artifacts ?? []) {
        const key = artifactKey(a)
        if (seen.has(key)) continue
        seen.add(key)
        fresh.push(a)
      }
      if (fresh.length) out[s.event_id] = fresh
    }
    return out
  })

  /** Cumulative inventory of the whole session, in order of first appearance. */
  const cumulativeArtifacts = computed<ContextArtifact[]>(() => {
    const seen = new Set<string>()
    const out: ContextArtifact[] = []
    for (const s of stats.value) {
      for (const a of s.artifacts ?? []) {
        const key = artifactKey(a)
        if (seen.has(key)) continue
        seen.add(key)
        out.push(a)
      }
    }
    return out
  })

  // -- helpers --------------------------------------------------------------
  /**
   * Pre/PostToolUse hook events never enter `events` at all: didactically the
   * tool call is ONE thing, already rendered via the round trip's own
   * tool_uses; the hooks are a detail of Claude Code's mechanism and, if
   * included, would produce "empty" player steps (cursor landing on events
   * the timeline doesn't show, with no visible change on screen).
   */
  function isTimelineEvent(e: EventSummary): boolean {
    return !(e.kind === 'hook' && (e.subkind === 'PostToolUse' || e.subkind === 'PreToolUse'))
  }

  /**
   * True if the event produces a visible row in the timeline and is therefore a
   * "real" player step. With showHooks on they all are (hooks become markers,
   * see TimelineView/HookMarker); with showHooks off the hooks render nothing
   * and the player skips them (setCursor/step), so there are no clicks that
   * change nothing on screen. Hooks carrying a subagent's agent_id stay steps
   * even with the flag off: in the parent's timeline they produce the
   * subagent's pointer block.
   */
  function isPlayerStep(e: EventSummary): boolean {
    if (showHooks.value) return true
    if (e.kind !== 'hook') return true
    const ownAgentId = currentSession.value?.agent_id ?? null
    return !!e.agent_id && e.agent_id !== ownAgentId
  }

  function replaceSessions(list: Session[]) {
    const map: Record<string, Session> = {}
    for (const s of list) map[s.id] = s
    sessions.value = map
  }

  function insertEventSorted(evt: EventSummary) {
    const arr = events.value
    const last = arr[arr.length - 1]
    // Fast path: the common case is an in-order append at the tail, where the
    // O(n) findIndex would scan the whole array and return -1 anyway (→ O(n²) on
    // long live sessions). `>=` matches findIndex looking for the first
    // *strictly* greater ts_start, so an equal-timestamp event still appends.
    if (!last || (evt.ts_start ?? 0) >= (last.ts_start ?? 0)) {
      arr.push(evt)
      return
    }
    const idx = arr.findIndex((e) => (e.ts_start ?? 0) > (evt.ts_start ?? 0))
    if (idx === -1) arr.push(evt)
    else arr.splice(idx, 0, evt)
  }

  // -- actions ------------------------------------------------------------
  async function init() {
    replaceSessions(await fetchSessions())
    streamHandle?.close()
    streamHandle = openStream(onWsMessage, (connected) => {
      wsConnected.value = connected
    })
  }

  /**
   * Select a session explicitly, then load its timeline.
   *
   * `preservePlayback` is for re-entering the session that is already loaded
   * (coming back from the dashboard): without it the reload strips the user
   * off the round trip they were paused on. See loadSession.
   */
  async function openSession(id: string, preservePlayback = false) {
    featuredSessionId.value = id
    await loadSession(id, preservePlayback)
  }

  /**
   * Loads events/stats without changing the user's selected session.
   *
   * `preservePlayback` (used by the reconnection reload) keeps the current
   * live/cursor state instead of jumping to the live edge: a background reload
   * while the user is paused on a round trip must not strip them off it.
   */
  async function loadSession(id: string, preservePlayback = false) {
    const seq = ++openSeq
    const switching = currentSessionId.value !== id
    // Remember the round trip the user is paused on, to restore it after reload.
    const anchorId = preservePlayback ? (events.value[cursor.value]?.id ?? null) : null
    currentSessionId.value = id
    unseenCounts.value = { ...unseenCounts.value, [id]: 0 }
    // Switching session clears immediately: a WS 'event' arriving during the
    // await lands (via onWsMessage → insertEventSorted, since currentSessionId
    // is already `id`) in a fresh array, not the previous session's list. On a
    // same-session reload we keep the current list and merge into it below.
    if (switching) {
      events.value = []
      stats.value = []
    }
    const [evts, st] = await Promise.all([fetchSessionEvents(id), loadStatsFor(id, true)])
    // A newer openSession superseded this one (fast A→B switch): drop the result.
    if (seq !== openSeq) return
    const timeline = evts.filter(isTimelineEvent)
    // Merge the fetched snapshot with what's already in events.value (WS events
    // that arrived during the await, plus — on a same-session reload — the prior
    // list); dedup by id, since the same round trip can appear in both the
    // snapshot and the stream and insertEventSorted doesn't deduplicate.
    const existing = events.value
    if (existing.length) {
      const byId = new Map<number, EventSummary>()
      for (const e of timeline) byId.set(e.id, e)
      for (const e of existing) byId.set(e.id, e)
      events.value = [...byId.values()].sort((a, b) => (a.ts_start ?? 0) - (b.ts_start ?? 0))
    } else {
      events.value = timeline
    }
    stats.value = st
    if (preservePlayback && !live.value) {
      // Restore the cursor to the same round trip (indices are stable when the
      // gap only appended, but re-find by id to be safe).
      const idx = anchorId != null ? events.value.findIndex((e) => e.id === anchorId) : -1
      cursor.value = idx >= 0 ? idx : Math.min(cursor.value, Math.max(events.value.length - 1, 0))
    } else {
      cursor.value = events.value.length - 1
      live.value = true
    }
  }

  function onWsMessage(msg: WsMessage) {
    if (msg.type === 'hello') {
      replaceSessions(msg.sessions)
      // On a RECONNECTION hello (not the first), reload the open session's
      // events: the round trips from the disconnect window are otherwise lost
      // from the timeline forever (only the sidebar badge would update).
      // preservePlayback keeps a paused user on their round trip.
      if (helloSeen && currentSessionId.value) {
        void loadSession(currentSessionId.value, true)
      }
      helloSeen = true
      return
    }
    if (msg.type === 'session') {
      sessions.value = { ...sessions.value, [msg.session.id]: msg.session }
      return
    }
    if (msg.type === 'session_removed') {
      const next = { ...sessions.value }
      delete next[msg.id]
      sessions.value = next
      const nextUnseen = { ...unseenCounts.value }
      delete nextUnseen[msg.id]
      unseenCounts.value = nextUnseen
      if (currentSessionId.value === msg.id) {
        void fetchSessions().then((list) => {
          replaceSessions(list)
          if (sessions.value[msg.id]) {
            void loadSession(msg.id)
          } else {
            currentSessionId.value = null
            events.value = []
            stats.value = []
          }
        })
      }
      return
    }
    if (msg.type === 'event') {
      const evt = msg.event
      if (!isTimelineEvent(evt)) return
      if (evt.session_id === currentSessionId.value) {
        insertEventSorted(evt)
        if (live.value) cursor.value = events.value.length - 1
      } else if (evt.session_id) {
        unseenCounts.value = {
          ...unseenCounts.value,
          [evt.session_id]: (unseenCounts.value[evt.session_id] ?? 0) + 1,
        }
      }
    }
  }

  function pause() {
    live.value = false
  }

  function goLive() {
    cursor.value = events.value.length - 1
    live.value = true
  }

  function setCursor(i: number) {
    const maxIndex = Math.max(events.value.length - 1, 0)
    let clamped = Math.max(0, Math.min(i, maxIndex))
    // Snap the index to a real player step: backwards first (don't overshoot
    // forward past the position the scrubber asked for), then forward as a
    // fallback — the ⏮ case on a session that opens with hooks only.
    const arr = events.value
    if (arr.length && !isPlayerStep(arr[clamped])) {
      let j = clamped
      while (j >= 0 && !isPlayerStep(arr[j])) j--
      if (j < 0) {
        j = clamped
        while (j <= maxIndex && !isPlayerStep(arr[j])) j++
      }
      if (j >= 0 && j <= maxIndex) clamped = j
    }
    cursor.value = clamped
    if (clamped < maxIndex) live.value = false
  }

  function step(delta: number) {
    if (!events.value.length || delta === 0) return
    const dir = delta > 0 ? 1 : -1
    let target = cursor.value
    for (let n = Math.abs(delta); n > 0; n--) {
      let j = target + dir
      while (j >= 0 && j < events.value.length && !isPlayerStep(events.value[j])) j += dir
      if (j < 0 || j >= events.value.length) break
      target = j
    }
    if (target !== cursor.value) setCursor(target)
  }

  watch(featuredSessionId, (id) => {
    if (!id) return
    recentSessionIds.value = touchRecent(recentSessionIds.value, id)
    persist(RECENT_SESSIONS_KEY, JSON.stringify(recentSessionIds.value))
  })

  function setCompareCount(n: number) {
    compareCount.value = Math.min(Math.max(1, Math.round(n) || 1), MAX_COMPARE_COUNT)
    persist(COMPARE_COUNT_KEY, String(compareCount.value))
  }

  function toggleShowHooks() {
    showHooks.value = !showHooks.value
    localStorage.setItem(SHOW_HOOKS_KEY, showHooks.value ? '1' : '0')
    // if the cursor was stopped on a hook that just got hidden, realign it to a
    // visible step (setCursor snaps on its own).
    if (!showHooks.value && !live.value && events.value.length) setCursor(cursor.value)
  }

  async function select(eventId: number, focus: DetailFocus = null) {
    selectedEventId.value = eventId
    detailFocus.value = focus
    detailError.value = false
    if (detailCache.value[eventId]) return
    detailLoading.value = true
    try {
      const detail = await fetchEventDetail(eventId)
      if (selectedEventId.value !== eventId) return // selection moved on
      detailCache.value = { ...detailCache.value, [eventId]: detail }
    } catch {
      if (selectedEventId.value === eventId) detailError.value = true
    } finally {
      if (selectedEventId.value === eventId) detailLoading.value = false
    }
  }

  function clearSelection() {
    selectedEventId.value = null
    detailFocus.value = null
    detailError.value = false
  }

  /**
   * Removes a session locally from state (used both by the delete action and
   * by the WS session_removed message). If it's the currently open one,
   * resets the selection and current events: the view will handle any
   * redirect.
   */
  function removeSessionLocal(id: string) {
    if (sessions.value[id]) {
      const next = { ...sessions.value }
      delete next[id]
      sessions.value = next
    }
    if (unseenCounts.value[id] != null) {
      const nextUnseen = { ...unseenCounts.value }
      delete nextUnseen[id]
      unseenCounts.value = nextUnseen
    }
    if (currentSessionId.value === id) {
      currentSessionId.value = null
      events.value = []
      stats.value = []
    }
    if (featuredSessionId.value === id) featuredSessionId.value = null
  }

  /**
   * Deletes the given sessions via API (cascading to children server-side)
   * and updates local state without depending on the WS, which might not be
   * connected. Returns the ids actually removed (including descendants).
   */
  async function deleteSessions(ids: string[]): Promise<string[]> {
    const deleted = await apiDeleteSessions(ids)
    // remove both the requested ids and the descendants reported by the server.
    for (const id of new Set([...ids, ...deleted])) removeSessionLocal(id)
    return deleted
  }

  /**
   * Loads (with caching) a session's stats for the dashboard, without
   * touching `stats`/`currentSessionId` used by SessionView. `force` reloads
   * bypassing the cache (useful for live sessions that accumulate round trips).
   */
  async function loadStatsFor(id: string, force = false): Promise<StatsItem[]> {
    if (!force && statsBySession.value[id]) return statsBySession.value[id]
    // Callers that ask for the same session while a request is in flight share
    // it: opening a timeline used to fire one /stats from loadSession plus one
    // per useSessionStats instance, and each makes the server re-read the whole
    // session.
    const pending = statsInFlight.get(id)
    if (pending) return pending
    const request = fetchSessionStats(id)
      .then((st) => {
        statsBySession.value = { ...statsBySession.value, [id]: st }
        return st
      })
      .finally(() => statsInFlight.delete(id))
    statsInFlight.set(id, request)
    return request
  }

  function openContextInventory() {
    contextInventoryOpen.value = true
  }
  function closeContextInventory() {
    contextInventoryOpen.value = false
  }

  return {
    // state
    sessions,
    currentSessionId,
    featuredSessionId,
    recentSessionIds,
    compareCount,
    events,
    stats,
    statsBySession,
    live,
    cursor,
    selectedEventId,
    detailFocus,
    detailCache,
    detailLoading,
    detailError,
    wsConnected,
    unseenCounts,
    contextInventoryOpen,
    showHooks,
    // getters
    sessionTree,
    currentSession,
    visibleEvents,
    selectedDetail,
    playerSteps,
    playerPosition,
    cursorEvent,
    newArtifactsByEvent,
    cumulativeArtifacts,
    // actions
    init,
    openSession,
    onWsMessage,
    pause,
    goLive,
    setCursor,
    step,
    toggleShowHooks,
    isPlayerStep,
    select,
    clearSelection,
    deleteSessions,
    loadStatsFor,
    setCompareCount,
    openContextInventory,
    closeContextInventory,
  }
})
