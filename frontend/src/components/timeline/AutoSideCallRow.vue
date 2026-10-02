<script setup lang="ts">
// A side call Claude Code makes ON ITS OWN — the prompt suggestion or the
// recap (see utils/sideCall) — in the timeline. Same branch as a /btw (it reads
// the whole main context, its answer never re-enters it), but:
//  - the trigger is not you: "⚙ Claude Code · auto", no bubble with a question;
//  - it is COMPACT, one line: these calls come at every turn end (suggestion)
//    and after every pause (recap), so a full card each would double the
//    timeline with an explanation that never changes. The line keeps what
//    does change — what it read, how much from cache, what it answered — and
//    the DetailPanel (click) holds the explanation.
// It stays visible on purpose (no toggle hides it): the cost of these calls,
// paid without anybody asking, is the point to see.
import { computed } from 'vue'
import { useSpyStore } from '../../stores/spy'
import { formatDuration, formatTime, formatTokens } from '../../utils/format'
import { isInterruptedSideCall, SIDE_CALLS, sideCallKind } from '../../utils/sideCall'
import type { EventSummary } from '../../types'

const props = defineProps<{ event: EventSummary }>()

const spy = useSpyStore()

const kind = computed(() => sideCallKind(props.event) ?? 'suggestion')
const info = computed(() => SIDE_CALLS[kind.value])
const failed = computed(() => props.event.status != null && props.event.status >= 400)
/** dropped before the answer (HTTP 200, no usage): an attempt, not an empty call */
const interrupted = computed(() => isInterruptedSideCall(props.event))
const selected = computed(() => spy.selectedEventId === props.event.id)

/** "70.5k (68.4k cached)": what it read, and how much the cache saved. */
const read = computed(() => {
  const u = props.event.usage
  const total = u.input_tokens + u.cache_read_tokens + u.cache_write_tokens
  if (!total) return null
  return { total: formatTokens(total), cached: formatTokens(u.cache_read_tokens) }
})

/** Where the answer goes, short: the column on the right. */
const outShort = computed(() =>
  kind.value === 'suggestion' ? 'to your input box, not the context' : 'shown to you, not the context',
)

function onClick() {
  void spy.select(props.event.id)
}
</script>

<template>
  <div class="auto-row" :class="`auto-row--${kind}`" :data-event-id="event.id">
    <div class="col col-user">
      <span
        class="auto-trigger"
        :title="`Nobody typed this: Claude Code made the call on its own, ${info.when}.`"
        >⚙ Claude Code · auto</span
      >
    </div>

    <div class="col col-claude">
      <div class="branch" aria-hidden="true">
        <span class="spine"></span>
        <span class="fork"></span>
      </div>
      <button
        type="button"
        class="auto-line"
        :class="{ selected, error: failed, interrupted }"
        :title="info.caption"
        @click="onClick"
      >
        <span class="auto-badge">{{ info.emoji }} {{ info.badge }}</span>
        <span class="time">{{ formatTime(event.ts_start) }}</span>
        <span class="dur">{{ formatDuration(event.duration_s) }}</span>
        <template v-if="failed">
          <span class="status-badge">status {{ event.status }}</span>
          <span class="auto-text auto-text--failed">rejected by the API: Claude Code tries again</span>
        </template>
        <template v-else-if="interrupted">
          <span class="status-badge status-badge--interrupted">interrupted</span>
          <span class="auto-text auto-text--failed">closed before any answer: no usage reported</span>
        </template>
        <template v-else>
          <span v-if="read" class="auto-read" title="what it read: the whole main context (and how much of it came from the cache)"
            >read <b>{{ read.total }}</b> ({{ read.cached }} cached)</span
          >
          <span v-if="event.snippet" class="auto-text">“{{ event.snippet }}”</span>
        </template>
      </button>
    </div>

    <div class="col col-tools">
      <span v-if="!failed && !interrupted" class="auto-out" :title="info.out">→ {{ outShort }}</span>
    </div>
  </div>
