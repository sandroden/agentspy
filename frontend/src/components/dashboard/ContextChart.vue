<script setup lang="ts">
/**
 * "Context per round trip": the featured session (accent, thicker) plus the
 * sessions it spawned (dashed). Y = tokens in context (input +
 * cache_read + cache_write), X = round-trip index. The last few sessions the
 * user visited are opt-in ("compare", dimmed): both scales are
 * computed on the shown series only, so an unrelated long session cannot
 * squash the featured one. Green markers on round trips triggered by a user
 * prompt (featured only). Clicking a point jumps to the Timeline, paused on
 * that exact round trip.
 *
 * A failed round trip (HTTP >= 400, no usage) keeps its slot on the X axis but
 * is not a point at 0 tokens: it is an amber × hanging at the last known
 * context height, and the line breaks around it (see utils/roundTrips).
 *
 * A compaction of the featured session (PreCompact hook) is a labelled violet
 * dashed vertical on the falling segment it explains: halfway between the
 * compaction call and the round trip the context lands on (see
 * utils/compaction). The compaction call itself is a point of the line — the
 * context it sends is real — drawn hollow and violet to tell it apart.
 *
 * A round trip that called the advisor (a second model re-reading the whole
 * conversation inside the same call, see utils/advisor) gets a thin pink
 * diamond AROUND its point: the point keeps its height, because the advisor's
 * tokens are billed but are not context occupancy.
 *
 * A side call (see utils/sideCall) is NOT a point of the line: it reads the
 * main context but its answer never enters it. It is drawn as a hollow cyan
 * mark at the height of what it read, on a dashed branch that leaves the line
 * after the round trip it followed and never comes back; the X axis and the
 * round-trip numbers are the main line's only. The glyph says which one: a
 * square for the side question you asked (/btw), a diamond for the prompt
 * suggestion and a circle for the recap, the two Claude Code makes on its own.
 */
import { computed, ref } from 'vue'
import type { AdvisorCall, Session, StatsItem } from '../../types'
import { useElementWidth } from '../../composables/useElementSize'
import { formatTokens } from '../../utils/format'
import { contextSizeFor } from '../../utils/contextGauge'
import { anchorIndex, isFailedRoundTrip, okRuns } from '../../utils/roundTrips'
import {
  isCompactionCall,
  landingRoundTrip,
  lastCompactionCallAfter,
  type Compaction,
} from '../../utils/compaction'
import { advisorTooltip } from '../../utils/advisor'
import { sideQuestionInput, sideQuestionLabel, sideQuestionThread } from '../../utils/sideQuestion'
import {
  branchIndex,
  mainLine,
  SIDE_CALLS,
  isInterruptedSideCall,
  sideCallKind,
  type SideCallKind,
} from '../../utils/sideCall'

interface Series {
  session: Session
  stats: StatsItem[]
  featured: boolean
  /** true for descendants of the featured session: dashed line. */
  subagent?: boolean
}

const props = defineProps<{
  series: Series[]
  /** turn_index of round trips triggered by a user prompt (featured). */
  userPromptTurns: Set<number>
  /** compactions of the featured session (PreCompact hooks), in time order. */
  compactions?: Compaction[]
}>()

const emit = defineEmits<{ (e: 'jump', sessionId: string, eventId: number): void }>()

/** Context window of the featured session's model (200k or 1M — see contextSizeFor). */
const CONTEXT_LIMIT = computed(() => {
  const featured = props.series.find((s) => s.featured) ?? props.series[0]
  const model = featured?.stats.find((s) => s.model)?.model ?? null
  return contextSizeFor(model)
})
/** Draw the limit line once usage reaches ~40% of the window. */
const LIMIT_VISIBLE_THRESHOLD = computed(() => (CONTEXT_LIMIT.value ?? Infinity) * 0.4)

const el = ref<HTMLElement | null>(null)
const width = useElementWidth(el, 680)
const height = 280
const margin = { top: 14, right: 16, bottom: 26, left: 52 }

