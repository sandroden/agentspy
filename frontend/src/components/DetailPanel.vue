<script setup lang="ts">
// Detail panel (L4): shows the full payload of the selected event
// (spy.selectedDetail, lazy-fetch handled by the store) in horizontal tabs.
// For round_trip: Summary | Request | Response | Delta | JSON. For hook/mcp:
// Summary | (Call, mcp only) | JSON.
import { computed, provide, ref, watch, watchEffect } from 'vue'
import { useSpyStore } from '../stores/spy'
import { fetchEventDetail } from '../api/client'
import type { EventDetail, EventSummary } from '../types'
import { advisorPassTokens, usageIterations } from '../utils/advisor'
import { usageDonut } from '../utils/donut'
import { advisorCost, estimateCost, formatCost, sumCosts } from '../utils/pricing'
import { cacheWriteTiers } from '../utils/cache'
import { formatDuration, formatTime, formatTokens } from '../utils/format'
import { messageDelta } from '../utils/messageDelta'
import { abbreviateModel } from '../utils/model'
import { isSideQuestion, sideQuestionInput, sideQuestionThread } from '../utils/sideQuestion'
import {
  isAutomaticSideCall,
  isInterruptedSideCall,
  isSideCall,
  previousOnMainLine,
  SIDE_CALLS,
  sideCallCountParts,
  sideCallKind,
  sideCallReadTokens,
  type SideCallCounts,
} from '../utils/sideCall'
import { CUT, cutCause, interruptionLinks, isCutRoundTrip, markerAfter, rejectedTools, startedBlocks, whileWorkingText } from '../utils/interruption'
import Collapsible from './detail/Collapsible.vue'
import ContentBlock from './detail/ContentBlock.vue'
import JsonTree from './detail/JsonTree.vue'
import MessageBlock from './detail/MessageBlock.vue'
import AdvisorPassDetail from './detail/AdvisorPassDetail.vue'
import UsageDonut from './detail/UsageDonut.vue'
import { compactViewKey, cwdKey } from './detail/detailKeys'

// -- compact system-reminder view ------------------------------------------
// Collapses <system-reminder> sections inside text blocks (see
// SystemReminderText.vue). Persisted in localStorage and provided to descendants.
const COMPACT_KEY = 'agentspy.compactView'
const compactView = ref(localStorage.getItem(COMPACT_KEY) === '1')
provide(compactViewKey, compactView)
watch(compactView, (v) => localStorage.setItem(COMPACT_KEY, v ? '1' : '0'))

type AnyRecord = Record<string, any>
type TabId = 'summary' | 'request' | 'response' | 'delta' | 'call' | 'json'

const spy = useSpyStore()

const detail = computed<EventDetail | null>(() => spy.selectedDetail)

// session cwd of the selected event, made available to descendants
// (JsonTree, ContentBlock, MessageBlock, SystemReminderText) to relativize
// file paths shown in the payload.
const cwd = computed<string | null | undefined>(() =>
  detail.value?.session_id ? spy.sessions[detail.value.session_id]?.cwd : null
)
provide(cwdKey, cwd)

// The selection survives a session switch on purpose: it lets you keep a round
// trip open while looking at another session. The event then no longer belongs
// to the open session, so say it out loud — otherwise its model and tokens read
// as the current session's. Only a notice: the panel is NOT refreshed or cleared.
const foreignSession = computed(() => {
  const sid = detail.value?.session_id
  const open = spy.currentSessionId
  if (!sid || !open || sid === open) return null
  const s = spy.sessions[sid]
  return { name: s?.tag || s?.title || sid, model: s?.model ?? null }
})

function asRecord(v: unknown): AnyRecord {
  return v !== null && typeof v === 'object' ? (v as AnyRecord) : {}
}

const payload = computed<AnyRecord>(() => asRecord(detail.value?.payload))

// -- tabs -------------------------------------------------------------------

const activeTab = ref<TabId>('summary')

// Changing event keeps the current tab (e.g. Delta, to compare consecutive
// round trips); it only resets to Summary if the tab doesn't exist for the
// new event type (e.g. from round_trip to hook).
watch(
  () => [spy.selectedEventId, detail.value?.kind] as const,
  () => {
    if (!detail.value) return
    if (!tabs.value.some((t) => t.id === activeTab.value)) activeTab.value = 'summary'
  }
)

/** Icon shown for each tab; the label becomes a hover tooltip instead of on-button text. */
const TAB_ICON: Record<TabId, string> = {
  summary: '☰',
  request: '↑',
  response: '↓',
  delta: '±',
  call: '⇄',
  json: '{ }',
}

function withIcons(list: { id: TabId; label: string }[]): { id: TabId; label: string; icon: string }[] {
  return list.map((t) => ({ ...t, icon: TAB_ICON[t.id] }))
}

const tabs = computed<{ id: TabId; label: string; icon: string }[]>(() => {
  const kind = detail.value?.kind
  if (kind === 'round_trip') {
    return withIcons([
      { id: 'summary', label: 'Summary' },
      { id: 'request', label: 'Request' },
      { id: 'response', label: 'Response' },
      { id: 'delta', label: 'Delta' },
      { id: 'json', label: 'JSON' },
    ])
  }
  if (kind === 'mcp') {
    return withIcons([
      { id: 'summary', label: 'Summary' },
      { id: 'call', label: 'Call' },
      { id: 'json', label: 'JSON' },
    ])
  }
  return withIcons([
    { id: 'summary', label: 'Summary' },
    { id: 'json', label: 'JSON' },
  ])
})

// -- summary -----------------------------------------------------------------

const rawUsage = computed<AnyRecord>(() => asRecord(payload.value.response).usage ?? {})

/**
 * Token distribution of the main model (utils/donut, drawn by UsageDonut): the
 * usage columns, i.e. the context of the FIRST pass — what the gauge shows.
 */
const mainPass = computed(() =>
  detail.value?.kind === 'round_trip' && detail.value.usage ? detail.value.usage : null
)
const mainDonut = computed(() => usageDonut(mainPass.value))

/**
 * The passes the API made inside this round trip (`usage.iterations`), shown
 * only when there is more than one: with the advisor it reads message →
 * advisor_message → message. The donut above is the FIRST pass (the context
 * occupancy the columns carry); the advisor's tokens are in none of its slices.
 */
const iterations = computed(() =>
  detail.value?.kind === 'round_trip' ? usageIterations(rawUsage.value) : []
)
/** Estimated cost of the advisor's pass against the whole round trip's (usage
 *  at the main model's rates + the advisor at its own: utils/pricing). */
const passCosts = computed(() => {
  const advisor = advisorCost(advisorPass.value, detail.value?.model)
  const main = mainPass.value ? estimateCost(mainPass.value, detail.value?.model) : 0
  return { advisor, total: sumCosts(main, advisor) }
})

/**
 * ADVISOR-PASS mode: the panel was opened from the timeline's advisor sub-card
 * (`spy.detailFocus`), so it shows that pass as an entity of its own
 * (AdvisorPassDetail) instead of the round trip's tabs. Any other selection
 * resets the focus; "inside round trip #n" goes back to the round trip.
 */
