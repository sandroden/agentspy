<script setup lang="ts">
// The advisor's pass as an entity of its own (opened from the timeline's
// advisor sub-card; the round trip card keeps opening the round trip). It is
// not an event — the API runs it inside the round trip's HTTP call — so it is
// read out of the parent round trip's payload: its usage iteration, and the
// response blocks around the call (utils/advisor splitAdvisorResponse).
//
// Four questions, in order: who ran and what it cost in tokens; what it read
// (no question: the whole conversation — the last words in it are what Claude
// wrote right before calling); what it answered; what Claude did with it.
import { computed } from 'vue'
import type { EventDetail } from '../../types'
import { advisorPassTokens, advisorResult, splitAdvisorResponse, usageIterations } from '../../utils/advisor'
import { formatTokens } from '../../utils/format'
import { abbreviateModel } from '../../utils/model'
import { advisorCost, estimateCost, formatCost, sumCosts } from '../../utils/pricing'
import ContentBlock from './ContentBlock.vue'
import UsageDonut from './UsageDonut.vue'

type AnyRecord = Record<string, any>

const props = defineProps<{ detail: EventDetail }>()
defineEmits<{ (e: 'open-request'): void }>()

const payload = computed<AnyRecord>(() => (props.detail.payload ?? {}) as AnyRecord)
const response = computed<AnyRecord>(() => payload.value.response ?? {})
const request = computed<AnyRecord>(() => payload.value.request ?? {})

const pass = computed(() => advisorPassTokens(usageIterations(response.value.usage)))
const exchanges = computed(() =>
  splitAdvisorResponse((response.value.message ?? response.value.body ?? {}).content),
)

/** The pass's own cost against the whole round trip's (utils/pricing). */
const cost = computed(() => {
  if (!pass.value) return null
  const advisor = advisorCost(pass.value, props.detail.model)
  return { advisor, total: sumCosts(estimateCost(props.detail.usage, props.detail.model), advisor) }
})

/** Size of what was forwarded: the same figures the ↑ Request tab is built on. */
const transcript = computed(() => {
  const body: AnyRecord = request.value.body ?? {}
  const analysis: AnyRecord = request.value.analysis ?? {}
  return {
    messages: Array.isArray(body.messages) ? body.messages.length : 0,
    systemChars: analysis.system_chars ?? 0,
    tools: Array.isArray(body.tools) ? body.tools.length : 0,
    toolsChars: analysis.tools?.chars ?? 0,
  }
})

function chars(n: number): string {
  return `${formatTokens(n)} chars`
}
</script>

<template>
  <div class="advisor-detail">
    <p v-if="!pass && exchanges.length === 0" class="note">This round trip made no advisor call.</p>
    <template v-else>
      <table class="kv">
        <tbody>
          <tr>
            <td>advisor model</td>
            <td>{{ pass?.model ?? '—' }}</td>
          </tr>
          <tr>
            <td>called by</td>
            <td>{{ detail.model ?? '—' }} · server tool <code>advisor</code>, input <code>{}</code></td>
          </tr>
          <tr v-if="pass">
            <td>tokens</td>
            <td>
              <b>{{ formatTokens(pass.input_tokens + pass.cache_read_tokens) }}</b> in ·
              {{ pass.cache_read_tokens > 0 ? `${formatTokens(pass.cache_read_tokens)} from cache` : 'uncached' }} ·
              <b>{{ formatTokens(pass.output_tokens) }}</b> out
            </td>
          </tr>
          <tr v-if="cost">
            <td>estimated cost</td>
            <td title="The advisor at its own model's rates (whole conversation as full-price input + its output), against the whole round trip">
              ≈ <b>{{ formatCost(cost.advisor) }}</b> of the round trip's {{ formatCost(cost.total) }}
            </td>
          </tr>
        </tbody>
      </table>

      <template v-if="pass">
        <div class="section-title">Token distribution</div>
        <div class="donut-one">
          <UsageDonut :tokens="pass" :title="`🧭 advisor · ${abbreviateModel(pass.model ?? detail.model)}`" advisor />
        </div>
        <p class="note">
          Nothing from <b>cache</b>: the advisor is another model, so the conversation the main model finds
          cached is all <b>new input</b> to it, at full price.
        </p>
      </template>

      <template v-for="(x, i) in exchanges" :key="i">
        <div v-if="exchanges.length > 1" class="call-n">advisor call {{ i + 1 }}/{{ exchanges.length }}</div>

        <div class="section-title">What it read</div>
        <p class="note">
          There is no question: the tool input is <code>{}</code> and the API forwards the
          <b>whole conversation</b> — {{ transcript.messages }} messages, system
          {{ chars(transcript.systemChars) }}, {{ transcript.tools }} tools ({{ chars(transcript.toolsChars) }}),
          plus what Claude had written in this response so far.
          <button type="button" class="link" @click="$emit('open-request')">open the request ↑</button>
        </p>
        <div class="sub-title">last thing in the transcript before the call</div>
        <p class="note note--aside">
          Not a question put to the advisor — just the last words it finds in the transcript.
        </p>
        <ContentBlock v-for="(b, j) in x.before" :key="`b${j}`" :block="b" />
        <p v-if="x.before.length === 0" class="note empty">
          Claude called the advisor without writing anything first.
        </p>

        <div class="section-title">What it answered</div>
        <ContentBlock v-if="x.result" :block="x.result" />
        <p v-else class="note empty">No result block in this response (the call did not complete).</p>

        <div class="section-title">What Claude did with it</div>
        <p v-if="x.result && advisorResult(x.result.content).kind === 'redacted'" class="note note--aside">
          The advice cannot be read, its effect can: this is what the main model wrote right after it.
        </p>
        <ContentBlock v-for="(b, j) in x.after" :key="`a${j}`" :block="b" />
        <p v-if="x.after.length === 0" class="note empty">Nothing follows the advice in this response.</p>
      </template>
    </template>
  </div>
</template>

<style scoped>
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

.section-title {
  font-size: 0.75rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  color: var(--c-advisor);
  margin: 1rem 0 0.4rem;
  padding-top: 0.6rem;
  border-top: 1px solid var(--border);
}

.sub-title {
  font-size: 0.7rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.02em;
  color: var(--muted);
  margin: 0.6rem 0 0.15rem;
}

.call-n {
  margin-top: 1.2rem;
  font-size: 0.8rem;
  font-weight: 700;
  color: var(--text);
}

.donut-one {
  display: flex;
}

.note {
  font-size: 0.78rem;
  line-height: 1.45;
  color: var(--muted);
  margin: 0.4rem 0;
}

.note b {
  color: var(--text);
}

.note--aside {
  font-style: italic;
  margin-top: 0;
}

.note.empty {
  font-style: italic;
  border-left: 3px solid var(--border);
  padding: 0.3rem 0.6rem;
}

.link {
  border: 0;
  background: none;
  padding: 0;
  font: inherit;
  color: var(--accent);
  cursor: pointer;
  text-decoration: underline;
}
</style>