const attenuatedPalette = ['#5b6472', '#6d7688', '#83788f', '#6f8598']

function contextTokens(s: StatsItem): number {
  return s.input_tokens + s.cache_read_tokens + s.cache_write_tokens
}

/** "compare with other sessions": owned by the dashboard, shared by the two
 * line charts — and what makes it load the other sessions' stats at all. */
const showOthers = defineModel<boolean>('showOthers', { default: false })

/** The featured session and its own subagents are always visible; the
 * compared sessions only show up with the checkbox. */
const shownSeries = computed(() =>
  props.series.filter(
    (s) => (s.featured || s.subagent || showOthers.value) && s.stats.length > 0
  )
)

/** Compared sessions with something to show. On `round_trips`, not
 * on `stats`: theirs are only loaded once the checkbox is on. */
const hasOthers = computed(() =>
  props.series.some((s) => !s.featured && !s.subagent && s.session.round_trips > 0)
)

/** The main line of a series: the side calls are drawn apart. */
function mainOf(s: Series): StatsItem[] {
  return mainLine(s.stats)
}

const maxIndex = computed(() =>
  Math.max(0, ...shownSeries.value.map((s) => mainOf(s).length - 1))
)

// side calls included: their mark must stay inside the plot
const maxReal = computed(() =>
  Math.max(1, ...shownSeries.value.flatMap((s) => s.stats.map(contextTokens)))
)

const showLimit = computed(() => maxReal.value > LIMIT_VISIBLE_THRESHOLD.value)

const yMax = computed(() =>
  showLimit.value ? Math.max(maxReal.value, CONTEXT_LIMIT.value ?? 0) : maxReal.value
)

/** Room, in px, right of the last main point for the side calls that branch
 * off it (the suggestion and recaps after the session's last turn): they hang
 * between points, and past the last one there is none. */
const SIDE_STEP = 14
const tailRoom = computed(() => {
  const featured = shownSeries.value.find((s) => s.featured)
  if (!featured) return 0
  const main = mainOf(featured)
  const last = main.length ? main[main.length - 1].ts_start : null
  const n = featured.stats.filter(
    (s) => sideCallKind(s) !== null && !isFailedRoundTrip(s) && !isInterruptedSideCall(s) && branchIndex(main, s.ts_start) === main.length - 1 && last != null,
  ).length
  return n ? 4 + n * SIDE_STEP : 0
})

function xFor(i: number): number {
  const innerW = width.value - margin.left - margin.right - tailRoom.value
  if (maxIndex.value === 0) return margin.left + innerW / 2
  return margin.left + (i / maxIndex.value) * innerW
}

function yFor(v: number): number {
  const innerH = height - margin.top - margin.bottom
  return margin.top + innerH - (v / yMax.value) * innerH
}

interface Point {
  x: number
  y: number
  tokens: number
  turn: number | null
  eventId: number
  idx: number
  /** HTTP status; `failed` = no usage, drawn as an error mark (y = last known context). */
  status: number | null
  failed: boolean
  /** the call that summarizes the conversation: hollow violet point. */
  compaction: boolean
  /** the advisor call made inside this round trip: a diamond around the point. */
  advisor: AdvisorCall | null
  /** the stream was cut while Claude wrote: on the line (what it read is real), hollow. */
  cut: boolean
  /** the request carries the interruption marker and the user's new prompt. */
  resumes: boolean
}

interface SeriesView {
  id: string
  title: string
  featured: boolean
  color: string
  strokeWidth: number
  opacity: number
  dash: string | undefined
  /** one polyline per run of successful round trips: no line across a failed one. */
  polylines: string[]
  points: Point[]
  /** highest context reached, for the legend. */
  peak: number
}

const subagentPalette = ['#2fb5a0', '#4fb0d8', '#b08ad6', '#d8a04f']

