<script setup lang="ts">
/**
 * Grid of key metrics for a session, plus sub-agent totals. Shared by the
 * dashboard and the timeline (SessionSummaryBar), so the "numbers" read the
 * same everywhere. Real data only: no counterfactual estimates.
 *
 * With the timeline paused, the session cards describe the run *up to the
 * player's position* (`cursorTs`) and show what the round trip under the
 * cursor added — that is how you see what a single step costs against the
 * whole. The sub-agent row stays the run's final total: the cut is deliberately
 * about the session you are stepping through, not its children.
 *
 * Advisor calls (a second model re-reading the whole conversation inside a
 * round trip) are in no usage column: consumed tokens and cost INCLUDE them,
 * each with an explicit "of which advisor" line; peak context does not — they
 * are billed, not context.
 */
import { computed } from 'vue'
import type { Session, StatsItem, Usage } from '../types'
import { cacheWriteTiers } from '../utils/cache'
import { formatTokens } from '../utils/format'
import { statsForEvent, statsUpTo } from '../utils/playhead'
import { formatCost, seriesAdvisorCost, seriesCost, sessionCost, sumCosts } from '../utils/pricing'
import {
  advisorTokens,
  aggregateUsage,
  consumedTokens,
  contextTokens,
  peakContext,
  sessionTokens,
  totalAdvisorTokens,
  totalConsumed,
} from '../utils/usage'

const props = defineProps<{
  stats: StatsItem[]
  model: string | null
  /** number of user prompts (UserPromptSubmit hooks) in the session. */
  promptCount: number
  /** sub-agents (descendants) of the session. */
  subagents: Session[]
  /** the sub-agents card is clickable (emits jump-subagents); not in the timeline. */
  clickableSubagents?: boolean
  /** player ts: the session cards stop there. null/absent (LIVE, dashboard) =
   *  no cut, the usual behaviour. */
  cursorTs?: number | null
  /** id of the event under the cursor, for the single step's contribution. */
  cursorEventId?: number | null
  /** label of the position, e.g. "event 12/59". */
  cursorLabel?: string | null
}>()

/** Round trips up to the player (all of them when there is no cut). */
const stats = computed(() => statsUpTo(props.stats, props.cursorTs ?? null))

/** The round trip the player sits on: null if the cursor is on a hook. */
const stepStat = computed(() => statsForEvent(props.stats, props.cursorEventId ?? null))

const atCursor = computed(() => props.cursorTs != null)

const emit = defineEmits<{ (e: 'jump-subagents'): void }>()

const peak = computed(() => peakContext(stats.value))

const consumed = computed(() => totalConsumed(stats.value))

const ratio = computed(() => (peak.value > 0 ? consumed.value / peak.value : 0))

const roundTrips = computed(() => stats.value.length)

/** Total round trips of the run: featured + all sub-agents. The "incl.
 *  sub-agents" row answers "how much did the whole run cost?", so it stays on
 *  the final totals even when the player cuts the session cards. */
const roundTripsInclSub = computed(() =>
  props.subagents.reduce((sum, s) => sum + s.round_trips, props.stats.length),
)

const subagentTokens = computed(() =>
  props.subagents.reduce((sum, s) => sum + sessionTokens(s.usage, s.advisor), 0),
)

/** Total consumed including sub-agents: the run's true integral (untouched by
 *  the playhead, see roundTripsInclSub). */
const totalConsumedInclSub = computed(
  () => totalConsumed(props.stats) + subagentTokens.value,
)

/** Sub-agent cost, each priced with its own model's rates. */
const subagentCost = computed(() =>
  sumCosts(...props.subagents.map((s) => sessionCost(s, props.model))),
)

const featuredUsage = computed<Usage>(() => aggregateUsage(stats.value))

const cost = computed(() => seriesCost(stats.value, props.model))

/** The advisor's share of the consumed tokens and of the cost (null = the
 *  session never called it): a labelled component, never folded in silently. */
