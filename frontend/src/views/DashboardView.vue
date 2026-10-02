<script setup lang="ts">
/**
 * Charts dashboard: entry point for analyzing context consumption. Shows a
 * "featured" session (the live one if any, otherwise the most recent) with
 * metrics and SVG charts, its sub-agents, and at the bottom the session list
 * + quickstart. Real data only.
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { storeToRefs } from 'pinia'
import { useSpyStore } from '../stores/spy'
import { fetchEventDetail, fetchSessionEvents } from '../api/client'
import type { EventSummary, Session } from '../types'
import { comparableRecent } from '../utils/recentSessions'
import { compactLabel, type Compaction } from '../utils/compaction'
import MetricCards from '../components/MetricCards.vue'
import SessionHeader from '../components/SessionHeader.vue'
import { mainLine } from '../utils/sideCall'
import ContextChart from '../components/dashboard/ContextChart.vue'
import CompositionChart from '../components/dashboard/CompositionChart.vue'
import CumulativeChart from '../components/dashboard/CumulativeChart.vue'
import SubagentBars from '../components/dashboard/SubagentBars.vue'
import ViewToggle from '../components/ViewToggle.vue'

const spy = useSpyStore()

const topLevelSessions = computed(() =>
  Object.values(spy.sessions)
    .filter((s) => !s.parent_session_id)
    .slice()
    .sort((a, b) => (b.started_at ?? 0) - (a.started_at ?? 0)),
)

// -- parentage ---------------------------------------------------------------
const childrenMap = computed(() => {
  const byParent = new Map<string, Session[]>()
  for (const s of Object.values(spy.sessions)) {
    if (!s.parent_session_id) continue
    const bucket = byParent.get(s.parent_session_id)
    if (bucket) bucket.push(s)
    else byParent.set(s.parent_session_id, [s])
  }
  return byParent
})

/** (Recursive) descendants of a session, in visit order. */
function descendantsOf(id: string): Session[] {
  const out: Session[] = []
  const walk = (cur: string) => {
    for (const child of childrenMap.value.get(cur) ?? []) {
      out.push(child)
      walk(child.id)
    }
  }
  walk(id)
  return out
}

// -- featured session ----------------------------------------------------
// Lives in the store (featuredSessionId): so a sidebar click while already on
// the dashboard can change it without navigating, and it survives route
// changes. It can also be a sub-agent: the charts then show ITS round trips.
const { featuredSessionId: featuredId } = storeToRefs(spy)

watch(
  () => spy.sessions,
  (all) => {
    if (featuredId.value && all[featuredId.value]) return
    const list = topLevelSessions.value
    const live = list.find((s) => s.live)
    featuredId.value = (live ?? list[0])?.id ?? null
  },
  { immediate: true, deep: false },
)

const featured = computed<Session | null>(() =>
  featuredId.value ? (spy.sessions[featuredId.value] ?? null) : null,
)

/** Featured session + its descendants: what the charts always draw. Same scope
 * as `subagents` (MetricCards, SubagentBars): featuring a sub-agent shows that
 * sub-agent and whatever IT spawned — not its parent, not its siblings. */
const familySessions = computed<Session[]>(() => {
  const id = featuredId.value
  const self = id ? spy.sessions[id] : undefined
  return self ? [self, ...descendantsOf(self.id)] : []
})

/** "compare": one switch shared by the two line charts. */
const showOthers = ref(false)

/** What "compare" overlays: the last few sessions the user visited (see
 * utils/recentSessions), not every session in the store. */
const otherSessions = computed<Session[]>(() => {
  const exclude = new Set(familySessions.value.map((s) => s.id))
  return comparableRecent(
    spy.recentSessionIds,
    spy.compareCount,
    (id) => !!spy.sessions[id],
    exclude,
  ).map((id) => spy.sessions[id])
})

// -- loading stats, lazily (refreshed for live sessions) ----------------------
// Only what the charts draw: the featured family, plus the compared sessions
// once "compare" is on. Each /stats call makes the server re-read and re-parse
// that session's payloads, so it must never fan out over the whole store.
const wantedSessions = computed<Session[]>(() =>
  showOthers.value ? [...familySessions.value, ...otherSessions.value] : familySessions.value,
)

const loadedRoundTrips = new Map<string, number>()

watch(
  () => wantedSessions.value.map((s) => `${s.id}:${s.round_trips}`).join('|'),
  () => {
    for (const s of wantedSessions.value) {
      if (s.round_trips === 0) continue // nothing to chart yet
      const prev = loadedRoundTrips.get(s.id)
      if (prev === undefined || prev !== s.round_trips) {
        loadedRoundTrips.set(s.id, s.round_trips)
        void spy.loadStatsFor(s.id, prev !== undefined)
      }
    }
  },
  { immediate: true },
)

/**
 * Chart series: the featured session (solid), its descendants (dashed) and the
 * compared sessions (dimmed, drawn only while "compare" is on).
 */