const seriesViews = computed<SeriesView[]>(() => {
  let attIdx = 0
  let subIdx = 0
  const views = shownSeries.value.map((s): SeriesView => {
    const featured = s.featured
    const color = featured
      ? 'var(--c-user)'
      : s.subagent
        ? subagentPalette[subIdx++ % subagentPalette.length]
        : attenuatedPalette[attIdx++ % attenuatedPalette.length]
    const main = mainOf(s)
    const points: Point[] = main.map((item, idx) => {
      const failed = isFailedRoundTrip(item)
      // a failed call has no usage: hang its mark from the nearest real point
      const anchor = failed ? anchorIndex(main, idx) : idx
      const tokens = anchor == null ? 0 : contextTokens(main[anchor])
      return {
        x: xFor(idx),
        y: yFor(tokens),
        tokens,
        turn: item.turn_index,
        eventId: item.event_id,
        idx,
        status: item.status,
        failed,
        compaction: isCompactionCall(item),
        advisor: item.advisor ?? null,
        cut: !failed && !!item.truncated,
        resumes: !!item.interruption,
      }
    })
    return {
      id: s.session.id,
      title: (s.subagent ? '↳ ' : '') + (s.session.title || s.session.tag || s.session.id),
      featured,
      color,
      strokeWidth: featured ? 2.4 : 1.2,
      opacity: featured ? 1 : s.subagent ? 0.8 : 0.55,
      dash: s.subagent && !featured ? '5 4' : undefined,
      polylines: okRuns(main).map((run) =>
        run.map((i) => `${points[i].x},${points[i].y}`).join(' ')
      ),
      points,
      peak: Math.max(0, ...points.filter((p) => !p.failed).map((p) => p.tokens)),
    }
  })
  return views
})

/** Painting order: the featured line last, so it stays on top. The legend keeps
 * the series order (featured, its sub-agents, the compared sessions). */
const drawOrder = computed(() =>
  [...seriesViews.value].sort((a, b) => Number(a.featured) - Number(b.featured))
)

/** Vertical user-prompt markers: first round trip of each prompt-turn of the featured session. */
const promptMarkers = computed<number[]>(() => {
  const featured = props.series.find((s) => s.featured)
  if (!featured) return []
  const seenTurns = new Set<number>()
  const xs: number[] = []
  mainOf(featured).forEach((item, idx) => {
    const t = item.turn_index
    if (t != null && props.userPromptTurns.has(t) && !seenTurns.has(t)) {
      seenTurns.add(t)
      xs.push(xFor(idx))
    }
  })
  return xs
})

/** Compaction markers. Not on a round trip but halfway down the falling
 * segment, right after the compaction call: an auto-compact fires right after a
 * prompt, so the call is that turn's first round trip and already carries the
 * prompt's green marker. */
const compactMarkers = computed(() => {
  const featured = props.series.find((s) => s.featured)
  if (!featured) return []
  const main = mainOf(featured)
  return (props.compactions ?? []).flatMap((c) => {
    const idx = landingRoundTrip(main, c.ts)
    let x: number
    if (idx != null) {
      x = idx === 0 ? xFor(0) : (xFor(idx - 1) + xFor(idx)) / 2
    } else {
      // nothing landed (the session ended on its /compact, or the next prompt
      // has not come yet): right after the compaction call, if there is one
      const call = lastCompactionCallAfter(main, c.ts)
      if (call == null) return []
      x = call < maxIndex.value ? (xFor(call) + xFor(call + 1)) / 2 : xFor(call) + 8
    }
    // label on the right, where the context has just fallen and the top of the
    // plot is free; on the left only when it would run off the chart — and
    // then at the bottom: left of a compaction the line is at its highest
    const flip = x + 5 + c.label.length * 6.5 > width.value - margin.right
    return [
      {
        key: c.ts,
        x,
        label: c.label,
        labelX: x + (flip ? -5 : 5),
        labelY: flip ? height - margin.bottom - 6 : margin.top + 10,
        anchor: flip ? 'end' : 'start',
      },
    ]
  })
})