const advisorMode = computed(
  () => spy.detailFocus === 'advisor' && detail.value?.kind === 'round_trip',
)

function openRoundTrip(tab: TabId = 'summary') {
  if (!detail.value) return
  activeTab.value = tab
  void spy.select(detail.value.id)
}

/** The advisor's own pass, for the second donut: same conversation, another
 *  model, nothing from cache — the contrast with the first donut is the point. */
const advisorPass = computed(() => advisorPassTokens(iterations.value))

/**
 * Split of cache_write by cache TTL (5 minutes vs 1 hour), read from the usage
 * columns the server derives from `usage.cache_creation`. Didactic: shows
 * *which* TTL Claude Code chose for the freshly written tokens — and it is also
 * what the two tiers cost (2×input at 1h, 1.25× at 5m). Empty tiers are
 * omitted; the "n/a" row appears only for providers that don't report the TTL.
 */
const cacheCreationSplit = computed<{ label: string; value: number }[] | null>(() => {
  const u = detail.value?.usage
  if (detail.value?.kind !== 'round_trip' || !u) return null
  const t = cacheWriteTiers(u)
  const parts: { label: string; value: number }[] = []
  if (t.h1 > 0) parts.push({ label: '1h', value: t.h1 })
  if (t.m5 > 0) parts.push({ label: '5m', value: t.m5 })
  if (t.unknown > 0) parts.push({ label: 'TTL n/a', value: t.unknown })
  return parts.length ? parts : null
})

/** Position of this round trip among the round trips of the same turn (n/total), for the header badge.
 *  The main line only, like the timeline: a side call is not a step of the turn. */
const roundTripPosition = computed<{ index: number; total: number } | null>(() => {
  const d = detail.value
  if (!d || d.kind !== 'round_trip' || d.turn_index == null || isSideCall(d)) return null
  const sameTurn = spy.events.filter(
    (e) =>
      e.kind === 'round_trip' &&
      e.session_id === d.session_id &&
      e.turn_index === d.turn_index &&
      !isSideCall(e)
  )
  const idx = sameTurn.findIndex((e) => e.id === d.id)
  if (idx === -1) return null
  return { index: idx + 1, total: sameTurn.length }
})

/**
 * A side question (`/btw`, see utils/sideQuestion): the question (from the event
 * summary — the detail row does not carry it), its place in the session's
 * thread and what it read. null for any other event.
 */
const sideQuestion = computed(() => {
  const d = detail.value
  if (!d || d.kind !== 'round_trip' || !isSideQuestion(d)) return null
  const sessionEvents = spy.events.filter((e) => e.session_id === d.session_id)
  const place = sideQuestionThread(sessionEvents).get(d.id)
  return {
    question: sessionEvents.find((e) => e.id === d.id)?.btw_question ?? null,
    place,
    input: sideQuestionInput(place?.earlier ?? 0),
    read: d.usage ? sideCallReadTokens(d.usage) : null,
  }
})

/**
 * A side call Claude Code made on its own (suggestion, recap — see
 * utils/sideCall): what it answered, what it read. null for any other event.
 * The answer comes from the response itself (the summary snippet is cut).
 */
const autoSideCall = computed(() => {
  const d = detail.value
  if (!d || d.kind !== 'round_trip' || !isAutomaticSideCall(d)) return null
  const kind = sideCallKind(d) as 'suggestion' | 'recap'
  const answer = responseContent.value
    .filter((b) => b?.type === 'text' && typeof b.text === 'string')
    .map((b) => b.text as string)
    .join('\n')
    .trim()
  return {
    kind,
    info: SIDE_CALLS[kind],
    answer: answer || null,
    read: d.usage ? sideCallReadTokens(d.usage) : null,
    failed: d.status != null && d.status >= 400,
    interrupted: isInterruptedSideCall(d),
  }
})

// -- user interruptions (see utils/interruption) --------------------------------

/** The interruptions of this session: all its events, not the player's slice. */
const sessionInterruptions = computed(() => {
  const d = detail.value
  if (!d || d.kind !== 'round_trip') return new Map()
  return interruptionLinks(spy.events.filter((e) => e.session_id === d.session_id))
})

/** The list row of this event: the summary fields the detail row does not carry. */
const listRow = computed(() => spy.events.find((e) => e.id === detail.value?.id) ?? null)

/**
 * A round trip whose stream was cut while Claude wrote: who cut it, what it
 * read (real, paid for), what it lost (everything it wrote). null otherwise.
 */
const cutRoundTrip = computed(() => {
  const d = detail.value
  const row = listRow.value
  if (!d || !row || !isCutRoundTrip(row)) return null
  const links = sessionInterruptions.value
  const cause = cutCause(row, links)
  const closedBy = row.truncated?.closed_by ?? null
  const who =
    closedBy === 'client'
      ? 'Claude Code closed the stream — the proxy saw the client go away'
      : closedBy === 'upstream_error'
        ? 'a network error between the proxy and the API'
        : cause === 'you'
          ? 'not recorded (captured before the proxy noted it) — the marker in the next request says it was you'
          : 'not recorded, and no later request explains it'
  const partial = responseContent.value
    .filter((b) => b?.type === 'text' && typeof b.text === 'string')
    .map((b) => b.text as string)
    .join('\n')
    .trim()
  return {
    cause,
    info: CUT[cause],
    who,
    started: startedBlocks(row.truncated?.blocks ?? []),
    partial: partial || null,
    next: markerAfter(row, links),
    read: d.usage ? sideCallReadTokens(d.usage) : null,
    output: d.usage?.output_tokens ?? 0,
  }
})

/** Positions of this response's tool calls the user interrupted (the next request rejects them). */
const stoppedHere = computed(() => {
  const d = detail.value
  if (!d) return null
  const idx = rejectedTools(sessionInterruptions.value).get(d.id)
  if (!idx) return null
  const link = [...sessionInterruptions.value.values()].find((l) => l.previous?.id === d.id) ?? null
  return { count: idx.length, next: link?.marker ?? null }
})

type ResumeBlock = { kind: 'tool_result' | 'rejected' | 'marker' | 'reminder' | 'prompt' | 'other'; text: string }

/**
 * A request carrying the interruption marker: its last user message, block by
 * block, read from the payload — the results, the marker, the new prompt, one
 * message appended to the same context. null otherwise.
 */