const series = computed(() => [
  ...familySessions.value.map((s) => ({
    session: s,
    stats: spy.statsBySession[s.id] ?? [],
    featured: s.id === featuredId.value,
    subagent: !!s.parent_session_id || s.id !== featuredId.value,
  })),
  ...otherSessions.value.map((s) => ({
    session: s,
    stats: spy.statsBySession[s.id] ?? [],
    featured: false,
    subagent: false,
  })),
])

const featuredStats = computed(() =>
  featuredId.value ? (spy.statsBySession[featuredId.value] ?? []) : [],
)

/** What the context is made of: the main line's round trips. A side call
 *  (/btw, suggestion, recap) reads that context but is not part of it (see
 *  utils/sideCall). */
const featuredMainStats = computed(() => mainLine(featuredStats.value))

// -- featured session's events: user prompt (hook UserPromptSubmit) ------------
const featuredEvents = ref<EventSummary[]>([])
let eventsToken = 0

watch(
  () => (featured.value ? `${featured.value.id}:${featured.value.round_trips}` : null),
  async (key) => {
    if (!featured.value || !key) {
      featuredEvents.value = []
      return
    }
    const token = ++eventsToken
    try {
      const evts = await fetchSessionEvents(featured.value.id)
      if (token === eventsToken) featuredEvents.value = evts
    } catch {
      if (token === eventsToken) featuredEvents.value = []
    }
  },
  { immediate: true },
)

const userPromptEvents = computed(() =>
  featuredEvents.value.filter((e) => e.kind === 'hook' && e.subkind === 'UserPromptSubmit'),
)

const promptCount = computed(() => userPromptEvents.value.length)

const userPromptTurns = computed(() => {
  const set = new Set<number>()
  for (const e of userPromptEvents.value) {
    if (e.turn_index != null) set.add(e.turn_index)
  }
  return set
})

// -- featured session's compactions (hook PreCompact) --------------------------
// The summaries say THAT a compaction happened, not whether it was automatic or
// a /compact: `trigger` is in the hook payload, read from the event detail (one
// small event per compaction, cached by id) rather than widening the summaries,
// which would rebuild every stored one from its payload.
const preCompactEvents = computed(() =>
  featuredEvents.value.filter((e) => e.kind === 'hook' && e.subkind === 'PreCompact'),
)

const compactTriggers = ref<Record<number, unknown>>({})
const requestedTriggers = new Set<number>()

watch(
  preCompactEvents,
  (events) => {
    for (const e of events) {
      if (requestedTriggers.has(e.id)) continue
      requestedTriggers.add(e.id)
      fetchEventDetail(e.id)
        .then((detail) => {
          const trigger = (detail.payload as { trigger?: unknown } | null)?.trigger
          compactTriggers.value = { ...compactTriggers.value, [e.id]: trigger }
        })
        .catch(() => {
          // the marker keeps the plain "compact" label
        })
    }
  },
  { immediate: true },
)

const compactions = computed<Compaction[]>(() =>
  preCompactEvents.value.flatMap((e) =>
    e.ts_start == null ? [] : [{ ts: e.ts_start, label: compactLabel(compactTriggers.value[e.id]) }],
  ),
)

// -- sub-agents (descendants of the featured session) ----------------------------------
const subagents = computed<Session[]>(() => familySessions.value.slice(1))