/**
 * Side calls of the featured session: a branch from the round trip they
 * followed (the line's point) to a mark between it and the next one, at the
 * height of what they read. Several off the same round trip (a suggestion as
 * the turn ends, the recap minutes later) share that gap side by side, in time
 * order. Failed and interrupted attempts carry no usage and are left out: what
 * they read is not known (an interrupted one is NOT a mark at 0).
 */
interface SideMark {
  eventId: number
  sessionId: string
  kind: SideCallKind
  /** the branch: from the main line's point to the mark */
  path: string
  x: number
  y: number
  tokens: number
  cacheRead: number
  turn: number | null
  /** "side question #2", "suggestion", "recap" */
  label: string
  /** the /btw question, '' for the others */
  question: string
  /** what it read, in words */
  input: string
}

/** Minimum vertical gap, in px, between a side call's mark and the line. */
const BTW_MIN_DROP = 16

const sideMarks = computed<SideMark[]>(() => {
  const featured = shownSeries.value.find((s) => s.featured)
  if (!featured) return []
  const view = seriesViews.value.find((v) => v.featured)
  if (!view) return []
  const main = mainOf(featured)
  const thread = sideQuestionThread(
    featured.stats.map((s) => ({ id: s.event_id, kind: 'round_trip' as const, subkind: s.subkind ?? null, status: s.status, ts_start: s.ts_start })),
  )
  const calls = featured.stats
    .filter((s) => sideCallKind(s) !== null && !isFailedRoundTrip(s) && !isInterruptedSideCall(s))
    .map((s) => ({ s, kind: sideCallKind(s) as SideCallKind, i: branchIndex(main, s.ts_start) }))
  // how many share each gap, and the rank of each one in it (time order)
  const perGap = new Map<number, number>()
  const rank = calls.map((c) => {
    const k = perGap.get(c.i) ?? 0
    perGap.set(c.i, k + 1)
    return k
  })
  return calls.map(({ s, kind, i }, n) => {
    const from = i >= 0 ? view.points[i] : null
    const shared = perGap.get(i) ?? 1
    const k = rank[n]
    let x: number
    if (i < 0) x = xFor(0) - 8 - (shared - 1 - k) * 10
    else if (i < maxIndex.value) x = xFor(i) + ((xFor(i + 1) - xFor(i)) * (k + 1)) / (shared + 1)
    else x = xFor(i) + 10 + k * SIDE_STEP
    const tokens = contextTokens(s)
    const fromY = from?.y ?? yFor(tokens)
    // it reads about as much as the main context holds, so at its true height
    // the mark would sit ON the line and read as one of its points: when the
    // two are that close it hangs a little below, the tooltip has the number
    const trueY = yFor(tokens)
    const y = Math.abs(trueY - fromY) < BTW_MIN_DROP ? fromY + BTW_MIN_DROP : trueY
    const fromX = from?.x ?? x
    const place = kind === 'btw' ? thread.get(s.event_id) : undefined
    return {
      eventId: s.event_id,
      sessionId: featured.session.id,
      kind,
      path: `M${fromX},${fromY} C${fromX + (x - fromX) * 0.6},${fromY} ${x},${y} ${x},${y}`,
      x,
      y,
      tokens,
      cacheRead: s.cache_read_tokens ?? 0,
      turn: s.turn_index,
      label: kind === 'btw' ? sideQuestionLabel(place) : SIDE_CALLS[kind].noun,
      question: kind === 'btw' ? (s.btw_question ?? '') : '',
      input: kind === 'btw' ? sideQuestionInput(place?.earlier ?? 0) : 'the main context',
    }
  })
})

const sideTooltip = ref<{ show: boolean; mark: SideMark | null }>({ show: false, mark: null })

/** Kinds present on the chart, for the legend under it. */
const sideKindsShown = computed(() => {
  const kinds = new Set(sideMarks.value.map((m) => m.kind))
  return (['btw', 'suggestion', 'recap'] as const).filter((k) => kinds.has(k))
})

/** The question, cut for a one-line tooltip. */
function shortQuestion(q: string): string {
  return q.length > 60 ? `${q.slice(0, 59)}…` : q
}