</template>

<style scoped>
.auto-row {
  display: grid;
  grid-template-columns: 130px 1fr 320px;
  gap: 10px;
  padding: 3px 0;
  align-items: center;
}

.col-user,
.col-tools {
  min-width: 0;
}

/* not you: a neutral, dashed chip instead of the user's bubble */
.auto-trigger {
  display: inline-block;
  font: 600 10px system-ui;
  letter-spacing: 0.03em;
  color: var(--muted);
  border: 1px dashed var(--border);
  border-radius: 99px;
  padding: 2px 8px;
  white-space: nowrap;
  cursor: help;
}

.col-claude {
  position: relative;
  min-width: 0;
  padding-left: 34px;
}

.branch {
  position: absolute;
  left: 0;
  top: -3px;
  bottom: -3px;
  width: 34px;
  pointer-events: none;
}

/* the main line passing by, as in the /btw row */
.spine {
  position: absolute;
  left: 10px;
  top: 0;
  bottom: 0;
  border-left: 2px solid color-mix(in srgb, var(--c-llm) 45%, transparent);
}

/* the fork: dashed, into the call, and nothing brings it back */
.fork {
  position: absolute;
  left: 10px;
  top: 2px;
  width: 21px;
  height: 12px;
  border-left: 2px dashed var(--c-btw);
  border-bottom: 2px dashed var(--c-btw);
  border-bottom-left-radius: 8px;
}

.fork::after {
  content: '';
  position: absolute;
  right: -3px;
  bottom: -5px;
  border-left: 6px solid var(--c-btw);
  border-top: 4px solid transparent;
  border-bottom: 4px solid transparent;
}

/* one line: badge · time · duration · what it read · what it answered */
.auto-line {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
  text-align: left;
  font: 11px 'JetBrains Mono', ui-monospace, monospace;
  color: var(--muted);
  background-color: color-mix(in srgb, var(--c-btw) 4%, var(--panel-alt));
  border: 1px dashed color-mix(in srgb, var(--c-btw) 45%, var(--border));
  border-radius: 8px;
  padding: 3px 10px;
  cursor: pointer;
  /* a narrow column (detail panel open): the line is cut, never spills over */
  overflow: hidden;
  white-space: nowrap;
}

.auto-line:hover {
  border-color: var(--c-btw);
}

.auto-line.selected {
  outline: 2px solid var(--c-btw);
  outline-offset: 2px;
}

.auto-line.error {
  border-color: var(--danger);
}

/* an interrupted attempt: muted, not an error of the API */
.auto-line.interrupted {
  opacity: 0.75;
  border-style: dotted;
}

.status-badge.status-badge--interrupted {
  color: var(--text);
  background-color: color-mix(in srgb, var(--muted) 25%, transparent);
}

.auto-badge {
  flex: none;
  color: var(--c-btw);
  background-color: color-mix(in srgb, var(--c-btw) 14%, transparent);
  padding: 1px 7px;
  border-radius: 99px;
  font-family: 'Inter', sans-serif;
  font-weight: 700;
}

.time,
.dur {
  flex: none;
  font-variant-numeric: tabular-nums;
}

/* the first to give way when the column narrows, after the answer */
.auto-read {
  flex: 0 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  font-variant-numeric: tabular-nums;
}

.auto-read b {
  color: var(--text);
  font-weight: 600;
}

.auto-text {
  flex: 1 1 0;
  min-width: 3em;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: system-ui, sans-serif;
  font-size: 12.5px;
  color: var(--text);
}

.auto-text--failed {
  color: var(--muted);
  font-style: italic;
}

.status-badge {
  flex: none;
  color: #fff;
  background-color: var(--danger);
  padding: 1px 7px;
  border-radius: 4px;
  font-weight: 700;
}

.auto-out {
  font: 600 10.5px system-ui;
  color: color-mix(in srgb, var(--c-btw) 70%, var(--muted));
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  display: block;
  cursor: help;
}
</style>