// -- navigation -------------------------------------------------------------
/** Click on a sub-agent bar: features it (the charts become its own). */
const rootEl = ref<HTMLElement | null>(null)
function featureSession(id: string) {
  featuredId.value = id
  // scrolling happens on main.center, not window: scroll up via the root
  rootEl.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

// The scroll container (main.center) is shared with the timeline and keeps its
// scrollTop across a view switch: arriving from the middle of a long timeline
// (with `d`) would drop us halfway down the charts. Start from the top.
onMounted(() => rootEl.value?.scrollIntoView({ block: 'start' }))

/**
 * Click on a chart point: go to the Timeline of that session, paused on that
 * exact round trip with its detail open (deep link ?event=<id>, handled by
 * SessionView).
 */
const router = useRouter()
function jumpToEvent(sessionId: string, eventId: number) {
  void router.push(`/session/${sessionId}?event=${eventId}`)
}

// -- scroll to sub-agents from the metric card -------------------------------------
const subagentPanel = ref<HTMLElement | null>(null)
function scrollToSubagents() {
  subagentPanel.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}
</script>

<template>
  <div ref="rootEl" class="dashboard-page">
    <!-- section header: the session the charts are about (mockup): same
         component as the timeline, so change session = change header -->
    <SessionHeader v-if="featured" :session="featured" />
    <header v-else class="bare-header">
      <h1 class="bare-title">Dashboard</h1>
      <ViewToggle />
    </header>

    <div class="dashboard">
      <p v-if="topLevelSessions.length === 0" class="empty-hero">
        No sessions yet. Start the server and a Claude Code session (see the “?” help at the
        bottom-left) to populate the dashboard.
      </p>

      <template v-else>
        <MetricCards
          :stats="featuredStats"
          :model="featured?.model ?? null"
          :prompt-count="promptCount"
          :subagents="subagents"
          clickable-subagents
          @jump-subagents="scrollToSubagents"
        />

        <section class="panel">
          <div class="panel-head">
            <h2>Context per round trip</h2>
            <p class="panel-sub">
              How many tokens travel on each call. The solid line is the featured session (dashed =
              a sub-agent it spawned); the green markers are round trips opened by one
              of your prompts. The red line marks the model's context window when its size is known.
              An amber × is a call the API rejected (e.g. 529 overloaded): it carries no usage, so
              it sits at the last known context instead of reading as a drop to zero.
            </p>
            <p class="panel-sub">
              A violet dashed line marks a compaction (“auto-compact” when Claude Code decided
              on its own, “/compact” when you asked for it): the conversation was replaced by its summary, which
              is why the context falls there. The hollow violet point before it is the compaction call itself —
              the whole conversation sent once more, to be summarized.
            </p>
            <p class="panel-sub">
              A pink diamond around a point is a round trip that called the advisor: a second model re-read the
              whole conversation, uncached, inside that same call — tokens that are billed but are not context,
              so the point stays where it is.
            </p>
            <p class="panel-sub">
              A hollow cyan mark on a dashed branch is a side call: it read the whole context, but its answer
              never entered it — so it hangs off the line instead of being a point of it. A square is a side
              question you asked with /btw (it also reads your earlier ones); a diamond is a prompt suggestion
              and a circle a recap, which Claude Code makes on its own, at every turn end and after every pause,
              re-reading — and paying for, mostly from cache — the whole context.
            </p>
            <p class="panel-sub">
              A hollow dashed point on the line is a round trip you interrupted while Claude was writing (Esc, or
              a prompt sent meanwhile): it read the whole context — real, and paid for — but its answer was cut
              and thrown away; the next point re-sends the same context plus the interruption marker and your prompt.
            </p>
          </div>
          <ContextChart
            v-model:show-others="showOthers"
            :series="series"
            :user-prompt-turns="userPromptTurns"
            :compactions="compactions"
            @jump="jumpToEvent"
          />
        </section>

        <section class="panel">
          <div class="panel-head">
            <h2>What the context is made of</h2>
            <p class="panel-sub">
              The same spend broken down: cache re-read (cold), cache written, new text and output.
              Cache is what makes long round trips sustainable. Failed calls (amber ×) are a gap,
              not an empty context.
            </p>
          </div>
          <CompositionChart :stats="featuredMainStats" :session-id="featuredId" @jump="jumpToEvent" />
        </section>

        <section class="panel">
          <div class="panel-head">
            <h2>Cumulative consumption (integral)</h2>
            <p class="panel-sub">
              The accumulating total burned: this — not the peak — is what determines the cost. Drag
              to measure how much a stretch of the conversation cost. A round trip that called the
              advisor jumps by the whole conversation once more: the second model's reading is billed too.
            </p>
          </div>
          <CumulativeChart
            v-model:show-others="showOthers"
            :series="series"
            :featured-model="featured?.model ?? null"
          />
        </section>

        <section v-if="subagents.length" ref="subagentPanel" class="panel">
          <div class="panel-head">
            <h2>Sub-agents</h2>
            <p class="panel-sub">
              Sub-agents work on a separate context: here are each one's total tokens, to see where
              spending hidden from the main thread goes. Click a bar to feature that sub-agent and
              see its charts.
            </p>
          </div>
          <SubagentBars :subagents="subagents" @open="featureSession" />
        </section>
      </template>
    </div>
  </div>
</template>

<style scoped>
.dashboard {
  padding: 1.25rem 2rem 3rem;
  max-width: 1100px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 1.25rem;
}

/* header when there is no featured session yet */
.bare-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  min-height: 34px;
  padding: 0.7rem 1.5rem 0.8rem;
  border-bottom: 1px solid var(--border);
}

.bare-title {
  font-size: 1.15rem;
  font-weight: 700;
  line-height: 1.2;
}

.empty-hero {
  color: var(--muted);
  padding: 2rem 0;
}

/* Chart panels render on a dark "focus" card regardless of the app theme, to
   match the reference design (Image 10): the coloured series pop against dark
   and the panels read as a distinct analytical surface. Re-declaring the
   palette tokens here makes the SVG chart internals (grid, ticks, text,
   legends) — which all reference these vars — adapt without touching each
   chart component. */
.panel {
  --bg: #0e1218;
  --panel: #12171f;
  --panel-alt: #1a212b;
  --border: #232a36;
  --text: #e7e9ee;
  --muted: #9aa4b2;
  --muted-faint: #6b7480;
  --accent: #a78bfa;
  --c-advisor: #f472b6;
  --c-btw: #22d3ee;
  background-color: #0e1218;
  border: 1px solid #232a36;
  border-radius: 8px;
  padding: 1rem 1.25rem 1.1rem;
  color: var(--text);
}

.panel-head {
  margin-bottom: 0.6rem;
}

.panel-head h2 {
  font-size: 1rem;
  margin-bottom: 0.15rem;
}

.panel-sub {
  color: var(--muted);
  font-size: 0.78rem;
  max-width: 70ch;
}
</style>