/** SVG path of the hollow glyph of a side call, centred on (x, y). */
function sideGlyph(kind: SideCallKind, x: number, y: number): string {
  if (kind === 'suggestion') return `M${x},${y - 6} L${x + 6},${y} L${x},${y + 6} L${x - 6},${y} Z`
  if (kind === 'recap') return `M${x - 5},${y} a5,5 0 1,0 10,0 a5,5 0 1,0 -10,0 Z`
  // btw: a rounded square
  return `M${x - 2},${y - 4.5} h4 a2.5,2.5 0 0 1 2.5,2.5 v4 a2.5,2.5 0 0 1 -2.5,2.5 h-4 a2.5,2.5 0 0 1 -2.5,-2.5 v-4 a2.5,2.5 0 0 1 2.5,-2.5 Z`
}

const yTicks = computed(() => {
  const steps = 4
  return Array.from({ length: steps + 1 }, (_, i) => {
    const v = (yMax.value / steps) * i
    return { v, y: yFor(v) }
  })
})

const limitY = computed(() => yFor(CONTEXT_LIMIT.value ?? 0))

// -- tooltip -----------------------------------------------------------------
const tooltip = ref<{
  show: boolean
  x: number
  y: number
  title: string
  turn: number | null
  /** position of the round trip in its own series, 1-based. */
  rt: number
  tokens: number
  /** HTTP status of a failed round trip, null for a normal point. */
  failedStatus: number | null
  compaction: boolean
  /** tooltip line of the advisor call, null when there was none. */
  advisor: string | null
  /** tooltip line of a user interruption (cut stream, or the request after it), null otherwise. */
  interruption: string | null
}>({
  show: false, x: 0, y: 0, title: '', turn: null, rt: 0, tokens: 0, failedStatus: null, compaction: false, advisor: null,
  interruption: null,
})

function onHover(view: SeriesView, p: Point) {
  tooltip.value = {
    show: true,
    x: p.x,
    y: p.y,
    title: view.title,
    turn: p.turn,
    rt: p.idx + 1,
    tokens: p.tokens,
    failedStatus: p.failed ? p.status : null,
    compaction: p.compaction,
    advisor: p.advisor ? advisorTooltip(p.advisor) : null,
    interruption: p.cut
      ? '✋ stream cut while Claude wrote: it read this context, its answer was thrown away'
      : p.resumes
        ? '✋ after an interruption: the marker and your prompt, appended to the same context'
        : null,
  }
}

function onLeave() {
  tooltip.value.show = false
}

const hasData = computed(() => shownSeries.value.some((s) => s.stats.length > 0))
</script>

