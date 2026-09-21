<script setup lang="ts">
// The advisor's pass, nested under the round trip that called it. Same idea as
// a sub-agent (a chip in the tools column for the CALL, a block for the model
// run it caused), but it is not a session and not a round trip: the API runs it
// inside the same HTTP call, so it has no "n/m" number and never counts as a
// step. It IS a model pass though — another model, its own usage, usually the
// most expensive thing in the round trip — hence a card with its own gauge.
import { computed } from 'vue'
import type { AdvisorCall, Usage } from '../../types'
import { formatTokens } from '../../utils/format'
import { abbreviateModel } from '../../utils/model'
import { advisorCost, formatCost } from '../../utils/pricing'
import ContextGauge from './ContextGauge.vue'

const props = defineProps<{
  advisor: AdvisorCall
  /** the detail panel is showing THIS pass (not just its round trip). */
  selected?: boolean
}>()
defineEmits<{ (e: 'open'): void }>()

/** What the ADVISOR read, against the advisor model's own window. */
const usage = computed<Usage>(() => ({
  input_tokens: props.advisor.input_tokens,
  cache_read_tokens: props.advisor.cache_read_tokens,
  cache_write_tokens: 0,
  output_tokens: props.advisor.output_tokens,
  cache_write_5m_tokens: null,
  cache_write_1h_tokens: null,
}))

const read = computed(() => props.advisor.input_tokens + props.advisor.cache_read_tokens)
const cached = computed(() => props.advisor.cache_read_tokens > 0)
</script>

<template>
  <div
    class="advisor-pass"
    :class="{ selected }"
    title="The advisor's pass: a second model re-reads the whole conversation inside this same round trip. Click to inspect it on its own."
    @click.stop="$emit('open')"
  >
    <div class="pass-meta">
      <span class="pass-name">🧭 advisor pass</span>
      <span class="pass-model" :title="advisor.model ?? ''">{{ abbreviateModel(advisor.model) }}</span>
      <span v-if="advisor.calls > 1" class="pass-calls">×{{ advisor.calls }}</span>
      <ContextGauge :usage="usage" :model="advisor.model" class="ctx" />
    </div>
    <div class="pass-usage">
      <b>{{ formatTokens(read) }}</b> in ·
      <span v-if="cached">{{ formatTokens(advisor.cache_read_tokens) }} from cache</span>
      <span v-else class="uncached">uncached</span>
      · <b>{{ formatTokens(advisor.output_tokens) }}</b> out
      <span class="pass-cost" title="Estimated at the advisor model's rates: the whole conversation as full-price input, plus its output">
        · ≈ {{ formatCost(advisorCost(advisor)) }}
      </span>
    </div>
    <p v-if="advisor.result === 'readable' && advisor.snippet" class="pass-text">{{ advisor.snippet }}</p>
    <p
      v-else-if="advisor.result === 'redacted'"
      class="pass-text pass-text--locked"
      title="The API — not agentspy — returns the advisor's text as an encrypted blob that only the model can read; nothing else in the round trip is encrypted. Click for the details."
    >
      🔒 advice not readable — the API returns it encrypted, like thinking
    </p>
  </div>
</template>

<style scoped>
/* hangs from the round trip card: indented, with a pink connector on the left */
.advisor-pass {
  position: relative;
  margin: 6px 0 0 22px;
  padding: 7px 11px 8px;
  border: 1px solid color-mix(in srgb, var(--c-advisor) 40%, var(--border));
  border-left: 3px solid var(--c-advisor);
  border-radius: 0 9px 9px 0;
  background-color: color-mix(in srgb, var(--c-advisor) 6%, var(--panel-alt));
  cursor: pointer;
}

.advisor-pass::before {
  content: '';
  position: absolute;
  left: -14px;
  top: -7px;
  width: 11px;
  height: 22px;
  border-left: 2px solid color-mix(in srgb, var(--c-advisor) 55%, transparent);
  border-bottom: 2px solid color-mix(in srgb, var(--c-advisor) 55%, transparent);
  border-bottom-left-radius: 7px;
}

.advisor-pass:hover {
  border-color: var(--c-advisor);
}

.advisor-pass.selected {
  border-color: var(--c-advisor);
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--c-advisor) 35%, transparent);
}

.pass-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 2px 8px;
  font-family: 'JetBrains Mono', ui-monospace, monospace;
  font-size: 11px;
  color: var(--muted);
}

.pass-name {
  white-space: nowrap;
  font-family: 'Inter', sans-serif;
  font-weight: 700;
  color: var(--c-advisor);
}

.pass-model {
  color: var(--text);
  font-weight: 600;
}

.ctx {
  margin-left: auto;
}

.pass-usage {
  margin-top: 4px;
  font-family: 'JetBrains Mono', ui-monospace, monospace;
  font-size: 11.5px;
  color: var(--muted);
}

.pass-usage b {
  color: var(--text);
}

.pass-cost {
  color: var(--text);
  white-space: nowrap;
}

.uncached {
  color: var(--c-advisor);
  font-weight: 600;
}

.pass-text {
  margin-top: 5px;
  font-size: 12.5px;
  line-height: 1.4;
  color: var(--text);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.pass-text--locked {
  color: var(--muted);
  font-style: italic;
  font-size: 12px;
}
</style>
