/**
 * Types shared between the store, API client, and components.
 *
 * They mirror the shapes produced by server/agentspy_server/store.py:
 * - Session <- Store.get_sessions()
 * - EventSummary <- Store._event_summary() (used by get_session_events)
 * - EventDetail <- Store.get_event() normalized by the client (see
 *   api/client.ts: the raw DB row is "flat", without nested usage,
 *   duration_s, or snippet; the client rebuilds them for consistency with
 *   EventSummary).
 * - StatsItem <- Store.get_session_stats()
 */

/** Token count for a round trip or session aggregate. */
export interface Usage {
  input_tokens: number
  output_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  /**
   * cache_write split by the TTL the write was made with (5 minutes / 1 hour):
   * the 1h tier costs twice the input, the 5m tier 1.25×, so the split drives
   * the cost estimate. null when the provider doesn't report the tier — the
   * unknown share is cache_write_tokens minus the two, never folded into 5m.
   */
  cache_write_5m_tokens: number | null
  cache_write_1h_tokens: number | null
}

/** Advisor calls summed over a session, one entry per advisor model (each is
 *  priced at its own rates). Billed tokens that are NOT in the session's Usage. */
export type AdvisorTotals = Pick<
  AdvisorCall,
  'model' | 'calls' | 'input_tokens' | 'cache_read_tokens' | 'output_tokens'
>

export interface Session {
  id: string
  tag: string | null
  title: string | null
  model: string | null
  /** null for top-level sessions (not subagents). */
  parent_session_id: string | null
  /** id of the agent/subagent assigned by the correlator, if present. */
  agent_id: string | null
  started_at: number | null
  /** null while the session is live. */
  ended_at: number | null
  live: boolean
  /** session working directory (from the hooks); used to relativize paths. */
  cwd?: string | null
  /** number of distinct turn_index values seen in the session's events. */
  turns: number
  round_trips: number
  /** max(ts_end) - min(ts_start) across the session's events; null if not computable. */
  duration_s: number | null
  /** tokens for this session alone. */
  usage: Usage
  /** tokens for this session plus all its descendants (subagents). */
  usage_incl_children: Usage
  /** advisor calls of this session alone ([] = none; absent from an older collector). */
  advisor?: AdvisorTotals[]
  /** advisor calls of this session plus all its descendants. */
  advisor_incl_children?: AdvisorTotals[]
}

export type EventKind = 'round_trip' | 'hook' | 'mcp'

/**
 * The advisor call made INSIDE a round trip (see utils/advisor): a server-side
 * tool with which the API runs a second model over the whole transcript. Its
 * tokens are in no Usage field — those describe the main model's context.
 * Mirrors ProviderAdapter.advisor_summary().
 */
export interface AdvisorCall {
  /** the advisor's own model: it is priced at ITS rates, not the session's. */
  model: string | null
  /** advisor iterations in the round trip (1 in every capture so far). */
  calls: number
  /** the whole conversation, read uncached: cache_read_tokens is 0 in every capture. */
  input_tokens: number
  cache_read_tokens: number
  output_tokens: number
  /** whether the advice came back as text or encrypted; null = no result block. */
  result: 'readable' | 'redacted' | null
  /** opening of a readable advice, for the timeline sub-card ("" when encrypted). */
  snippet?: string
}

/**
 * A streamed response that ended before the message did (HTTP 200, no stop
 * reason, no error): the client closed it — a user interruption — or the
 * network did. Mirrors ProviderAdapter.stream_truncated() (see utils/interruption).
 */
export interface TruncatedStream {
  /** who closed it, as the proxy recorded it; null = not recorded (older capture). */
  closed_by: 'client' | 'upstream_error' | null
  /** types of the content blocks the stream had started ('thinking', 'text', 'tool_use'). */
  blocks: string[]
}

/**
 * The trace of a user interruption a request carries: the CLI's marker in its
 * last user message, next to the prompt the user sent. Mirrors
 * AgentRuntime.interruption() (see utils/interruption).
 */
export interface InterruptionMarker {
  /** 'tool': a tool was running; 'generation': Claude was writing. */
  phase: 'tool' | 'generation'
  /** the marker as sent, e.g. "[Request interrupted by user for tool use]". */
  marker: string
  /** tool calls whose tool_result is the rejection: their output never reached the model. */
  rejected_tool_ids: string[]
  /** what the user typed after the marker; null when nothing. */
  prompt: string | null
}

/**
 * Lightweight row for event lists (timeline, context-fill): no full
 * payload, loaded lazily with fetchEventDetail/select().
 */