const resumed = computed(() => {
  const d = detail.value
  const link = d ? sessionInterruptions.value.get(d.id) : null
  if (!d || !link) return null
  const msgs = messages.value
  let index = -1
  for (let i = msgs.length - 1; i >= 0; i--) {
    if (msgs[i]?.role === 'user') {
      index = i
      break
    }
  }
  const content = index >= 0 ? msgs[index].content : []
  const raw: AnyRecord[] = Array.isArray(content) ? content : [{ type: 'text', text: String(content ?? '') }]
  const blocks: ResumeBlock[] = raw.map((b) => {
    if (b?.type === 'tool_result') {
      const c = b.content
      const text = typeof c === 'string' ? c : Array.isArray(c) ? c.map((x: AnyRecord) => x?.text ?? '').join(' ') : ''
      const rejected = link.info.rejected_tool_ids.includes(b.tool_use_id)
      return { kind: rejected ? 'rejected' : 'tool_result', text: text.replace(/\s+/g, ' ').trim().slice(0, 160) }
    }
    const text = typeof b?.text === 'string' ? b.text.trim() : ''
    if (b?.type !== 'text') return { kind: 'other', text: String(b?.type ?? '?') }
    if (text.startsWith('[Request interrupted by user')) return { kind: 'marker', text }
    if (text.startsWith('<system-reminder>')) return { kind: 'reminder', text: 'a <system-reminder> of Claude Code' }
    return { kind: 'prompt', text: text.slice(0, 300) }
  })
  return {
    link,
    // "✋ sent while…" → "Sent while…": the box's label already has the hand
    when: whileWorkingText(link).replace(/^✋ s/, 'S'),
    index,
    total: msgs.length,
    blocks,
    read: d.usage ? sideCallReadTokens(d.usage) : null,
  }
})

const RESUME_LABEL: Record<ResumeBlock['kind'], string> = {
  tool_result: 'tool result',
  rejected: 'tool result · rejected',
  marker: 'marker',
  reminder: 'reminder',
  prompt: 'your prompt',
  other: 'block',
}

/** Main hook payload fields, excluding those already shown in the header. */
const hookFields = computed<[string, unknown][]>(() => {
  if (detail.value?.kind !== 'hook') return []
  return Object.entries(payload.value).filter(([k]) => k !== 'tag' && k !== 'hook_event_name')
})

function isPrimitive(v: unknown): boolean {
  return v === null || (typeof v !== 'object' && !Array.isArray(v))
}

// -- request -----------------------------------------------------------------

const requestBody = computed<AnyRecord>(() => (asRecord(payload.value.request).normalized ?? asRecord(payload.value.request).body ?? {}))

const systemBlocks = computed<{ text: string }[]>(() => {
  const s = requestBody.value.system
  if (!s) return []
  if (typeof s === 'string') return [{ text: s }]
  if (Array.isArray(s)) return s.map((b) => ({ text: String(b?.text ?? '') }))
  return []
})

const tools = computed<AnyRecord[]>(() => requestBody.value.tools ?? [])
const messages = computed<AnyRecord[]>(() => requestBody.value.messages ?? [])

// -- response -----------------------------------------------------------------

const response = computed<AnyRecord>(() => payload.value.response ?? {})
const responseMessage = computed<AnyRecord>(() => asRecord(response.value.message ?? response.value.body))
const responseContent = computed<AnyRecord[]>(() =>
  Array.isArray(responseMessage.value.content) ? responseMessage.value.content : []
)

// -- delta ---------------------------------------------------------------------

const prevDetailCache = ref<Record<number, EventDetail>>({})
const prevLoading = ref(false)
const prevError = ref(false)

/** Previous round trip of the same session on the main line, by ts_start: a
 *  side call (/btw, suggestion, recap) in between is skipped (see utils/sideCall). */
const previousEvent = computed<EventSummary | null>(() => {
  const d = detail.value
  if (!d || d.kind !== 'round_trip') return null
  return previousOnMainLine(spy.events, d)
})

/** Side calls between the previous main round trip and this one, by kind: said
 *  out loud, or the reader would look for the one right above in the timeline.
 *  Every attempt counts here (a rejected one is a request too). */
const skippedSideCalls = computed(() => {
  const d = detail.value
  const prev = previousEvent.value
  if (!d || !prev) return null
  const between = spy.events.filter(
    (e) =>
      e.session_id === d.session_id &&
      e.kind === 'round_trip' &&
      isSideCall(e) &&
      (e.ts_start ?? 0) > (prev.ts_start ?? 0) &&
      (e.ts_start ?? 0) < (d.ts_start ?? 0)
  )
  if (!between.length) return null
  const byKind: SideCallCounts = { btw: 0, suggestion: 0, recap: 0 }
  for (const e of between) byKind[sideCallKind(e) as keyof SideCallCounts]++
  const parts = sideCallCountParts(byKind)
  return { count: between.length, text: parts.map((p) => p.text).join(' · ') }
})

/** Fetch the previous round trip's detail; extracted so the Delta tab's retry
 *  button can re-run it (clearing prevError alone wouldn't re-trigger the watch). */
function loadPrev() {
  const evt = previousEvent.value
  if (!evt || prevDetailCache.value[evt.id]) return
  prevError.value = false
  prevLoading.value = true
  fetchEventDetail(evt.id)
    .then((d) => {
      prevDetailCache.value = { ...prevDetailCache.value, [evt.id]: d }
    })
    .catch(() => {
      prevError.value = true
    })
    .finally(() => {
      prevLoading.value = false
    })
}

watchEffect(() => {
  if (activeTab.value !== 'delta' || !previousEvent.value) return
  loadPrev()
})

const previousDetail = computed<EventDetail | null>(() =>
  previousEvent.value ? (prevDetailCache.value[previousEvent.value.id] ?? null) : null
)

function reqBodyOf(d: EventDetail | null): AnyRecord {
  const request = asRecord(asRecord(d?.payload).request)
  return request.normalized ?? request.body ?? {}
}

function analysisOf(d: EventDetail | null): AnyRecord {
  return asRecord(asRecord(d?.payload).request).analysis ?? {}
}

const delta = computed(() =>
  messageDelta(previousDetail.value ? reqBodyOf(previousDetail.value) : null, reqBodyOf(detail.value)),
)

const addedMessages = computed<AnyRecord[]>(() => delta.value.added)

const tokenDelta = computed(() => {
  if (!previousDetail.value || !detail.value) return null
  const cur = detail.value.usage
  const prev = previousDetail.value.usage
  return {
    input: cur.input_tokens - prev.input_tokens,
    output: cur.output_tokens - prev.output_tokens,
    cache_read: cur.cache_read_tokens - prev.cache_read_tokens,
    cache_write: cur.cache_write_tokens - prev.cache_write_tokens,
  }
})

const charDelta = computed(() => {
  if (!previousDetail.value) return null
  const cur = analysisOf(detail.value)
  const prev = analysisOf(previousDetail.value)
  return {
    system: (cur.system_chars ?? 0) - (prev.system_chars ?? 0),
    tools: (cur.tools?.chars ?? 0) - (prev.tools?.chars ?? 0),
    messages: (cur.messages?.chars ?? 0) - (prev.messages?.chars ?? 0),
  }
})

function fmtDelta(n: number | null | undefined): string {
  if (n == null) return '—'
  const s = formatTokens(n)
  return n > 0 ? `+${s}` : s
}

// -- call (mcp) --------------------------------------------------------------

const mcpParams = computed(() => payload.value.params)
const mcpResult = computed(() => payload.value.result)
const mcpError = computed(() => payload.value.error)