const advisorShare = computed(() => {
  const tokens = totalAdvisorTokens(stats.value)
  if (tokens === 0) return null
  return {
    tokens,
    cost: seriesAdvisorCost(stats.value, props.model),
    calls: stats.value.reduce((n, s) => n + (s.advisor?.calls ?? 0), 0),
  }
})

/** Cost of the whole session, cursor or not: added to the sub-agents' cost for
 *  the run total. */
const costAll = computed(() => seriesCost(props.stats, props.model))

/** Contribution of the round trip under the cursor: what THIS step cost, the
 *  didactic reading the cumulative total alone does not give. */
const stepContribution = computed(() => {
  const s = stepStat.value
  if (!s || !atCursor.value) return null
  return {
    context: contextTokens(s),
    consumed: consumedTokens(s),
    cost: seriesCost([s], s.model ?? props.model),
    advisor: advisorTokens(s.advisor),
  }
})

/** Share of the cache writes per TTL: which caching strategy the session used
 *  (the two tiers cost differently, so the mix explains the cost too). */
const cacheTtlMix = computed(() => {
  const t = cacheWriteTiers(featuredUsage.value)
  const total = t.m5 + t.h1 + t.unknown
  if (total === 0) return null
  const parts: string[] = []
  if (t.h1 > 0) parts.push(`1h ${Math.round((t.h1 / total) * 100)}%`)
  if (t.m5 > 0) parts.push(`5m ${Math.round((t.m5 / total) * 100)}%`)
  if (t.unknown > 0) parts.push(`n/a ${Math.round((t.unknown / total) * 100)}%`)
  return { text: parts.join(' · '), total, tiers: t }
})
</script>

<template>
  <div class="metric-cards">
    <span class="group-label">
      Session
      <span v-if="atCursor && cursorLabel" class="at-cursor" :title="'The session cards stop at the player position: ' + cursorLabel">
        ❚❚ up to {{ cursorLabel }}
      </span>
    </span>
    <div class="card">
      <span class="label"><span class="ic">📈</span>peak context</span>
      <span class="value">{{ formatTokens(peak) }}</span>
      <span v-if="stepContribution" class="step-note">
        this step: {{ formatTokens(stepContribution.context) }}
      </span>
    </div>
    <div class="card">
      <span class="label"><span class="ic">🧮</span>tokens consumed (integral)</span>
      <span class="value">{{ formatTokens(consumed) }}</span>
      <span v-if="stepContribution" class="step-note">
        +{{ formatTokens(stepContribution.consumed) }} this step<template v-if="stepContribution.advisor">
          ({{ formatTokens(stepContribution.advisor) }} advisor)</template
        >
      </span>
      <span
        v-if="advisorShare"
        class="advisor-note"
        :title="`${advisorShare.calls} advisor call(s): a second model re-read the whole conversation, uncached. Billed tokens, but not context — not in the peak.`"
      >
        of which 🧭 advisor {{ formatTokens(advisorShare.tokens) }}
      </span>
    </div>
    <div class="card">
      <span class="label"><span class="ic">⚖️</span>consumption / peak</span>
      <span class="value">{{ ratio > 0 ? ratio.toFixed(1) + '×' : '—' }}</span>
    </div>
    <div class="card">
      <span class="label"><span class="ic">💬</span>user prompts</span>
      <span class="value">{{ promptCount }}</span>
    </div>
    <div class="card">
      <span class="label"><span class="ic">🔁</span>round trips</span>
      <span class="value">{{ roundTrips }}</span>
    </div>
    <div
      class="card"
      :class="{ clickable: clickableSubagents && subagents.length > 0 }"
      @click="clickableSubagents && subagents.length > 0 && emit('jump-subagents')"
    >
      <span class="label">
        <span class="ic">🤖</span>sub-agents<template v-if="subagents.length">
          · {{ formatTokens(subagentTokens) }} tok</template
        >
      </span>
      <span class="value">{{ subagents.length }}</span>
    </div>
    <div v-if="cacheTtlMix" class="card">
      <span class="label">
        <span class="ic">⏱️</span>cache write TTL · {{ formatTokens(cacheTtlMix.total) }} tok
      </span>
      <span class="value value--mix">{{ cacheTtlMix.text }}</span>
    </div>
    <div class="card">
      <span class="label"><span class="ic">💰</span>estimated cost</span>
      <span class="value">{{ formatCost(cost) }}</span>
      <span v-if="stepContribution" class="step-note">
        +{{ formatCost(stepContribution.cost) }} this step
      </span>
      <span
        v-if="advisorShare"
        class="advisor-note"
        title="The advisor's input is the whole conversation at the full input price of the advisor's model (no cache), plus its output"
      >
        of which 🧭 advisor {{ formatCost(advisorShare.cost) }}
      </span>
    </div>

    <template v-if="subagents.length">
      <span class="group-label group-label--sub">total · incl. sub-agents</span>
      <div class="card card--sub">
        <span class="label"><span class="ic">🧮</span>tokens consumed (integral)</span>
        <span class="value">{{ formatTokens(totalConsumedInclSub) }}</span>
      </div>
      <div class="card card--sub">
        <span class="label"><span class="ic">🔁</span>round trips</span>
        <span class="value">{{ roundTripsInclSub }}</span>
      </div>
      <!-- the cost of the whole run (session + every sub-agent): the number
           that answers "how much did it all cost?", hence neither dimmed nor
           cut by the player -->
      <div class="card card--total">
        <span class="label"><span class="ic">💰</span>total cost (incl. sub-agents)</span>
        <span class="value">{{ formatCost(sumCosts(costAll, subagentCost)) }}</span>
      </div>
    </template>
  </div>