<template>
  <div ref="el" class="chart-wrap">
    <p v-if="!hasData" class="empty">
      No round trips to show yet: open or start a session to see how context grows.
    </p>
    <template v-else>
      <div v-if="hasOthers" class="controls">
        <label class="toggle">
          <input v-model="showOthers" type="checkbox" />
          compare with the last sessions you visited
        </label>
      </div>

      <svg :viewBox="`0 0 ${width} ${height}`" :height="height" width="100%" role="img">
        <!-- grid + Y labels -->
        <g class="axis">
          <template v-for="t in yTicks" :key="t.v">
            <line :x1="margin.left" :y1="t.y" :x2="width - margin.right" :y2="t.y" class="grid" />
            <text :x="margin.left - 8" :y="t.y + 3" class="tick" text-anchor="end">
              {{ formatTokens(t.v) }}
            </text>
          </template>
        </g>

        <!-- context window limit line -->
        <g v-if="showLimit">
          <line
            :x1="margin.left"
            :y1="limitY"
            :x2="width - margin.right"
            :y2="limitY"
            class="limit-line"
          />
          <text :x="width - margin.right" :y="limitY - 5" class="limit-label" text-anchor="end">
            {{ formatTokens(CONTEXT_LIMIT ?? 0) }} limit
          </text>
        </g>

        <!-- user prompt markers -->
        <line
          v-for="(x, i) in promptMarkers"
          :key="'pm' + i"
          :x1="x"
          :y1="margin.top"
          :x2="x"
          :y2="height - margin.bottom"
          class="prompt-marker"
        />

        <!-- compaction markers (featured): independent of the timeline's hooks toggle -->
        <g v-for="m in compactMarkers" :key="'cm' + m.key" class="compact-marker">
          <title>Context compacted ({{ m.label }}): the conversation was replaced by its summary</title>
          <line :x1="m.x" :y1="margin.top" :x2="m.x" :y2="height - margin.bottom" />
          <text :x="m.labelX" :y="m.labelY" :text-anchor="m.anchor">{{ m.label }}</text>
        </g>

        <!-- one line per session, featured drawn last (on top); a polyline per
             run of successful round trips, so it never crosses a failed one -->
        <template v-for="v in drawOrder" :key="v.id">
          <polyline
            v-for="(pl, i) in v.polylines"
            :key="v.id + '-run' + i"
            :points="pl"
            fill="none"
            :stroke="v.color"
            :stroke-width="v.strokeWidth"
            :opacity="v.opacity"
            :stroke-dasharray="v.dash"
            stroke-linejoin="round"
          />
        </template>

        <!-- side calls (/btw, suggestion, recap): a dashed branch off the line, never back into it -->
        <g v-for="b in sideMarks" :key="'side' + b.eventId" class="btw-mark" :class="`side-mark--${b.kind}`">
          <path :d="b.path" class="btw-branch" />
          <path
            :d="sideGlyph(b.kind, b.x, b.y)"
            class="point btw-point"
            :data-side-kind="b.kind"
            @mouseenter="sideTooltip = { show: true, mark: b }"
            @mouseleave="sideTooltip = { show: false, mark: null }"
            @click="emit('jump', b.sessionId, b.eventId)"
          />
        </g>

        <!-- interactive points; failed round trips as an × error mark -->
        <template v-for="v in drawOrder" :key="'pts' + v.id">
          <template v-for="p in v.points" :key="v.id + '-' + p.idx">
            <g
              v-if="p.failed"
              :transform="`translate(${p.x},${p.y})`"
              :opacity="v.opacity"
              class="point error-mark"
              @mouseenter="onHover(v, p)"
              @mouseleave="onLeave"
              @click="emit('jump', v.id, p.eventId)"
            >
              <circle r="6" class="error-hit" />
              <path :d="v.featured ? 'M-3,-3 L3,3 M-3,3 L3,-3' : 'M-2.2,-2.2 L2.2,2.2 M-2.2,2.2 L2.2,-2.2'" />
            </g>
            <!-- compaction call: on the line (its context is real), hollow violet -->
            <circle
              v-else-if="p.compaction"
              :cx="p.x"
              :cy="p.y"
              :r="v.featured ? 4.2 : 3"
              :opacity="v.opacity"
              class="point compaction-point"
              @mouseenter="onHover(v, p)"
              @mouseleave="onLeave"
              @click="emit('jump', v.id, p.eventId)"
            />
            <!-- a stream cut by an interruption: on the line (what it read is real),
                 hollow and dashed — no answer came out of it -->
            <circle
              v-else-if="p.cut"
              :cx="p.x"
              :cy="p.y"
              :r="v.featured ? 4.2 : 3"
              :stroke="v.color"
              :opacity="v.opacity"
              class="point cut-point"
              @mouseenter="onHover(v, p)"
              @mouseleave="onLeave"
              @click="emit('jump', v.id, p.eventId)"
            />
            <circle
              v-else
              :cx="p.x"
              :cy="p.y"
              :r="v.featured ? 3.2 : 2.2"
              :fill="v.color"
              :opacity="v.opacity"
              class="point"
              @mouseenter="onHover(v, p)"
              @mouseleave="onLeave"
              @click="emit('jump', v.id, p.eventId)"
            />
            <!-- advisor call inside this round trip: a diamond AROUND the point, which
                 stays where it is (the advisor's tokens are not context occupancy) -->
            <path
              v-if="p.advisor && !p.failed"
              :transform="`translate(${p.x},${p.y})`"
              :d="v.featured ? 'M0,-7 L7,0 L0,7 L-7,0 Z' : 'M0,-5 L5,0 L0,5 L-5,0 Z'"
              :opacity="v.opacity"
              class="advisor-mark"
            />
          </template>
        </template>
      </svg>

      <div v-if="seriesViews.length > 1" class="legend">
        <span v-for="v in seriesViews" :key="'lg' + v.id" class="legend-item">
          <span class="swatch" :style="{ backgroundColor: v.color, opacity: v.opacity }"></span>
          {{ v.title }} · peak {{ formatTokens(v.peak) }}
        </span>
      </div>

      <!-- which side call each glyph is: off the line, read the whole context -->
      <div v-if="sideKindsShown.length" class="legend legend--side">
        <span v-for="k in sideKindsShown" :key="'lgs' + k" class="legend-item" :data-side-legend="k">
          <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
            <path :d="sideGlyph(k, 7, 7)" class="btw-point" />
          </svg>
          {{ SIDE_CALLS[k].emoji }} {{ k === 'btw' ? 'side question (/btw) — you asked' : `${SIDE_CALLS[k].noun} — Claude Code, on its own` }}
        </span>
      </div>

      <div
        v-if="tooltip.show"
        class="tooltip"
        :style="{ left: tooltip.x + 'px', top: tooltip.y + 'px' }"
      >
        <strong>{{ tooltip.title }}</strong>
        <span>turn {{ tooltip.turn ?? '—' }} · round trip {{ tooltip.rt }}</span>
        <span v-if="tooltip.compaction" class="tooltip-compaction">
          compaction call · summarizes the conversation
        </span>
        <template v-if="tooltip.failedStatus != null">
          <span class="tooltip-error">HTTP {{ tooltip.failedStatus }} · call failed, no usage</span>
          <span>last known context {{ formatTokens(tooltip.tokens) }}</span>
        </template>
        <span v-else>{{ formatTokens(tooltip.tokens) }} tokens in context</span>
        <span v-if="tooltip.advisor" class="tooltip-advisor">{{ tooltip.advisor }}</span>
        <span v-if="tooltip.interruption" class="tooltip-interruption">{{ tooltip.interruption }}</span>
      </div>

      <div
        v-if="sideTooltip.show && sideTooltip.mark"
        class="tooltip"
        :style="{ left: sideTooltip.mark.x + 'px', top: sideTooltip.mark.y + 'px' }"
      >
        <strong class="tooltip-btw"
          >{{ SIDE_CALLS[sideTooltip.mark.kind].emoji }} {{ sideTooltip.mark.label
          }}{{ sideTooltip.mark.kind === 'btw' ? ' (/btw)' : '' }} · turn {{ sideTooltip.mark.turn ?? '—' }}</strong
        >
        <span v-if="sideTooltip.mark.kind !== 'btw'">made by Claude Code on its own — nobody asked</span>
        <span v-if="sideTooltip.mark.question">“{{ shortQuestion(sideTooltip.mark.question) }}”</span>
        <span
          >read {{ sideTooltip.mark.input }}: {{ formatTokens(sideTooltip.mark.tokens) }} tokens<template
            v-if="sideTooltip.mark.cacheRead"
          >, {{ formatTokens(sideTooltip.mark.cacheRead) }} from cache</template
          ></span
        >
        <span class="tooltip-btw">its answer is not added to the context</span>
      </div>
    </template>
  </div>
</template>

<style scoped>
.chart-wrap {
  position: relative;
  width: 100%;
}

.empty {
  color: var(--muted);
  font-style: italic;
  padding: 1.5rem 0;
}

.controls {
  display: flex;
  align-items: center;
  font-size: 0.75rem;
  color: var(--muted);
  margin-bottom: 0.4rem;
}

.toggle {
  display: flex;
  align-items: center;
  gap: 0.35rem;
  cursor: pointer;
}

.legend {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem 1rem;
  margin-top: 0.35rem;
  font-size: 0.72rem;
  color: var(--muted);
}

.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  font-variant-numeric: tabular-nums;
}

