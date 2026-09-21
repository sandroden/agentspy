<script setup lang="ts">
// Renders a single Anthropic content block (text / thinking / tool_use /
// tool_result / server_tool_use / advisor_tool_result / image / other). Used both for messages in "Request"/"Delta"
// (via MessageBlock) and for the response content in "Response". maxChars,
// if present, truncates text blocks (the "show all" toggle lives in the
// caller, e.g. MessageBlock).
import { computed, inject, ref } from 'vue'
import JsonTree from './JsonTree.vue'
import Collapsible from './Collapsible.vue'
import SystemReminderText from './SystemReminderText.vue'
import { cwdKey } from './detailKeys'
import { relativizeText } from '../../utils/toolIcon'
import { advisorResult } from '../../utils/advisor'

const props = defineProps<{
  block: Record<string, any>
  maxChars?: number
}>()

const cwd = inject(cwdKey, ref(null))

function truncate(text: string): { text: string; truncated: boolean } {
  if (!props.maxChars || text.length <= props.maxChars) return { text, truncated: false }
  return { text: `${text.slice(0, props.maxChars)}…`, truncated: true }
}

const thinkingOut = computed(() => truncate(relativizeText(String(props.block.thinking ?? ''), cwd.value)))

const toolInputJson = computed(() => {
  let json: string
  try {
    json = JSON.stringify(props.block.input ?? {}, null, 2)
  } catch {
    json = String(props.block.input)
  }
  return relativizeText(json, cwd.value)
})

/** tool_result.content can be a string or an array of blocks (text/image). */
const resultContent = computed(() => props.block.content)
const resultIsString = computed(() => typeof resultContent.value === 'string')
const resultText = computed(() =>
  resultIsString.value ? relativizeText(resultContent.value as string, cwd.value) : ''
)
const resultChars = computed(() => {
  const c = resultContent.value
  if (typeof c === 'string') return c.length
  try {
    return JSON.stringify(c).length
  } catch {
    return 0
  }
})

/** `server_tool_use`: a tool the API runs itself, inside the round trip. The
 * advisor's input is `{}`: nothing to show but the explanation. */
const serverToolHasInput = computed(() => {
  const input = props.block.input
  return input != null && typeof input === 'object' && Object.keys(input).length > 0
})

/** `advisor_tool_result`: readable advice, or an encrypted blob never dumped. */
const advice = computed(() => advisorResult(props.block.content))
</script>

<template>
  <div class="content-block" :class="`type-${block.type}`">
    <template v-if="block.type === 'thinking'">
      <div class="label">thinking</div>
      <pre v-if="thinkingOut.text" class="pre-wrap thinking-text">{{ thinkingOut.text }}</pre>
      <!-- redacted thinking: the block is there, its text is not -->
      <p v-else class="server-note">
        🔒 not readable — the API returned this block without its text (only a signature): the model
        thought here, the wire does not show what.
      </p>
    </template>

    <template v-else-if="block.type === 'text'">
      <SystemReminderText :text="String(block.text ?? '')" :max-chars="maxChars" />
    </template>

    <template v-else-if="block.type === 'tool_use'">
      <div class="label">tool_use — {{ block.name }}</div>
      <pre class="pre-wrap code">{{ toolInputJson }}</pre>
    </template>

    <template v-else-if="block.type === 'tool_result'">
      <Collapsible
        :title="`tool_result${block.is_error ? ' (error)' : ''}`"
        :meta="`${resultChars} characters`"
      >
        <pre v-if="resultIsString" class="pre-wrap" :class="{ error: block.is_error }">{{ resultText }}</pre>
        <JsonTree v-else :value="resultContent" />
      </Collapsible>
    </template>

    <template v-else-if="block.type === 'server_tool_use'">
      <div class="label">server_tool_use — {{ block.name }} · run by the API, inside this round trip</div>
      <pre v-if="serverToolHasInput" class="pre-wrap code">{{ toolInputJson }}</pre>
      <p v-else-if="block.name === 'advisor'" class="server-note">
        input <code>{}</code> — there is no question: the API forwards the <b>whole conversation</b> to a
        second model and puts its answer in the block below.
      </p>
      <pre v-else class="pre-wrap code">{}</pre>
    </template>

    <template v-else-if="block.type === 'advisor_tool_result'">
      <template v-if="advice.kind === 'readable'">
        <div class="label">advisor's advice — written by the second model, read by Claude</div>
        <SystemReminderText :text="advice.text" :max-chars="maxChars" />
      </template>
      <template v-else-if="advice.kind === 'redacted'">
        <div class="label">advisor's advice</div>
        <p class="server-note">
          🔒 <b>Not readable.</b> The API — not agentspy — returns the advisor's text as an opaque
          encrypted blob ({{ advice.chars.toLocaleString('en-US') }} characters of
          <code>encrypted_content</code>), the same family as redacted thinking. Claude Code cannot read
          it either: it sends the blob back unchanged in the following requests, where only the model can
          read it. With an older advisor model (opus-4-8) the text came in the clear. Nothing else in this
          round trip is encrypted.
        </p>
      </template>
      <JsonTree v-else :value="block" />
    </template>

    <template v-else-if="block.type === 'image'">
      <div class="label">image ({{ block.source?.media_type ?? '?' }})</div>
    </template>

    <template v-else>
      <JsonTree :value="block" />
    </template>
  </div>
</template>

<style scoped>
.content-block {
  margin-bottom: 0.5rem;
}

.label {
  font-size: 0.72rem;
  color: var(--muted);
  margin-bottom: 0.15rem;
  text-transform: uppercase;
  letter-spacing: 0.02em;
}

.pre-wrap {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-family: inherit;
  font-size: 0.85rem;
}

.pre-wrap.code {
  font-family: ui-monospace, 'SF Mono', Menlo, Consolas, monospace;
  font-size: 0.78rem;
}

.pre-wrap.error {
  color: var(--danger);
}

.type-thinking {
  background-color: var(--panel-alt);
  border-left: 3px solid var(--accent);
  padding: 0.4rem 0.6rem;
  border-radius: 0 4px 4px 0;
}

.thinking-text {
  color: var(--muted);
  font-style: italic;
}

.type-tool_use {
  background-color: var(--panel-alt);
  border-radius: 4px;
  padding: 0.4rem 0.6rem;
}

/* server-side tool and its result: same family, in the advisor's colour */
.type-server_tool_use,
.type-advisor_tool_result {
  background-color: var(--panel-alt);
  border-left: 3px solid var(--c-advisor);
  padding: 0.4rem 0.6rem;
  border-radius: 0 4px 4px 0;
}

.server-note {
  font-size: 0.8rem;
  line-height: 1.45;
  color: var(--muted);
}

.server-note b {
  color: var(--text);
}
</style>