</template>

<style scoped>
.metric-cards {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: center;
}

.group-label {
  font: 700 0.65rem system-ui;
  letter-spacing: 0.04em;
  text-transform: uppercase;
  color: var(--muted-faint);
  margin-right: 0.1rem;
}

.group-label--sub {
  flex-basis: 100%;
  margin-top: 0.4rem;
}

.card {
  display: flex;
  flex-direction: column;
  gap: 0.15rem;
  background-color: var(--panel);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 0.3rem 0.6rem;
  min-width: 90px;
}

.card--sub {
  opacity: 0.65;
  padding: 0.25rem 0.5rem;
  min-width: auto;
}

/* total run cost: full emphasis, accent border */
.card--total {
  border-color: var(--accent);
}

.card.clickable {
  cursor: pointer;
}

.card.clickable:hover {
  border-color: var(--accent);
}

.value {
  font-size: 0.9rem;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: var(--text);
  font-family: 'JetBrains Mono', ui-monospace, monospace;
}

/* player position next to the group title: makes clear that the numbers below
   are not the session total but the cumulative up to that point */
.at-cursor {
  margin-left: 0.4rem;
  padding: 0.05rem 0.35rem;
  border-radius: 999px;
  border: 1px solid var(--border);
  background-color: var(--panel);
  color: var(--muted);
  font-weight: 600;
  text-transform: none;
  letter-spacing: 0;
  white-space: nowrap;
}

/* contribution of the single round trip under the cursor */
.step-note {
  font-size: 0.65rem;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

/* the advisor's share of a total: same colour as its badge and chart mark */
.advisor-note {
  font-size: 0.65rem;
  color: var(--c-advisor);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

/* "1h 68% · 5m 32%": two values in one card, so a touch more compact */
.value--mix {
  font-size: 0.8rem;
  white-space: nowrap;
}

.label {
  font-size: 0.65rem;
  text-transform: uppercase;
  letter-spacing: 0.02em;
  color: var(--muted-faint);
}

/* small icon in front of the card label */
.ic {
  margin-right: 0.25rem;
  font-size: 0.7rem;
}
</style>