.swatch {
  width: 14px;
  height: 3px;
  border-radius: 2px;
  display: inline-block;
}

.grid {
  stroke: var(--border);
  stroke-width: 1;
}

.tick {
  fill: var(--muted);
  font-size: 10px;
  font-variant-numeric: tabular-nums;
}

.limit-line {
  stroke: var(--danger);
  stroke-width: 1.2;
  stroke-dasharray: 5 4;
  opacity: 0.85;
}

.limit-label {
  fill: var(--danger);
  font-size: 10px;
  opacity: 0.9;
}

.prompt-marker {
  stroke: var(--accent-live);
  stroke-width: 1;
  stroke-dasharray: 2 3;
  opacity: 0.55;
}

/* compaction: violet, longer dashes and thicker than the green prompt markers */
.compact-marker line {
  stroke: var(--accent);
  stroke-width: 1.4;
  stroke-dasharray: 6 3;
  opacity: 0.9;
}

.compact-marker text {
  fill: var(--accent);
  font-size: 10px;
  font-weight: 600;
  /* halo: stays readable over the grid and the prompt markers */
  stroke: var(--bg);
  stroke-width: 3;
  paint-order: stroke;
}

.point {
  cursor: pointer;
}

.point:hover {
  stroke: var(--text);
  stroke-width: 1.5;
}

