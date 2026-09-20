<script setup lang="ts">
/**
 * Charts dashboard: entry point for analyzing context consumption. Shows a
 * "featured" session (the live one if any, otherwise the most recent) with
 * metrics and SVG charts, its sub-agents, and at the bottom the session list
 * + quickstart. Real data only.
 */
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { storeToRefs } from 'pinia'
import { useSpyStore } from '../stores/spy'
import { fetchSessionEvents } from '../api/client'
import type { EventSummary, Session } from '../types'
import MetricCards from '../components/MetricCards.vue'
import SessionHeader from '../components/SessionHeader.vue'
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

// -- loading stats for all sessions (refreshed for live ones) --------
// Sub-agents too: they have their own round trips and can be featured.
const loadedRoundTrips = new Map<string, number>()

watch(
  () => Object.values(spy.sessions),
  (list) => {
    for (const s of list) {
      const prev = loadedRoundTrips.get(s.id)
      if (prev === undefined || prev !== s.round_trips) {
        loadedRoundTrips.set(s.id, s.round_trips)
        void spy.loadStatsFor(s.id, prev !== undefined)
      }
    }
  },
  { immediate: true, deep: true },
)

/**
 * Chart series: the top-level sessions plus the featured session's own
 * descendants (dashed), so sub-agent work is visible next to the orchestrator's.
 * The charts draw the featured session and its descendants only; the other
 * top-level sessions are behind each chart's "compare with other sessions"
 * checkbox. The scope is the same `descendantsOf(featured)` used by
 * `subagents` (MetricCards, SubagentBars): featuring a sub-agent shows that
 * sub-agent and whatever IT spawned — not its parent, not its siblings.
 */
const series = computed(() => {
  const out = topLevelSessions.value.map((s) => ({
    session: s,
    stats: spy.statsBySession[s.id] ?? [],
    featured: s.id === featuredId.value,
    subagent: false,
  }))
  const id = featuredId.value
  if (id) {
    const self = spy.sessions[id]
    // A featured sub-agent is not among the top-level ones: add it explicitly.
    if (self?.parent_session_id) {
      out.push({ session: self, stats: spy.statsBySession[id] ?? [], featured: true, subagent: true })
    }
    for (const d of descendantsOf(id)) {
      out.push({
        session: d,
        stats: spy.statsBySession[d.id] ?? [],
        featured: false,
        subagent: true,
      })
    }
  }
  return out
})

const featuredStats = computed(() =>
  featuredId.value ? (spy.statsBySession[featuredId.value] ?? []) : [],
)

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

// -- sub-agents (descendants of the featured session) ----------------------------------
const subagents = computed<Session[]>(() =>
  featuredId.value ? descendantsOf(featuredId.value) : [],
)

// -- navigation -------------------------------------------------------------
/** Click on a sub-agent bar: features it (the charts become its own). */
const rootEl = ref<HTMLElement | null>(null)
function featureSession(id: string) {
  featuredId.value = id
  // scrolling happens on main.center, not window: scroll up via the root
  rootEl.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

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
              of your prompts. The red line is the featured model's context window (200k or 1M).
            </p>
          </div>
          <ContextChart :series="series" :user-prompt-turns="userPromptTurns" @jump="jumpToEvent" />
        </section>

        <section class="panel">
          <div class="panel-head">
            <h2>What the context is made of</h2>
            <p class="panel-sub">
              The same spend broken down: cache re-read (cold), cache written, new text and output.
              Cache is what makes long round trips sustainable.
            </p>
          </div>
          <CompositionChart :stats="featuredStats" :session-id="featuredId" @jump="jumpToEvent" />
        </section>

        <section class="panel">
          <div class="panel-head">
            <h2>Cumulative consumption (integral)</h2>
            <p class="panel-sub">
              The accumulating total burned: this — not the peak — is what determines the cost. Drag
              to measure how much a stretch of the conversation cost.
            </p>
          </div>
          <CumulativeChart :series="series" :featured-model="featured?.model ?? null" />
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