export interface EventSummary {
  id: number
  kind: EventKind
  /**
   * hook_event_name for kind='hook', "<server>:<method>" for kind='mcp'; for a
   * round trip null, 'compaction' for the call that summarizes the
   * conversation (see utils/compaction), or a side call (see utils/sideCall):
   * 'btw' for a side question the user asked while the agent worked,
   * 'suggestion' / 'recap' for the ones Claude Code makes on its own.
   */
  subkind: string | null
  session_id: string | null
  turn_index: number | null
  agent_id: string | null
  ts_start: number | null
  /** ts_end - ts_start; null if the event has no ts_end yet (in progress). */
  duration_s: number | null
  /** time-to-first-byte for a streaming round trip; null otherwise. */
  ttfb_s: number | null
  model: string | null
  status: number | null
  stop_reason: string | null
  usage: Usage
  tool_names: string[]
  /** for round trips: tools called in the response, with an argument hint. */
  tool_uses?: { name: string; hint: string }[]
  /** for Pre/PostToolUse hooks: hint of the tool's argument. */
  tool_hint?: string
  /** short text excerpt (first ~160 chars) for the list preview. */
  snippet: string
  /**
   * For round trips: the first *user* message of the request — the delegated
   * task inside a subagent's session, the initial input for service traffic.
   * Empty for other event kinds. Used as the trigger bubble when no
   * UserPromptSubmit hook exists (see TimelineView fallback).
   */
  input_snippet: string
  /** for round trips: the advisor call made inside it, if any (absent on an EventDetail). */
  advisor?: AdvisorCall | null
  /** for a side question (subkind 'btw'): the question the user typed. */
  btw_question?: string | null
  /** for round trips: ids of the tool calls in the response, in the order of `tool_uses`. */
  tool_use_ids?: string[]
  /** for round trips: the stream was cut before the end of the message (absent on an EventDetail). */
  truncated?: TruncatedStream | null
  /** for round trips: the request carries the CLI's interruption marker (absent on an EventDetail). */
  interruption?: InterruptionMarker | null
}

/** Full row (GET /api/events/:id): EventSummary + full payload. */
/**
 * An element making up the request to the LLM (didactic inventory).
 * No content: only identity + size. Computed server-side by
 * context_artifacts.py on the request.body.
 */
export type ArtifactKind =
  | 'system'
  | 'claude-md'
  | 'memory'
  | 'image'
  | 'at-file'
  | 'file-ref'
  | 'read-file'
  | 'tools'
  | 'skill'
export interface ContextArtifact {
  kind: ArtifactKind
  label: string
  path?: string | null
  description?: string | null
  chars?: number | null
  count?: number | null
  media_type?: string | null
}

/**
 * Content of a single artifact, read on demand
 * (GET /api/events/:id/artifact?key=…): what actually entered the context.
 * `format` is the server's rendering hint; `images` carries the `data:` URIs
 * when the content is graphical (pasted image, PDF pages rendered by a Read).
 * No size: the weight is the one in the inventory (`ContextArtifact.chars`),
 * a single definition for the whole UI.
 */
export interface ArtifactContent {
  kind: ArtifactKind
  label: string
  path?: string | null
  media_type?: string | null
  format: 'markdown' | 'json' | 'image' | 'text'
  content: string | null
  images: string[]
}

export interface EventDetail extends EventSummary {
  ts_end: number | null
  /**
   * Full round trip payload: payload.request.body has system/tools/messages
   * exactly as sent; payload.response.message is the response reconstructed
   * from SSE streaming. For hook/mcp the shape varies (see ingest.py); treat
   * it as raw data to explore in the UI.
   */
  payload: unknown
  /** Inventory of the request's context elements. */
  artifacts?: ContextArtifact[]
}

/** Series point for the context-fill panel (one round trip). */
export interface StatsItem {
  event_id: number
  /** null, 'compaction' for the call that summarizes the conversation, or
   *  'btw' / 'suggestion' / 'recap' for a side call — not a point of the main line. */
  subkind?: string | null
  turn_index: number | null
  ts_start: number | null
  ttfb_s: number | null
  duration_s: number | null
  model: string | null
  /** HTTP status of the call; >= 400 = failed, no usage (see utils/roundTrips). */
  status: number | null
  input_tokens: number
  output_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  /** cache_write split by TTL; null when the provider doesn't report the tier. */
  cache_write_5m_tokens: number | null
  cache_write_1h_tokens: number | null
  /** char (not token) estimates of the request's system/tools/messages; null if unavailable. */
  system_chars: number | null
  tools_chars: number | null
  messages_chars: number | null
  /** Inventory of the context elements for this round trip. */
  artifacts?: ContextArtifact[]
  /** The advisor call made inside this round trip, if any: NOT in the token fields above. */
  advisor?: AdvisorCall | null
  /** for a side question (subkind 'btw'): the question the user typed. */
  btw_question?: string | null
  /** the stream was cut before the end of the message: it read the context, its answer was dropped. */
  truncated?: TruncatedStream | null
  /** the request carries the CLI's interruption marker. */
  interruption?: InterruptionMarker | null
}

export type WsMessage =
  | { type: 'hello'; sessions: Session[] }
  | { type: 'event'; event: EventSummary }
  | { type: 'session'; session: Session }
  | { type: 'session_removed'; id: string }
