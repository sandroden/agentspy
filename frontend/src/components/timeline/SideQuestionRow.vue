<script setup lang="ts">
// A side question (`/btw`) in the timeline: same Trigger | Claude | Tools grid
// as a round trip, but drawn as a BRANCH off the main line. Three things must
// read at a glance (see utils/sideQuestion):
//  1. it is the user's question, not a step of the agent → the trigger bubble
//     carries the question, the card is not numbered among the turn's round
//     trips and never says "Final answer";
//  2. it reads the whole main context (+ the earlier side questions) → the
//     "in" line, with what it weighed;
//  3. its answer never re-enters the main context → the dashed connector leaves
//     the main line and does not come back, and the "out" line says so.
import { computed } from 'vue'
import { useSpyStore } from '../../stores/spy'
import { formatDuration, formatTime } from '../../utils/format'
import {
  SIDE_QUESTION_CAPTION,
  sideQuestionInput,
  sideQuestionLabel,
  sideQuestionReadTokens,
  sideQuestionThread,
} from '../../utils/sideQuestion'
import type { EventSummary } from '../../types'
import ContextGauge from './ContextGauge.vue'

const props = defineProps<{ event: EventSummary }>()

const spy = useSpyStore()

/** Its place in the session's thread, on ALL the events (not the visible ones):
 * the numbers must not move while the player steps. */
const place = computed(() =>
  sideQuestionThread(spy.events.filter((e) => e.session_id === props.event.session_id)).get(props.event.id),
)
const label = computed(() => sideQuestionLabel(place.value))
const failed = computed(() => props.event.status != null && props.event.status >= 400)
const input = computed(() => sideQuestionInput(place.value?.earlier ?? 0))
const read = computed(() => sideQuestionReadTokens(props.event.usage))
const selected = computed(() => spy.selectedEventId === props.event.id)

function onClick() {
  void spy.select(props.event.id)
}
</script>

<template>
  <div class="btw-row" :data-event-id="event.id">
    <div class="col col-user">
      <div class="bubble-btw" title="A question you asked on the side with /btw, while the agent was working">
        <div class="bubble-label">💬 You · /btw</div>
        <p v-if="event.btw_question" class="bubble-text" :title="event.btw_question">{{ event.btw_question }}</p>
      </div>
    </div>

    <div class="col col-claude">
      <!-- the main line goes on (solid); the side question leaves it (dashed) and never comes back -->
      <div class="branch" aria-hidden="true">
        <span class="spine"></span>
        <span class="fork"></span>
        <span class="spine-label">main line</span>
      </div>
      <div class="btw-body">
        <div class="btw-card" :class="{ selected, error: failed }" :title="SIDE_QUESTION_CAPTION" @click="onClick">
          <div class="btw-meta">
            <span class="btw-badge">💬 /btw</span>
            <span class="btw-name">{{ label }}</span>
            <span class="time">{{ formatTime(event.ts_start) }}</span>
            <span class="dur">{{ formatDuration(event.duration_s) }}</span>
            <span v-if="failed" class="status-badge">status {{ event.status }}</span>
            <ContextGauge v-if="!failed" :usage="event.usage" :model="event.model" class="ctx" />
          </div>
          <p v-if="failed" class="btw-text btw-text--failed">
            Rejected by the API: Claude Code sends the same side question again.
          </p>
          <p v-else-if="event.snippet" class="btw-text">{{ event.snippet }}</p>
        </div>
        <!-- a rejected attempt read nothing and answered nothing: the flow is its retry's -->
        <dl v-if="!failed" class="flow">
          <dt>in</dt>
          <dd>
            reads <b>{{ input }}</b><template v-if="read"> · {{ read }}</template>
          </dd>
          <dt>out</dt>
          <dd>the answer stays in the side thread — <b>never added to the main context</b></dd>
        </dl>
      </div>
    </div>

    <div class="col col-tools">
      <div v-if="!failed" class="final-tag final-tag--btw" title="The side question has NO tools: it answers once, from what the conversation already holds">
        💬 No tools — one answer, off the main line
      </div>
    </div>
  </div>
</template>

<style scoped>
.btw-row {
  display: grid;
  grid-template-columns: 130px 1fr 320px;
  gap: 10px;
  padding: 12px 0;
  border-bottom: 1px dashed var(--border);
  align-items: start;
}

.col-user,
.col-tools {
  min-width: 0;
}

