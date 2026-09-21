/** Utility to recognize the model family and assign it a color. */

export type ModelFamily = 'opus' | 'sonnet' | 'haiku' | 'fable' | 'glm' | 'kimi' | 'openai' | 'unknown'

/**
 * Extracts the family ("opus", "sonnet"...) from a model string. Besides the
 * Anthropic families it recognizes GLM and Kimi (Moonshot) ids as they appear on
 * Anthropic-compatible gateways (e.g. OpenRouter "z-ai/glm-5.2" or
 * "moonshotai/kimi-k3", vendor prefix included; Moonshot native "kimi-k3",
 * "kimi-k2-thinking-turbo").
 */
export function modelFamily(model: string | null | undefined): ModelFamily {
  if (!model) return 'unknown'
  if (/(^|\/)(gpt-|o[134](?:-|$)|codex-)/i.test(model)) return 'openai'
  const m = model.match(/claude-([a-z]+)/i)
  const family = m?.[1]?.toLowerCase()
  if (family === 'opus' || family === 'sonnet' || family === 'haiku' || family === 'fable') {
    return family
  }
  if (/(^|\/)glm-/i.test(model)) return 'glm'
  if (/(^|\/)kimi-/i.test(model)) return 'kimi'
  return 'unknown'
}

/**
 * Identifying color per model, used in subagent bars and legends.
 * Covers the Anthropic families plus the gateway families GLM (z-ai/glm-*)
 * and Kimi/Moonshot (kimi-k3, kimi-k2-thinking-turbo, moonshotai/kimi-k3).
 * `unknown` falls back to the global accent.
 */
export function modelColor(model: string | null | undefined): string {
  switch (modelFamily(model)) {
    case 'openai':
      return '#34d399'
    case 'opus':
      return '#a78bfa'
    case 'sonnet':
      return '#22d3ee'
    case 'haiku':
      return '#fbbf24'
    case 'fable':
      return '#f87171'
    case 'glm':
      return '#60a5fa'
    case 'kimi':
      return '#f472b6'
    default:
      return 'var(--accent)'
  }
}

/**
 * Compact "family-major.minor" label (e.g. "opus-4.8"). Duplicated across
 * the timeline/sidebar/context-fill components: this is the shared version
 * for the newer dashboard components.
 */
export function abbreviateModel(model: string | null | undefined): string {
  if (!model) return '—'
  const m = model.match(/claude-([a-z]+)-(\d+)(?:-(\d+))?/i)
  if (m) {
    const [, family, major, minor] = m
    return minor ? `${family}-${major}.${minor}` : `${family}-${major}`
  }
  // Gateway ids ("z-ai/glm-5.2"): drop the vendor prefix, keep the model name.
  const slash = model.lastIndexOf('/')
  const bare = slash >= 0 ? model.slice(slash + 1) : model
  return bare.length > 14 ? `${bare.slice(0, 14)}…` : bare
}
