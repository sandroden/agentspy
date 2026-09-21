<script setup lang="ts">
// Token-distribution donut of one model pass (see utils/donut): the detail
// panel draws one for the main model's first pass and, when the round trip
// called the advisor, a second one for the advisor's — same slices, same
// colours, so "99% from cache" and "0% from cache" read side by side.
import { computed } from 'vue'
import { formatTokens } from '../../utils/format'
import { usageDonut, type PassTokens } from '../../utils/donut'

const props = defineProps<{
  tokens: PassTokens
  /** which pass this is, e.g. "pass 1 · opus-5". */
  title: string
  /** cache_write split by TTL, shown next to its slice. */
  cacheTiers?: { label: string; value: number }[] | null
  /** the advisor's pass: pink accent, like its badge and chart mark. */
  advisor?: boolean
}>()

const donut = computed(() => usageDonut(props.tokens))
</script>

<template>
  <div v-if="donut" class="donut-card" :class="{ 'donut-card--advisor': advisor }">
    <div class="donut-title">{{ title }}</div>
    <div class="donut-block">
      <div class="donut-wrap">
        <div class="donut" :style="{ background: donut.gradient }"></div>
        <div class="donut-hole">
          <b>{{ donut.cachePct }}%</b>
          <span>from cache</span>
        </div>
      </div>
      <ul class="donut-legend">
        <li v-for="s in donut.slices" :key="s.key">
          <i class="swatch" :style="{ backgroundColor: s.color }"></i>
          <span class="dl-label">{{ s.label }}</span>
          <b>{{ formatTokens(s.value) }}</b>
          <span v-if="s.key === 'cache_write' && cacheTiers" class="cache-tiers">
            <span v-for="(t, i) in cacheTiers" :key="t.label">
              <span v-if="i > 0"> · </span>{{ t.label }}: {{ formatTokens(t.value) }}
            </span>
          </span>
        </li>
      </ul>
    </div>
    <slot />
  </div>
</template>

<style scoped>
.donut-card {
  flex: 1 1 215px;
  min-width: 0;
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 0.5rem 0.6rem;
}

.donut-card--advisor {
  border-color: color-mix(in srgb, var(--c-advisor) 45%, var(--border));
  background-color: color-mix(in srgb, var(--c-advisor) 5%, transparent);
}

.donut-title {
  font-size: 0.68rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  color: var(--muted);
  margin-bottom: 0.4rem;
}

.donut-card--advisor .donut-title {
  color: var(--c-advisor);
}

.donut-block {
  display: flex;
  align-items: center;
  gap: 0.7rem;
}

.donut-wrap {
  position: relative;
  width: 84px;
  height: 84px;
  flex: none;
}

.donut {
  width: 84px;
  height: 84px;
  border-radius: 50%;
}

.donut-hole {
  position: absolute;
  inset: 14px;
  border-radius: 50%;
  background-color: var(--panel);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
}

.donut-hole b {
  font-size: 0.9rem;
  color: var(--text);
  font-variant-numeric: tabular-nums;
}

.donut-hole span {
  white-space: nowrap;
  font-size: 0.5rem;
  color: var(--muted-faint);
  text-transform: uppercase;
  letter-spacing: 0.03em;
}

.donut-legend {
  list-style: none;
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
}

.donut-legend li {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0 0.35rem;
  font-size: 0.74rem;
  color: var(--muted);
}

.donut-legend .swatch {
  width: 9px;
  height: 9px;
  border-radius: 2px;
  flex: none;
}

.donut-legend .dl-label {
  flex: 1;
  min-width: 0;
  white-space: nowrap;
}

.donut-legend b {
  color: var(--text);
  font-variant-numeric: tabular-nums;
  font-family: 'JetBrains Mono', ui-monospace, monospace;
  font-size: 0.72rem;
}

.donut-legend .cache-tiers {
  flex: 1 0 100%;
  text-align: right;
  font-size: 0.66rem;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  font-family: 'JetBrains Mono', ui-monospace, monospace;
}
</style>