.bubble-btw {
  background-color: color-mix(in srgb, var(--c-btw) 9%, var(--panel-alt));
  border: 1px dashed color-mix(in srgb, var(--c-btw) 55%, var(--panel-alt));
  border-radius: 10px;
  padding: 10px 12px;
}

.bubble-label {
  font: 700 11px system-ui;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--c-btw);
  margin-bottom: 6px;
}

.bubble-text {
  font-size: 13.5px;
  line-height: 1.5;
  color: var(--text);
  display: -webkit-box;
  -webkit-line-clamp: 5;
  -webkit-box-orient: vertical;
  overflow: hidden;
  overflow-wrap: anywhere;
  cursor: help;
}

/* the Claude column: the branch on the left, the card indented to its right */
.col-claude {
  position: relative;
  min-width: 0;
  padding-left: 34px;
}

.branch {
  position: absolute;
  left: 0;
  top: -12px;
  bottom: -12px;
  width: 34px;
  pointer-events: none;
}

/* the main line, passing by: solid, in the LLM colour of the round-trip cards */
.spine {
  position: absolute;
  left: 10px;
  top: 0;
  bottom: 0;
  border-left: 2px solid color-mix(in srgb, var(--c-llm) 45%, transparent);
}

/* names the solid line: without it, a lone vertical stroke reads as decoration */
.spine-label {
  position: absolute;
  left: -3px;
  bottom: 14px;
  writing-mode: vertical-rl;
  transform: rotate(180deg);
  font: 600 9px system-ui;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  color: color-mix(in srgb, var(--c-llm) 60%, var(--muted));
}

/* the fork: leaves the main line, dashed, into the card — and nothing brings it back */
.fork {
  position: absolute;
  left: 10px;
  top: 12px;
  width: 21px;
  height: 22px;
  border-left: 2px dashed var(--c-btw);
  border-bottom: 2px dashed var(--c-btw);
  border-bottom-left-radius: 10px;
}

/* arrowhead: the data goes INTO the side question, nothing comes back */
.fork::after {
  content: '';
  position: absolute;
  right: -3px;
  bottom: -5px;
  border-left: 6px solid var(--c-btw);
  border-top: 4px solid transparent;
  border-bottom: 4px solid transparent;
}

.btw-body {
  min-width: 0;
}

.btw-card {
  background-color: color-mix(in srgb, var(--c-btw) 6%, var(--panel-alt));
  border: 1.5px dashed color-mix(in srgb, var(--c-btw) 60%, var(--border));
  border-radius: 10px;
  padding: 9px 12px;
  cursor: pointer;
}

.btw-card:hover {
  border-color: var(--c-btw);
}

.btw-card.selected {
  outline: 2px solid var(--c-btw);
  outline-offset: 2px;
}

.btw-card.error {
  border-color: var(--danger);
}

.btw-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font: 11px 'JetBrains Mono', ui-monospace, monospace;
  color: var(--muted);
  margin-bottom: 6px;
}

.btw-badge {
  color: var(--c-btw);
  background-color: color-mix(in srgb, var(--c-btw) 14%, transparent);
  padding: 1px 7px;
  border-radius: 99px;
  font-family: 'Inter', sans-serif;
  font-weight: 700;
}

.btw-name {
  color: var(--text);
  font-weight: 700;
}

.time,
.dur {
  font-variant-numeric: tabular-nums;
}

.status-badge {
  color: #fff;
  background-color: var(--danger);
  padding: 1px 7px;
  border-radius: 4px;
  font-weight: 700;
}

.ctx {
  margin-left: auto;
}

.btw-text {
  font-size: 13.5px;
  line-height: 1.5;
  color: var(--text);
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.btw-text--failed {
  color: var(--muted);
  font-style: italic;
  font-size: 12.5px;
}

/* in / out: the data flow, the teaching point of the row */
.flow {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 2px 8px;
  margin: 7px 0 0 2px;
  font-size: 12px;
  color: var(--muted);
}

.flow dt {
  font: 700 10px system-ui;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--c-btw);
  padding-top: 2px;
}

.flow dd b {
  color: var(--text);
  font-weight: 600;
}

.final-tag--btw {
  display: inline-block;
  font: 700 11px system-ui;
  color: color-mix(in srgb, var(--c-btw) 75%, var(--text));
  background-color: color-mix(in srgb, var(--c-btw) 13%, var(--panel-alt));
  padding: 4px 10px;
  border-radius: 99px;
  width: fit-content;
}
</style>