/* compaction call: same violet as its marker, hollow so the line shows through */
.compaction-point {
  fill: var(--bg);
  stroke: var(--accent);
  stroke-width: 2;
}

.compaction-point:hover {
  stroke: var(--accent);
  stroke-width: 3;
}

/* stream cut by an interruption: hollow, dashed, in the line's colour */
.cut-point {
  fill: var(--bg);
  stroke-width: 1.8;
  stroke-dasharray: 2.2 1.6;
}

.cut-point:hover {
  stroke-width: 2.6;
}

/* advisor call: a thin outline, never in the way of the point's hover/click */
.advisor-mark {
  fill: none;
  stroke: var(--c-advisor);
  stroke-width: 1.4;
  stroke-linejoin: round;
  pointer-events: none;
}

/* side question: cyan, hollow, on a dashed branch that never rejoins the line */
.btw-branch {
  fill: none;
  stroke: var(--c-btw);
  stroke-width: 1.5;
  stroke-dasharray: 3 3;
  pointer-events: none;
}

.btw-point {
  fill: var(--bg);
  stroke: var(--c-btw);
  stroke-width: 2;
}

.btw-point:hover {
  stroke: var(--c-btw);
  stroke-width: 3;
}

/* failed round trip: amber, not the red of the context-window limit */
.error-mark path {
  stroke: var(--c-tool);
  stroke-width: 1.6;
  stroke-linecap: round;
  fill: none;
}

.error-mark:hover path {
  stroke-width: 2.4;
}

.error-hit {
  fill: transparent;
  stroke: none;
}

.tooltip {
  position: absolute;
  transform: translate(-50%, calc(-100% - 10px));
  background-color: var(--panel-alt);
  border: 1px solid var(--border);
  border-radius: 5px;
  padding: 0.4rem 0.55rem;
  display: flex;
  flex-direction: column;
  gap: 0.1rem;
  font-size: 0.72rem;
  color: var(--muted);
  pointer-events: none;
  white-space: nowrap;
  z-index: 5;
}

.tooltip strong {
  color: var(--text);
}

.tooltip-error {
  color: var(--c-tool);
}

.tooltip-compaction {
  color: var(--accent);
}

.tooltip-advisor {
  color: var(--c-advisor);
}

.tooltip-interruption {
  color: var(--c-user);
}

.tooltip .tooltip-btw {
  color: var(--c-btw);
}
</style>