// -- json ----------------------------------------------------------------------

const copied = ref(false)

/** Retry the detail fetch for the selected event (cache miss on error → refetch). */
function retryDetail() {
  if (spy.selectedEventId != null) void spy.select(spy.selectedEventId, spy.detailFocus)
}

async function copyJson() {
  if (!detail.value) return
  try {
    await navigator.clipboard.writeText(JSON.stringify(detail.value.payload, null, 2))
    copied.value = true
    setTimeout(() => {
      copied.value = false
    }, 1500)
  } catch {
    // clipboard unavailable (e.g. insecure context): fail silently
  }
}
</script>

<template>
  <div class="detail-panel" :class="{ foreign: foreignSession }">
    <p v-if="spy.selectedEventId == null" class="placeholder">No event selected</p>
    <div v-else-if="spy.detailLoading" class="spinner-wrap">
      <span class="spinner"></span>
      loading detail…
    </div>
    <div v-else-if="spy.detailError || !detail" class="error-retry">
      <p>Failed to load event detail.</p>
      <button class="retry-btn" @click="retryDetail">Retry</button>
    </div>
    <template v-else>
      <header class="header">
        <div class="title-row">
          <template v-if="advisorMode">
            <span class="kind-title kind-title--advisor">🧭 advisor pass</span>
            <button
              type="button"
              class="parent-link"
              title="The advisor ran inside this round trip's HTTP call: open the round trip"
              @click="openRoundTrip()"
            >
              inside round trip
              <template v-if="roundTripPosition">#{{ roundTripPosition.index }}/{{ roundTripPosition.total }}</template>
              ↩
            </button>
          </template>
          <template v-else-if="sideQuestion">
            <span class="kind-title kind-title--btw">💬 side question (/btw)</span>
            <span
              v-if="sideQuestion.place && sideQuestion.place.total > 1"
              class="rt-pill rt-pill--btw"
              title="its place in the thread of side questions of this session"
              >#{{ sideQuestion.place.ordinal }}/{{ sideQuestion.place.total }}</span
            >
          </template>
          <template v-else-if="autoSideCall">
            <span class="kind-title kind-title--btw">{{ autoSideCall.info.emoji }} {{ autoSideCall.info.title }}</span>
            <span class="rt-pill rt-pill--auto" title="started by Claude Code on its own, not by you">⚙ auto</span>
          </template>
          <template v-else-if="roundTripPosition">
            <span class="kind-title">round trip</span>
            <span class="rt-pill">#{{ roundTripPosition.index }}/{{ roundTripPosition.total }}</span>
            <span v-if="cutRoundTrip" class="kind-cut" :title="cutRoundTrip.info.title">{{ cutRoundTrip.info.badge }}</span>
            <span v-else-if="resumed" class="kind-cut" title="This request tells the model about an interruption">✋ after an interruption</span>
          </template>
          <template v-else>
            <span class="kind-badge" :class="detail.kind">{{ detail.kind }}</span>
            <span v-if="detail.subkind" class="subkind">{{ detail.subkind }}</span>
          </template>
          <button class="close-btn" title="close" @click="spy.clearSelection()">✕</button>
        </div>
        <p v-if="foreignSession" class="foreign-note">
          another session:
          <strong>{{ foreignSession.name }}</strong>
          <span v-if="foreignSession.model">· {{ abbreviateModel(foreignSession.model) }}</span>
        </p>
        <div class="meta-row">
          <span v-if="detail.turn_index != null">turn {{ detail.turn_index }}</span>
          <span>{{ formatTime(detail.ts_start) }}</span>
          <span>{{ formatDuration(detail.duration_s) }}</span>
          <label v-if="detail.kind === 'round_trip'" class="compact-toggle" title="collapse system-reminder sections">
            <input type="checkbox" v-model="compactView" />
            <span>compact view</span>
          </label>
        </div>
      </header>

      <div v-if="advisorMode" class="tab-content">
        <AdvisorPassDetail :detail="detail" @open-request="openRoundTrip('request')" />
      </div>

      <nav v-if="!advisorMode" class="tabs">
        <button
          v-for="t in tabs"
          :key="t.id"
          :class="{ active: activeTab === t.id }"
          :title="t.label"
          @click="activeTab = t.id"
        >
          {{ t.icon }}
        </button>
      </nav>

      <div v-if="!advisorMode" class="tab-content">
        <!-- SUMMARY -->
        <section v-if="activeTab === 'summary'" class="tab-summary">
          <template v-if="detail.kind === 'round_trip'">
            <!-- a side question: the question first, then where its data came from and went -->
            <div v-if="sideQuestion" class="btw-box">
              <div class="btw-q-label">💬 the question you asked on the side</div>
              <p v-if="sideQuestion.question" class="btw-q">{{ sideQuestion.question }}</p>
              <dl class="btw-flow">
                <dt>in</dt>
                <dd>
                  <b>{{ sideQuestion.input }}</b>, as the main agent had it
                  <template v-if="sideQuestion.read"> — {{ sideQuestion.read }}</template>
                </dd>
                <dt>out</dt>
                <dd>
                  one answer, kept in the side thread: it is <b>never added to the main context</b> — the
                  next round trip of the main line carries neither the question nor the answer
                </dd>
                <dt>tools</dt>
                <dd>none — a separate, lightweight call: the reminder says “You have NO tools available”</dd>
              </dl>
              <p class="btw-note">
                The opposite of a sub-agent, whose input is a task of its own and whose result re-enters the
                parent's context. Here the input is everything, the output goes nowhere but to you.
              </p>
            </div>

            <!-- a side call Claude Code made on its own: who, what it answered, where its data went -->
            <div v-if="autoSideCall" class="btw-box">
              <div class="btw-q-label">⚙ made by Claude Code on its own — nobody typed it</div>
              <p class="auto-when">{{ autoSideCall.info.when }}</p>
              <template v-if="autoSideCall.answer">
                <div class="btw-q-label btw-q-label--answer">{{ autoSideCall.info.emoji }} {{ autoSideCall.info.outLabel }}</div>
                <p class="btw-q">“{{ autoSideCall.answer }}”</p>
              </template>
              <p v-else-if="autoSideCall.failed" class="btw-q btw-q--failed">
                Rejected by the API: Claude Code sends the same request again.
              </p>
              <p v-else-if="autoSideCall.interrupted" class="btw-q btw-q--failed">
                Interrupted: the stream was closed before any answer — HTTP 200, but no usage and no stop
                reason were reported, so how much it read is not known.
              </p>
              <dl class="btw-flow">
                <dt>in</dt>
                <dd>
                  <b>the whole main context</b>, as the main agent had it, plus Claude Code's instruction
                  <template v-if="autoSideCall.read"> — {{ autoSideCall.read }}</template>
                </dd>
                <dt>out</dt>
                <dd v-if="autoSideCall.interrupted">nothing — closed before any answer</dd>
                <dd v-else>{{ autoSideCall.info.out }}</dd>
                <dt>tools</dt>
                <dd>
                  the main line's {{ tools.length }}, sent unchanged — the request is the main line's own, which
                  is what lets it read the context from cache; it answers with text only
                </dd>
              </dl>
              <p class="btw-note">
                Nobody asked for it: like every automatic call it re-reads the whole context and is paid — mostly
                at the cache price, but at every {{ autoSideCall.kind === 'suggestion' ? 'turn end' : 'pause' }}.
              </p>
            </div>

            <!-- a stream cut while Claude wrote: who cut it, what it read, what it lost -->
            <div v-if="cutRoundTrip" class="btw-box btw-box--interrupt">
              <div class="btw-q-label">{{ cutRoundTrip.info.badge }}</div>
              <p class="btw-q">The stream was closed while Claude was writing — {{ cutRoundTrip.started }}.</p>
              <p v-if="cutRoundTrip.partial" class="cut-partial">“{{ cutRoundTrip.partial }}…”</p>
              <dl class="btw-flow">
                <dt>in</dt>
                <dd>
                  <b>the whole context</b>, like any round trip
                  <template v-if="cutRoundTrip.read"> — {{ cutRoundTrip.read }}</template>: real, and paid for
                </dd>
                <dt>out</dt>
                <dd>
                  <b>nothing enters the context</b>: the next request re-sends the same messages, without this
                  partial answer, plus the interruption marker and the new prompt
                </dd>
                <dt>output</dt>
                <dd>
                  {{ cutRoundTrip.output }} tokens is the count announced when the stream started; the final count
                  comes with the end of the message, which never arrived — what was billed for the output is not known
                </dd>
                <dt>who</dt>
                <dd>{{ cutRoundTrip.who }}</dd>
              </dl>
              <button v-if="cutRoundTrip.next" type="button" class="flow-link" @click="spy.select(cutRoundTrip.next.id)">
                → the request that tells the model (turn {{ cutRoundTrip.next.turn_index ?? '—' }})
              </button>
            </div>

            <!-- the request that carries the marker: one message appended to the same context -->
            <div v-if="resumed" class="btw-box btw-box--interrupt">
              <div class="btw-q-label">✋ after an interruption</div>
              <p class="btw-q">{{ resumed.when }}</p>
              <p class="auto-when">
                Claude Code tells the model only now. <code>messages[{{ resumed.index }}]</code>, the last of
                {{ resumed.total }}, is <b>one user message appended to the same context</b> — not a new
                conversation<template v-if="resumed.read">: {{ resumed.read }}</template>.
              </p>
              <ol class="resume-blocks">
                <li v-for="(b, i) in resumed.blocks" :key="i" :class="`resume-block resume-block--${b.kind}`">
                  <span class="resume-kind">{{ RESUME_LABEL[b.kind] }}</span>
                  <span class="resume-text">{{ b.text }}</span>
                </li>
              </ol>
              <p v-if="resumed.link.info.phase === 'tool'" class="btw-note">
                A tool was running: its result is Claude Code's rejection, and the command's output never reached the
                model. Whether the command had already done something is not in the payload.
              </p>
              <p v-else class="btw-note">
                Claude was writing: nothing of the cut answer is here —
                {{ resumed.link.cut ? 'the messages before this one are the cut request\'s, unchanged' : 'that round trip was not recorded' }}.
              </p>
              <button
                v-if="resumed.link.previous && resumed.link.previousInterrupted"
                type="button"
                class="flow-link"
                @click="spy.select(resumed.link.previous.id)"
              >
                ← the interrupted round trip
              </button>
              <p v-else-if="resumed.link.previous" class="btw-note">
                The interrupted round trip is not among the recorded ones: the history holds steps the proxy never saw.
              </p>
            </div>

            <!-- this response asked for a tool the user then interrupted -->
            <div v-if="stoppedHere" class="btw-box btw-box--interrupt">
              <div class="btw-q-label">✋ interrupted by you while the tool ran</div>
              <p class="auto-when">
                {{ stoppedHere.count === 1 ? 'The tool call' : `${stoppedHere.count} tool calls` }} of this response
                never delivered an output: the next request carries Claude Code's rejection as the result, then the
                interruption marker and your new prompt.
              </p>
              <button v-if="stoppedHere.next" type="button" class="flow-link" @click="spy.select(stoppedHere.next.id)">
                → the request that tells the model
              </button>
            </div>

            <table class="kv">
              <tbody>
                <tr>
                  <td>model</td>
                  <td>{{ detail.model ?? '—' }}</td>
                </tr>
                <tr>
                  <td>status</td>
                  <td>{{ detail.status ?? '—' }}</td>
                </tr>
                <tr>
                  <td>stop_reason</td>
                  <td>{{ detail.stop_reason ?? (cutRoundTrip ? '— (the stream was cut before it)' : '—') }}</td>
                </tr>
                <tr>
                  <td>ttfb</td>
                  <td>{{ formatDuration(detail.ttfb_s) }}</td>
                </tr>
                <tr>
                  <td>total duration</td>
                  <td>{{ formatDuration(detail.duration_s) }}</td>
                </tr>
              </tbody>
            </table>

            <div class="section-title">Token distribution</div>
            <div v-if="mainPass && mainDonut" class="donut-pair">
              <UsageDonut
                :tokens="mainPass"
                :title="advisorPass ? `pass 1 · main model · ${abbreviateModel(detail.model)}` : `main model · ${abbreviateModel(detail.model)}`"
                :cache-tiers="cacheCreationSplit"
              />
              <UsageDonut
                v-if="advisorPass"
                :tokens="advisorPass"
                :title="`pass 2 · 🧭 advisor · ${abbreviateModel(advisorPass.model ?? detail.model)}`"
                advisor
              />
            </div>
            <p v-else class="placeholder">no token usage recorded</p>
            <p v-if="advisorPass" class="donut-note">
              Same conversation, two readers. The main model finds {{ mainDonut?.cachePct ?? 0 }}% of it in
              <b>cache</b>; the advisor is another model and reads it all as <b>new input</b>, at full
              price — that is why it is the expensive pass of this round trip:
              ≈ <b>{{ formatCost(passCosts.advisor) }}</b> of its {{ formatCost(passCosts.total) }}.
            </p>
            <p v-else-if="mainDonut && mainDonut.cachePct >= 50" class="donut-note">
              Most of the context comes from <b>cache</b> (already-seen tokens), not new input — that
              is why long round trips stay cheap and fast.
            </p>
            <p v-else-if="mainDonut" class="donut-note">
              Only {{ mainDonut.cachePct }}% of the context comes from <b>cache</b>: the rest is new input,
              or is being written to cache now, at full price or more — a first request, or a prefix that
              changed.
            </p>

            <template v-if="iterations.length">
              <div class="section-title">Passes inside this round trip (usage.iterations)</div>
              <div class="iterations-wrap">
                <table class="iterations">
                  <thead>
                    <tr>
                      <th>pass</th>
                      <th>model</th>
                      <th>input</th>
                      <th title="cache_read_input_tokens">c.read</th>
                      <th title="cache_creation_input_tokens">c.write</th>
                      <th>output</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="(it, i) in iterations" :key="i" :class="{ advisor: it.type === 'advisor_message' }">
                      <td :title="it.type">{{ i + 1 }} · {{ it.type === 'advisor_message' ? 'advisor' : it.type }}</td>
                      <td :title="it.model ?? detail.model ?? ''">{{ abbreviateModel(it.model ?? detail.model) }}</td>
                      <td>{{ formatTokens(it.input_tokens) }}</td>
                      <td>{{ formatTokens(it.cache_read_tokens) }}</td>
                      <td>{{ formatTokens(it.cache_write_tokens) }}</td>
                      <td>{{ formatTokens(it.output_tokens) }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <p v-if="advisorPass" class="donut-note">
                One HTTP call, three model passes. Claude called the <b>advisor</b>, a server-side tool whose
                input is <code>{}</code>: there is no question, the API forwards the <b>whole conversation</b>
                to a second model. Its advice comes back as a block of the response and Claude re-reads the
                prompt (pass 3) to go on. The first donut is the usage the columns carry — the context of
                pass 1, the output of passes 1 and 3; the advisor's tokens are billed but are not context.
              </p>
            </template>

            <div class="section-title">Full usage (raw API)</div>
            <JsonTree :value="rawUsage" />

            <div v-if="detail.tool_names.length" class="section-title">Tools called</div>
            <div v-if="detail.tool_names.length" class="chips">
              <span v-for="name in detail.tool_names" :key="name" class="chip">{{ name }}</span>
            </div>
          </template>

          <template v-else-if="detail.kind === 'hook'">
            <table class="kv">
              <tbody>
                <tr>
                  <td>hook_event_name</td>
                  <td>{{ detail.subkind ?? '—' }}</td>
                </tr>
                <tr>
                  <td>session_id</td>
                  <td>{{ detail.session_id ?? '—' }}</td>
                </tr>
              </tbody>
            </table>
            <div class="section-title">Payload fields</div>
            <table class="kv">
              <tbody>
                <tr v-for="[k, v] in hookFields" :key="k">
                  <td>{{ k }}</td>
                  <td>
                    <span v-if="isPrimitive(v)">{{ v }}</span>
                    <JsonTree v-else :value="v" />
                  </td>
                </tr>
              </tbody>
            </table>
          </template>

          <template v-else-if="detail.kind === 'mcp'">
            <table class="kv">
              <tbody>
                <tr>
                  <td>method</td>
                  <td>{{ payload.method ?? detail.subkind ?? '—' }}</td>
                </tr>
                <tr>
                  <td>server</td>
                  <td>{{ payload.server_name ?? '—' }}</td>
                </tr>
                <tr>
                  <td>rpc_id</td>
                  <td>{{ payload.rpc_id ?? '—' }}</td>
                </tr>
                <tr>
                  <td>duration</td>
                  <td>{{ formatDuration(detail.duration_s) }}</td>
                </tr>
              </tbody>
            </table>
          </template>
        </section>

        <!-- REQUEST (round_trip only) -->
        <section v-else-if="activeTab === 'request'" class="tab-request">
          <p v-if="requestBody.context_status === 'partial'" class="placeholder">
            Partial context: a referenced response or server-side conversation was not captured.
          </p>
          <p v-else-if="requestBody.context_status === 'reconstructed'" class="placeholder">
            Context reconstructed from captured responses. JSON shows the original incremental request.
          </p>
          <div class="section-title">Instructions</div>
          <p v-if="systemBlocks.length === 0" class="placeholder">no system prompt</p>
          <Collapsible
            v-for="(b, i) in systemBlocks"
            :key="i"
            :title="systemBlocks.length > 1 ? `block ${i + 1}/${systemBlocks.length}` : 'system'"
            :meta="`${b.text.length.toLocaleString('en-US')} characters`"
          >
            <pre class="pre-wrap">{{ b.text }}</pre>
          </Collapsible>

          <div class="section-title">Tools ({{ tools.length }})</div>
          <p v-if="tools.length === 0" class="placeholder">no tools available</p>
          <Collapsible
            v-for="(t, i) in tools"
            :key="i"
            :title="t.name ?? `tool ${i}`"
            :meta="`schema ${JSON.stringify(t.input_schema ?? {}).length.toLocaleString('en-US')} chars`"
          >
            <p class="pre-wrap">{{ t.description ?? '(no description)' }}</p>
            <div class="label">input_schema</div>
            <JsonTree :value="t.input_schema" />
          </Collapsible>

          <div class="section-title">Messages ({{ messages.length }})</div>
          <MessageBlock v-for="(m, i) in messages" :key="i" :message="m" collapsible />
        </section>

        <!-- RESPONSE (round_trip only) -->
        <section v-else-if="activeTab === 'response'" class="tab-response">
          <div v-if="response.error" class="error-box">
            Error: {{ response.error }}
          </div>
          <template v-else>
            <p v-if="responseContent.length === 0" class="placeholder">no content</p>
            <ContentBlock v-for="(b, i) in responseContent" :key="i" :block="b" />
            <div class="section-title">Usage &amp; stop</div>
            <table class="kv">
              <tbody>
                <tr>
                  <td>stop_reason</td>
                  <td>{{ response.stop_reason ?? detail.stop_reason ?? '—' }}</td>
                </tr>
              </tbody>
            </table>
            <JsonTree :value="response.usage ?? {}" />
          </template>
        </section>

        <!-- DELTA (round_trip only) -->
        <section v-else-if="activeTab === 'delta'" class="tab-delta">
          <p v-if="!previousEvent" class="placeholder">
            First request of the conversation — all context is new.
          </p>
          <div v-else-if="prevLoading" class="spinner-wrap">
            <span class="spinner"></span>
            loading previous round trip…
          </div>
          <div v-else-if="prevError || !previousDetail" class="error-retry">
            <p>Failed to load the previous round trip.</p>
            <button class="retry-btn" @click="loadPrev">Retry</button>
          </div>
          <template v-else>
            <div class="section-title">Differences from the previous round trip</div>
            <p v-if="sideQuestion" class="placeholder">
              Compared with the main-line round trip it branched from: the added messages are what came
              after it — that round trip's answer, the earlier side questions if any — and the question.
            </p>
            <p v-else-if="autoSideCall" class="placeholder">
              Compared with the main-line round trip it branched from: the added messages are that round
              trip's answer and Claude Code's instruction — no earlier {{ autoSideCall.info.noun }}, they do
              not pile up.
            </p>
            <p v-else-if="skippedSideCalls" class="placeholder">
              Skipped in between ({{ skippedSideCalls.text }}): {{ skippedSideCalls.count === 1 ? 'a side call is' : 'side calls are' }}
              not part of the main context.
            </p>
            <table class="kv delta">
              <tbody>
                <tr>
                  <td>input (new)</td>
                  <td>{{ fmtDelta(tokenDelta?.input) }}</td>
                </tr>
                <tr>
                  <td>cache_read</td>
                  <td>{{ fmtDelta(tokenDelta?.cache_read) }}</td>
                </tr>
                <tr>
                  <td>cache_write</td>
                  <td>{{ fmtDelta(tokenDelta?.cache_write) }}</td>
                </tr>
                <tr>
                  <td>output</td>
                  <td>{{ fmtDelta(tokenDelta?.output) }}</td>
                </tr>
                <tr>
                  <td>system_chars</td>
                  <td>{{ fmtDelta(charDelta?.system) }}</td>
                </tr>
                <tr>
                  <td>tools_chars</td>
                  <td>{{ fmtDelta(charDelta?.tools) }}</td>
                </tr>
                <tr>
                  <td>messages_chars</td>
                  <td>{{ fmtDelta(charDelta?.messages) }}</td>
                </tr>
              </tbody>
            </table>

            <p v-if="!delta.comparable" class="placeholder">
              Message delta unavailable: the history was replaced or the captured context is partial.
            </p>
            <div v-else class="section-title">Added messages ({{ addedMessages.length }})</div>
            <p v-if="delta.rewritten.length" class="placeholder">
              {{ delta.rewritten.length }} earlier message(s) differ from the previous request (first: #{{
                delta.rewritten[0] + 1
              }}): the prompt cache is invalidated from there.
            </p>
            <p v-if="delta.comparable && addedMessages.length === 0" class="placeholder">
              no new messages compared to the previous round trip
            </p>
            <MessageBlock v-for="(m, i) in addedMessages" :key="i" :message="m" />
          </template>
        </section>

        <!-- CALL (mcp only) -->
        <section v-else-if="activeTab === 'call'" class="tab-call">
          <div v-if="mcpError" class="error-box">Error: <JsonTree :value="mcpError" /></div>
          <div class="section-title">Params</div>
          <JsonTree :value="mcpParams ?? {}" />
          <div class="section-title">Result</div>
          <p v-if="mcpResult === undefined" class="placeholder">no result (pending or failed)</p>
          <JsonTree v-else :value="mcpResult" />
        </section>

        <!-- raw JSON -->
        <section v-else-if="activeTab === 'json'" class="tab-json">
          <button class="copy-btn" @click="copyJson">{{ copied ? 'copied!' : 'copy' }}</button>
          <JsonTree :value="detail.payload" />
        </section>
      </div>
    </template>
  </div>
</template>

<style scoped>
.detail-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
}

/* Event from a session other than the open one: flagged, never auto-refreshed. */
.detail-panel.foreign {
  box-shadow: inset 3px 0 0 var(--c-tool, #f5a623);
}

.foreign-note {
  margin: 4px 0 0;
  font-size: 0.78em;
  color: var(--c-tool, #f5a623);
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  align-items: baseline;
}
.foreign-note strong {
  color: var(--text);
  font-weight: 600;
}

.placeholder {
  color: var(--muted);
  font-style: italic;
  padding: 1rem;
}

.hint {
  color: var(--muted);
  font-size: 0.82em;
  margin: 0 0 8px;
  line-height: 1.4;
}
.hint code {
  font-family: var(--mono, monospace);
  background: var(--surface, #f0f0f0);
  padding: 0 3px;
  border-radius: 3px;
}

.spinner-wrap {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  padding: 1.5rem 1rem;
  color: var(--muted);
}

.spinner {
  width: 14px;
  height: 14px;
  border: 2px solid var(--border);
  border-top-color: var(--accent);
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

.header {
  padding: 0.75rem 1rem 0.5rem;
  border-bottom: 1px solid var(--border);
}

.title-row {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}

/* round-trip header (see the "Readability Directions" design, Image 5):
   a plain "ROUND TRIP" heading plus a green filled pill for its position. */
.kind-title {
  font-size: 0.8rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--text);
}

.kind-title--advisor {
  color: var(--c-advisor);
}

.kind-title--btw {
  color: var(--c-btw);
}

.rt-pill.rt-pill--btw {
  background-color: var(--c-btw);
}

/* started by Claude Code, not by you: neutral, not the side-call colour */
.rt-pill.rt-pill--auto {
  background-color: var(--muted);
}

.auto-when {
  margin: 0.15rem 0 0.45rem;
  font-size: 0.78rem;
  color: var(--muted);
}

.btw-q-label--answer {
  margin-top: 0.1rem;
}

.btw-q--failed {
  color: var(--muted);
  font-style: italic;
  font-weight: 400;
  font-size: 0.82rem;
}

/* -- side question (/btw): the question and its data flow (Summary) -- */
.btw-box {
  --c-box: var(--c-btw);
  border: 1.5px dashed color-mix(in srgb, var(--c-box) 60%, var(--border));
  background-color: color-mix(in srgb, var(--c-box) 6%, var(--panel-alt));
  border-radius: 8px;
  padding: 0.6rem 0.75rem 0.65rem;
  margin-bottom: 0.8rem;
}

.btw-q-label {
  font-size: 0.68rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--c-box, var(--c-btw));
}

/* a user interruption: the user's own action, in the "You" blue */
.btw-box--interrupt {
  --c-box: var(--c-user);
}

.kind-cut {
  font: 600 0.72rem system-ui;
  color: var(--c-user);
  background-color: color-mix(in srgb, var(--c-user) 14%, transparent);
  padding: 0.1rem 0.5rem;
  border-radius: 99px;
}

.cut-partial {
  margin: -0.2rem 0 0.5rem;
  font-size: 0.82rem;
  font-style: italic;
  color: var(--muted);
  overflow-wrap: anywhere;
}

.resume-blocks {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
  margin: 0.2rem 0 0.4rem;
  padding: 0;
}

.resume-block {
  display: grid;
  grid-template-columns: 7.5rem 1fr;
  gap: 0.5rem;
  font-size: 0.78rem;
  line-height: 1.4;
  padding: 0.25rem 0.45rem;
  border-radius: 6px;
  background-color: var(--panel);
  border: 1px solid var(--border);
}

.resume-kind {
  font: 700 0.62rem system-ui;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--muted);
  padding-top: 0.15rem;
}

.resume-text {
  color: var(--text);
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

.resume-block--marker {
  border-color: color-mix(in srgb, var(--c-user) 55%, var(--border));
}

.resume-block--marker .resume-text {
  font-family: 'JetBrains Mono', ui-monospace, monospace;
  color: var(--c-user);
}

.resume-block--marker .resume-kind,
.resume-block--prompt .resume-kind {
  color: var(--c-user);
}

.resume-block--rejected {
  border-color: color-mix(in srgb, var(--c-tool) 55%, var(--border));
}

.resume-block--rejected .resume-kind {
  color: color-mix(in srgb, var(--c-tool) 70%, var(--text));
}

.resume-block--tool_result .resume-text,
.resume-block--reminder .resume-text {
  color: var(--muted);
}

.flow-link {
  margin-top: 0.5rem;
  border: 1px solid color-mix(in srgb, var(--c-box, var(--c-btw)) 40%, var(--border));
  background-color: color-mix(in srgb, var(--c-box, var(--c-btw)) 8%, transparent);
  color: var(--text);
  border-radius: 99px;
  padding: 2px 10px;
  font: inherit;
  font-size: 0.74rem;
  cursor: pointer;
}

.flow-link:hover {
  border-color: var(--c-box, var(--c-btw));
}

.btw-q {
  margin: 0.25rem 0 0.55rem;
  font-size: 0.95rem;
  line-height: 1.45;
  font-weight: 600;
  color: var(--text);
  overflow-wrap: anywhere;
}

.btw-flow {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 0.3rem 0.6rem;
  font-size: 0.78rem;
  line-height: 1.4;
  color: var(--muted);
}

.btw-flow dt {
  font: 700 0.62rem system-ui;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--c-box, var(--c-btw));
  padding-top: 0.15rem;
}

.btw-flow b {
  color: var(--text);
}

.btw-note {
  margin-top: 0.5rem;
  font-size: 0.74rem;
  line-height: 1.4;
  color: var(--muted);
  font-style: italic;
}

/* back to the round trip the advisor ran in */
.parent-link {
  border: 1px solid color-mix(in srgb, var(--c-advisor) 40%, var(--border));
  background-color: color-mix(in srgb, var(--c-advisor) 8%, transparent);
  color: var(--text);
  border-radius: 99px;
  padding: 1px 9px;
  font: inherit;
  font-size: 0.72rem;
  cursor: pointer;
  white-space: nowrap;
}

.parent-link:hover {
  border-color: var(--c-advisor);
}

.rt-pill {
  font: 700 0.68rem 'JetBrains Mono', ui-monospace, monospace;
  color: #fff;
  background-color: var(--c-llm);
  padding: 0.1rem 0.5rem;
  border-radius: 99px;
}

.kind-badge {
  font-size: 0.7rem;
  font-weight: 700;
  text-transform: uppercase;
  padding: 0.1rem 0.4rem;
  border-radius: 3px;
  background-color: var(--panel-alt);
  color: var(--accent);
}

.kind-badge.hook {
  color: var(--accent-live);
}

.kind-badge.mcp {
  color: var(--c-assistant);
}

.subkind {
  font-size: 0.8rem;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.close-btn {
  margin-left: auto;
  background: none;
  border: none;
  color: var(--muted);
  font-size: 1rem;
  cursor: pointer;
  line-height: 1;
  padding: 0.2rem 0.3rem;
}

.close-btn:hover {
  color: var(--danger);
}

.meta-row {
  display: flex;
  align-items: center;
  gap: 0.7rem;
  margin-top: 0.35rem;
  font-family: 'JetBrains Mono', ui-monospace, monospace;
  font-size: 0.72rem;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

.compact-toggle {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  margin-left: auto;
  cursor: pointer;
  user-select: none;
}

.compact-toggle input {
  cursor: pointer;
  accent-color: var(--accent);
}

/* the segmented tab bar sits on a subtle filled track so the container reads
   as a group (see design Image 7). --panel would match the surrounding panel
   and vanish, so use --border, one step darker. */
.tabs {
  display: flex;
  gap: 4px;
  margin: 0.6rem 0.75rem;
  background-color: var(--border);
  border-radius: 9px;
  padding: 4px;
  overflow-x: auto;
}

.tabs button {
  flex: 1;
  background: none;
  border: none;
  border-radius: 6px;
  color: var(--muted);
  padding: 0.4rem 0.5rem;
  font-size: 0.95rem;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  text-align: center;
}

.tabs button:hover {
  color: var(--text);
}

.tabs button.active {
  color: var(--text);
  background-color: var(--panel-alt);
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.08);
}

.tab-content {
  flex: 1;
  overflow-y: auto;
  padding: 0.75rem 1rem 1.5rem;
}

.section-title {
  font-size: 0.75rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  color: var(--muted-faint);
  margin: 0.9rem 0 0.4rem;
}

.section-title:first-child {
  margin-top: 0;
}

.label {
  font-size: 0.72rem;
  color: var(--muted);
  margin: 0.3rem 0 0.15rem;
}

.kv {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.82rem;
}

.kv td {
  padding: 0.2rem 0.4rem 0.2rem 0;
  vertical-align: top;
}

.kv td:first-child {
  color: var(--muted);
  white-space: nowrap;
  width: 1%;
}

.kv.delta td:last-child {
  font-variant-numeric: tabular-nums;
  font-weight: 600;
}

/* -- token-distribution donuts (Summary): side by side when the panel is wide
   enough for two, stacked otherwise -- */
.donut-pair {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}

.donut-note {
  font-size: 0.75rem;
  line-height: 1.45;
  color: var(--muted);
  margin-top: 0.6rem;
}

.donut-note b {
  color: var(--text);
}

/* -- usage.iterations: the passes inside one round trip (Summary) -- */
/* a narrow panel scrolls the table, never the whole tab */
.iterations-wrap {
  overflow-x: auto;
}

.iterations {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.7rem;
  font-variant-numeric: tabular-nums;
}

.iterations th {
  text-align: right;
  font-weight: 600;
  font-size: 0.68rem;
  color: var(--muted);
  padding: 0.15rem 0.18rem;
  border-bottom: 1px solid var(--border);
}

.iterations td {
  text-align: right;
  padding: 0.2rem 0.18rem;
}

.iterations th,
.iterations td {
  white-space: nowrap;
}

.iterations th:nth-child(-n + 2),
.iterations td:nth-child(-n + 2) {
  text-align: left;
}

.iterations tr.advisor td {
  color: var(--c-advisor);
  background-color: color-mix(in srgb, var(--c-advisor) 9%, transparent);
  font-weight: 600;
}

.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
}

.chip {
  background-color: var(--panel-alt);
  border: 1px solid var(--border);
  border-radius: 3px;
  padding: 0.1rem 0.45rem;
  font-size: 0.75rem;
}

.pre-wrap {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-family: inherit;
  font-size: 0.85rem;
}

.error-box {
  background-color: rgba(224, 87, 74, 0.12);
  border: 1px solid var(--danger);
  color: var(--danger);
  border-radius: 4px;
  padding: 0.5rem 0.6rem;
  margin-bottom: 0.6rem;
  font-size: 0.82rem;
}

.error-retry {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 0.6rem;
  padding: 1.5rem 1rem;
  color: var(--muted);
  font-size: 0.85rem;
}

.retry-btn {
  background-color: var(--panel-alt);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 4px;
  padding: 0.3rem 0.8rem;
  font-size: 0.8rem;
  cursor: pointer;
}

.retry-btn:hover {
  border-color: var(--accent);
}

.copy-btn {
  background-color: var(--panel-alt);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 4px;
  padding: 0.25rem 0.6rem;
  font-size: 0.75rem;
  cursor: pointer;
  margin-bottom: 0.6rem;
}

.copy-btn:hover {
  border-color: var(--accent);
}
</style>
