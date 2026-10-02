---
type: Web App
title: Frontend (Vue 3)
description: Interactive UI for live and replay — dashboard, vertical timeline by turn, context-fill and a tabbed detail panel.
resource: frontend/src
tags: [frontend, vue, vite, pinia, typescript]
generated: { by: claude-code/claude-opus-5-5, at: 2026-10-02T00:00:00Z }
---

Stack: **Vue 3 + Vite + TypeScript + Pinia + vue-router**, no chart
library (custom SVG/DOM); the only rendering dependency is
**markdown-it** (artifact reader). Base path `/ui/`; in dev the Vite proxy
forwards `/api`, `/ingest`, `/ws` to `127.0.0.1:8082`.

```bash
cd frontend && npm run dev      # hot reload
cd frontend && npm run build    # vue-tsc + vite build → dist/ served on /ui
```

# Infrastructure

- `api/client.ts` — fetch to the [REST API](/interfaces/rest-api.md)
  (normalizes the Usage, recomputes the snippet for the detail) and
  `openStream()` on the [WebSocket](/interfaces/websocket.md) with
  backoff reconnection 1s→10s.
- `stores/spy.ts` (Pinia) — central state: sessions, events per session,
  cursor/live (time pause), selected event with a details cache, unseen
  badge. Getters `sessionTree` (parent/child tree), `visibleEvents`
  (filtered by live/cursor) and the playhead ones — `playerSteps`,
  `playerPosition` ("event N/M"), `cursorEvent` — shared by `TimeControls`
  and the timeline metrics. The player only navigates the steps that
  produce visible rows (`isPlayerStep`): with `showHooks` off (default,
  persisted in localStorage) the SessionStart/UserPromptSubmit/Stop hooks
  are skipped by `step`/`setCursor` — no "empty" clicks at the start of a
  human session; with the flag on every event is a step and the hooks
  render as markers.
- `router/index.ts` — `/` → DashboardView, `/session/:id` → SessionView
  (each session has its own URL, openable in another tab).
- `types.ts` — types mirroring the Python store shapes.

# Views and components

- **SessionHeader** (shared by Dashboard and Timeline): section header
  with the session name (tag, fallback to title/id), secondary title,
  live dot, sub-agent badge, meta row (model · duration · tokens · round
  trips) and the Timeline/Dashboard toggle on the right. Same body/weight
  as the **AgentSpy** brand in the sidebar (logo "A" + name in `App.vue`,
  with a WebSocket status dot), so the two headers align. In the
  dashboard it replaces the old identity bar: switching session changes
  the header itself.
- **MetricCards** (shared, `components/MetricCards.vue`): metric cards
  with emoji icons — peak context, tokens consumed (integral),
  consumption/peak, user prompts, round trips, sub-agents (🤖) and **cost
  estimate** from [token accounting](/design/token-accounting.md), plus
  the "+ sub-agents" group. Advisor calls are counted in the consumed
  tokens and in the cost, each with an explicit "of which 🧭 advisor" line
  (and "(N advisor)" on the step note), never in the peak. The same
  `advisorCost()` puts "≈ $0.587" on the timeline's advisor pass sub-card
  and "≈ $0.587 of its $0.705" in the note under the detail panel's two
  donuts and in the advisor-pass detail ("estimated cost"). Used by the dashboard and by the Timeline
  (`SessionSummaryBar`, replacing the old input/output/cache summary), so
  the "numbers" read the same across the two pages; the sub-agents card
  is clickable only in the dashboard (prop `clickableSubagents`).
  **Playhead-aware**: with the props `cursorTs` / `cursorEventId` /
  `cursorLabel` (passed only by the timeline, and only while paused) the
  session cards describe the run *up to the player's position* — cut by
  timestamp via `utils/playhead.ts`, since `stats` holds round trips only
  while the player also steps over hooks — and each shows what the round
  trip under the cursor added ("+38.1k this step"). The
  "incl. sub-agents" row deliberately stays on the run's final totals: the
  cut is about the session you are stepping through, so a single step can
  be weighed against the whole. Without those props (dashboard, LIVE) the
  behaviour is unchanged.
- **DashboardView** (`/ui/`): the "featured" session — `SessionHeader` +
  `MetricCards`, `ContextChart` (context per round trip),
  `CompositionChart` (stacked area cache_read/write/input/output),
  `CumulativeChart` (token integral with drag selection), `SubagentBars`.
  **Everything is scoped to the featured session**: the two line charts
  (`ContextChart`, `CumulativeChart`) draw the featured session (solid)
  and its descendants (dashed) — the same `descendantsOf(featured)` scope
  as `MetricCards` and `SubagentBars`, so featuring a sub-agent shows it
  and what *it* spawned, not its parent or its siblings. Comparison is
  opt-in and deliberately narrow: a "compare with the last sessions you
  visited" checkbox (default off; **one switch owned by the view**,
  `showOthers`, passed to both charts as `v-model:show-others`) overlays,
  dimmed, the last `compareCount` sessions the user *visited* (default 3,
  1–8, set in ⚙️ Customize) — not every session in the store. To compare
  with a session you go and look at it, which puts it in the list
  (`recentSessionIds` in the store, newest first, persisted in
  localStorage; pure logic in `utils/recentSessions.ts`). Both axes are
  scaled on the shown series only: an unrelated 300k-token session must
  not squash the featured one. Both charts have a legend when more than
  one line is drawn. **Stats are loaded lazily**: the view fetches
  `/api/sessions/{id}/stats` only for the featured family, plus the
  compared sessions once "compare" is on, and never for sessions with no
  round trips. It used to fetch every session in the store on open (one
  request, and one server-side payload re-read, per session) — the
  dashboard must never fan out over the whole store.
  **Failed round trips are not data points**: a call the API rejected
  (`status` >= 400 in the stats, e.g. a burst of 529 overloaded) carries no
  usage, and plotted at 0 tokens it read as a context collapse. It keeps
  its slot on the X axis (indexes stay aligned with the timeline) but
  `ContextChart` draws it as an amber × (`--c-tool`, not the red of the
  limit line) hanging at the last known context height, with the HTTP
  status in the tooltip and the same click-to-timeline; the line is one
  polyline per run of successful round trips, so it never dives through a
  failure. `CompositionChart` does the same with its stacked area (a gap +
  ×). `CumulativeChart` is untouched on purpose: a failed call adds 0 to
  the integral, and a flat step is the truth. Pure logic in
  `utils/roundTrips.ts`.
  **Round trips are numbered in the charts**: the tooltips of
  `ContextChart` and `CompositionChart` read "turn N · round trip M", and
  `CumulativeChart`'s drag readout "round trip M–M'". The turn alone did
  not locate a point — a turn holds many round trips, so on a long plateau
  every tooltip said "turn 2". M is the position in its *own* series
  (`Point.idx + 1` / the hit's index + 1), **1-based**: it matches the "N
  round trips" of `SessionHeader`, and each sub-agent or compared line is
  numbered on itself, not across the family. Failed round trips keep their
  slot, so they are counted: the numbering follows the X axis. The
  cumulative readout used to print the raw 0-based index and was fixed in
  the same change, so the same point is not "round trip 14" in one chart
  and inside "13–20" in another.
  **Compactions are marked**: a `PreCompact` hook of the featured session
  (already in the `featuredEvents` the view fetches for the user prompts —
  a raw API read, so independent of the timeline's `showHooks` toggle)
  becomes a violet (`--accent`) dashed vertical in `ContextChart`, labelled
  "auto-compact" or "/compact". It sits halfway down the falling segment —
  between the compaction call and the round trip the context lands on
  (`landingRoundTrip`: the first *successful, non-compaction* round trip
  after the hook, by `ts_start`) — and not on a round trip: an auto-compact
  fires right after a `UserPromptSubmit`, so the compaction call is that
  turn's first round trip and already carries the prompt's green marker.
  The rule needs no `SessionStart source=compact` lookup and covers the
  measured shapes: call present, call absent (data recorded before it was
  recognized — then it is the old "first round trip after the hook"), a
  rejected call retried (both skipped). A failed round trip is never the
  landing: it hangs at the previous height, so the segment towards it is
  flat. When nothing has landed — a session that ended on its `/compact`
  (measured: one of the three), or a live one waiting for the next prompt —
  the marker goes right after the compaction call
  (`lastCompactionCallAfter`), and there is none while the call is not in
  the series yet. The label sits right of the line, at the top; when it
  would run off the chart it flips left *and* to the bottom, because left
  of a compaction the line is at its highest. The `trigger` (auto/manual) is
  not in the event summaries: the view reads it from
  `GET /api/events/{id}` of that one small hook event, cached by id, with
  the plain label "compact" as fallback. Adding it to the summaries was
  rejected: a `SUMMARY_VERSION` bump makes every stored summary stale, and
  they are rebuilt from the payloads (lazily on read, and at the startup
  rehydration) — far from free on a ~1 GB live DB, for one label. The
  **compaction call** itself is a round trip of the featured series
  (`subkind === 'compaction'` in the `/stats` items and in the event
  summaries — see [correlation](/design/correlation.md)): it stays on the
  line, because the context it sends (the whole conversation once more) is
  real, but as a hollow violet point with its own tooltip line;
  `CompositionChart`, which has no per-round-trip marks, says it in the
  tooltip. In the Timeline its card carries a "🗜️ compaction" badge, the
  caption explains the drop and the tools column reads "Summary — replaces
  the conversation" instead of "Final answer": a turn with an auto-compact
  reads prompt → compaction round trip → ordinary round trips.
  **Advisor calls are marked**: a round trip whose `/stats` item carries an
  `advisor` record (a second model re-read the whole conversation inside
  that call — see [token accounting](/design/token-accounting.md)) gets a
  thin pink (`--c-advisor`) diamond drawn AROUND its point in
  `ContextChart`, with `pointer-events: none` so hover and click stay the
  point's; the tooltip adds "advisor re-read X tokens (uncached) · wrote
  Y". The point keeps its height: those tokens are billed, not context. It
  composes with the other marks (a compaction call never has one: that
  request drops the advisor tool). `CompositionChart` says it in the
  tooltip. In the Timeline the advisor follows the **sub-agent
  precedent** — a chip for the CALL, a block for the model run it caused —
  because it is a model pass (another model, its own usage, usually the
  most expensive thing in the round trip), not a tool like Bash: the card
  carries a "🧭 advisor" badge; the tools column shows the call as a pink
  chip with no figures ("server tool · input {}": absent from
  `tool_names`, no hook); and `AdvisorPass.vue` hangs an **advisor pass**
  sub-card under the round trip card — indented, pink connector — with
  the advisor's model, its own `ContextGauge` (what IT read, against the
  advisor model's window via `contextSizeFor`), "97.8k in · uncached ·
  3.9k out" and the opening of the advice (`advisor.snippet`) or
  "🔒 advice not readable — the API returns it encrypted, like thinking".
  It is not an event: no "n/m" number, no effect on round trip counts,
  turn headers or the playhead. Clicking it selects the round trip with
  `spy.select(id, 'advisor')` (`detailFocus` in the store; any other
  selection resets it) and the detail panel switches to its
  **ADVISOR-PASS mode** (`detail/AdvisorPassDetail.vue`, no tabs): the two
  are inspectable separately — the round trip card still opens the round
  trip. Header "🧭 advisor pass" + "inside round trip #n/m ↩" (back to the
  round trip); advisor model, caller, tokens and the advisor's donut ONLY;
  then **What it read** — no question, the whole conversation (messages /
  system / tools sizes, link to the ↑ Request tab) and, above all, the
  assistant blocks of this response BEFORE the call, labelled "not a
  question put to the advisor — just the last words it finds in the
  transcript" (or "Claude called the advisor without writing anything
  first"); **What it answered** — the advice in full or the not-readable
  explanation; **What Claude did with it** — the blocks AFTER the result.
  Everything is read out of the parent round trip's payload (one fetch,
  two views) by `splitAdvisorResponse()`; the sub-card, not the round trip
  card, is outlined while the pass is shown. A sub-agent block stays a full-width violet row with
  its badge in the trigger column, so the two do not read alike.
  **Side questions are not points of the line**: a round trip with
  `subkind === 'btw'` (`/btw`, see [correlation](/design/correlation.md),
  rule 7) read the whole main context but its answer never entered it, so
  `ContextChart` takes it out of the series (`mainLine()`: X axis, round
  trip numbers, prompt and compaction markers are the main line's) and
  draws it as a hollow cyan (`--c-btw`) square on a dashed branch that
  leaves the point of the round trip it followed (`branchIndex()`) and
  never comes back, halfway to the next one, at the height of what it read
  — at least 16 px below the line, or it would sit on it and read as a
  point (the tooltip has the number: "side question #2 (/btw) · turn 15",
  the question, "read the main context + 1 earlier side question: 252.2k
  tokens", "its answer is not added to the context"). Failed attempts are
  not drawn: the retry is the one that read. `CompositionChart` gets the
  main line only (`featuredMainStats`); `CumulativeChart` keeps the side
  questions — they are billed, the integral steps there — so after a side
  question its round-trip numbers run one ahead of the other two charts
  (known limit). `peakContext()` leaves them out, `totalConsumed()` keeps
  them.
  The **prompt suggestion** and the **recap** (`subkind` `suggestion` /
  `recap`, the side calls Claude Code makes on its own, see
  `utils/sideCall.ts`) get the same treatment — out of the series, on a
  dashed cyan branch — with their own hollow glyph: a **diamond** for the
  suggestion, a **circle** for the recap (the `/btw` keeps the square,
  `sideGlyph()`). Several off the same round trip share the gap side by
  side in time order (typically the suggestion as the turn ends, then the
  recap minutes later); past the last point the plot reserves room for
  them (`tailRoom`, 14 px each), or they would fall off the edge. A legend
  row under the chart names the kinds present ("🔮 suggestion — Claude
  Code, on its own"), and the tooltip adds "made by Claude Code on its
  own — nobody asked" and how much came from cache.
  The chart panels render on **dark cards** in both themes (the palette
  tokens are redefined on the container, so the SVG internals — grid,
  ticks, text, legends — adapt). Clicking a point on a chart **takes you
  to the Timeline** of the session, paused on that exact round trip and
  with the detail open (deep link `?event=<id>`, handled by SessionView);
  on the dashboard the right panel stays absent (gated on the route, it
  lives in the Timeline). The session list and the quick start are not in
  the dashboard: sessions live in the left sidebar, the quick start
  behind the "?" button at the bottom left.
- **View switching** (`composables/useViewSwitch.ts`): the rule "which
  session does Timeline go back to" lives there, consumed by the
  `ViewToggle` buttons AND by the **`d` shortcut**
  (`composables/useViewShortcuts.ts`, registered once in `App.vue` outside
  the `router-view`, so it answers on both routes). The toggle sits in the
  section header, which scrolls away: from the middle of a long timeline
  reaching it meant scrolling all the way up and losing the spot, so `d`
  flips the view from wherever you are — no new UI, the key is in the
  buttons' `title` and in the timeline `Glossary`. The shortcut bails on
  ctrl/meta/alt (browser shortcuts), on an INPUT/TEXTAREA/SELECT or
  contenteditable target (same guard as `TimeControls`, extended), and
  while any modal is open — detected by the backdrops
  (`.ctx-modal-backdrop, .art-backdrop, .reminder-overlay, .help-overlay`),
  each mounted under a `v-if`.
- **SessionView**: `SessionHeader` (with the parent/subagent links as
  slots), vertical `TimelineView` grouped by turn (`TurnGroup`,
  `EventCard`, `HookMarker`, `McpCard`, `SubagentBlock`, `UsageBar`),
  `ContextFillPanel` (stacked bar per round trip), `TimeControls`
  (LIVE/PAUSE + scrubber, space and arrows, "⚓ hooks" toggle, an
  "event n/m" counter over the visible steps and a compact
  `tok · $cost (+step)` readout). That readout lives in the **sticky** player
  bar on purpose: the MetricCards scroll out of the viewport as soon as the
  timeline advances, and the number you want while stepping is precisely
  token/cost at that point. Same source and same helpers as the cards
  (`utils/usage`, `utils/playhead`), so the two cannot disagree.
  **Side questions** render as `timeline/SideQuestionRow.vue`, a branch
  off the turn rather than one of its steps: same three columns, but the
  trigger bubble is "💬 You · /btw" with the question (`btw_question` from
  the summary, dashed cyan); in the Claude column a solid vertical stroke
  labelled "main line" passes by and a dashed cyan connector with an
  arrowhead forks off it into a dashed card ("💬 /btw" badge, "side
  question #n" — numbered only when the session has more than one — time,
  duration, gauge, the answer's opening) and never rejoins it; under the
  card an **in / out** pair spells the data flow ("reads the main context
  + 1 earlier side question · 252.2k tokens, 247.0k from cache" / "the
  answer stays in the side thread — never added to the main context"); the
  tools column says "No tools — one answer, off the main line", never
  "Final answer". The number and the "earlier" count come from
  `sideQuestionThread()` on ALL the session's events (stable while the
  player steps): answered ones only, a rejected attempt (HTTP 400, then
  the same question again — measured twice in July) shares its retry's
  number and shows neither flow nor tools tag. `TimelineView` does not
  count them in the turn's "N round trips" nor in its output, adds "💬 N
  side question(s)" to the turn header (answered ones), and never gives
  them the turn's prompt bubble; `TurnGroup` numbers the main line only.
  The **automatic side calls** (suggestion, recap) render as
  `timeline/AutoSideCallRow.vue`, the same branch but **compact, one
  line**: the trigger is a neutral dashed chip "⚙ Claude Code · auto"
  (nobody typed it), then badge ("🔮 suggestion" / "🔁 recap" — the
  suggestion is a guess at your next prompt, hence the crystal ball; it
  used to be 💡, which is the marker of every round trip's mechanical
  caption, "💡 Runs a shell command", so two different things looked the
  same), time,
  duration, "read 71.0k (68.4k cached)" and the answer in quotes, cut
  with an ellipsis; the tools column says where the answer goes ("→ to
  your input box, not the context" / "→ shown to you, not the context").
  Why compact and why no toggle: they come at every turn end (suggestion)
  and after every pause (recap), so a full card each would double the
  timeline with an explanation that never changes — the line keeps what
  changes (what it read, the cache share, the answer: a 2.1.219
  suggestion shows "0 cached", its rewritten history missed the cache)
  and the DetailPanel holds the explanation; and hiding them behind a
  toggle, like the hooks, would hide their cost, which is the point to
  see. The turn header counts the side calls per kind
  (`countSideCalls()` / `sideCallCountParts()`: "🔮 1 suggestion · 🔁 2
  recaps", a rejected attempt not counted), and a side call does not
  stretch the turn's duration (the recap fires ~3 minutes after the
  turn ended; the gap separator shows the pause instead).
  An **interrupted** side call (`isInterruptedSideCall()`: HTTP 200 but
  nothing read and no stop reason — the client closed the stream before
  any answer, measured on suggestion 4292 of session 16d74db4, `usage: {}`)
  is an attempt, not an empty call: the row shows an "interrupted" badge
  and "closed before any answer: no usage reported" instead of the
  snippet (which would fall back to the instruction), the DetailPanel says
  how much it read is not known and "out: nothing", the turn does not
  count it and the chart draws no mark for it (never a point at 0). The
  test is on "nothing read" — input + cache, null or 0 alike — because
  `api/client.normalizeUsage()` turns the null columns into 0 before the
  components see them.
  **User interruptions** (Esc, or a prompt sent while Claude works — see
  [service traffic](/design/service-traffic.md), "User interruptions") are
  told with the two summary fields the server derives, tied together by
  `utils/interruption.ts` (`interruptionLinks()`: the request carrying the
  marker → the main-line round trip before it, the cut stream if any, the
  rejected tool positions via `tool_use_ids`, the `UserPromptSubmit` that
  sent the prompt). `TimelineView` computes the links on ALL the session's
  events and provides them (`INTERRUPTIONS`) to the rows, so a card parked
  on by the player agrees with the DetailPanel. Everything is in the "You"
  blue (`--c-user`): it is the user's own action, distinct from the amber
  × of a failed call and from the side calls' cyan.
  - the **cut round trip** (`truncated`, main line): dashed card, badge
    "✋ interrupted by you" — or "✂ stream cut" / "✂ cut by a network
    error" when no marker confirms it and the proxy recorded no
    `closed_by` (`cutCause()`) —, "cut after it had started: thinking —
    thrown away, never in the context" instead of the snippet, a caption
    of its own, and "✋ Cut off — no answer, no tool" in the tools column:
    never "Final answer" nor "No tool this time". It stays a step of the
    turn (it read the context and is paid); since rule 8 of the
    [correlation](/design/correlation.md) it is the LAST step of the turn
    it answered, not the first of the next one. In `ContextChart` it is a
    point of the line (what it read is real) drawn hollow and dashed, with
    a tooltip line; the chart's legend text says so.
  - the **interrupted tool** (rejected in the next request): its chip is
    dashed with "✋ interrupted by you — result: “rejected”, no output";
    the turn header adds "✋ interrupted".
  - the **request carrying the marker**: above its card a strip "↳
    appended to the same context, in one message:" with chips for the
    rejected tool result, the marker as sent and "your new prompt" (and
    "— and nothing of the cut answer"), and in the trigger bubble "✋ sent
    while Claude was working — 6.2 s into the tool" or "✋ sent after an
    interruption". "While working" is claimed only when the prompt fell
    inside the cut stream, or less than `WORKING_GAP_S` (60 s, Claude
    Code's idle notification) after the step whose tool was rejected;
    rt 3891, sent 1 h 48 min after the last recorded step, reads "after an
    interruption".
  - DetailPanel: the cut round trip gets a blue box — in (the whole
    context, real and paid), out (nothing enters the context), output ("8
    tokens is the count announced when the stream started… what was billed
    is not known"), who (`closed_by`, or "not recorded — the marker in the
    next request says it was you") and a link to the request that tells
    the model; the marker request lists its last user message block by
    block from the payload (tool result / rejected / marker / your prompt)
    under "one user message appended to the same context — not a new
    conversation", with a link back to the interrupted round trip, or
    "not among the recorded ones" when the history holds steps the proxy
    never saw (`previousInterrupted`, rt 3891); the round trip whose tool
    was rejected gets a short note and a link forward.
  `HookMarker` is the pill
  marker of a hook (visible only with the toggle on): it shows that
  Claude Code gave room for a reaction there (in the future: hooks that
  block tool calls) and clicking it opens the payload in the DetailPanel.
- **DetailPanel** (resizable right column, present only in the Timeline):
  header with the title "ROUND TRIP" + green pill `#n/total` and a
  monospace meta row; tabs Summary | Request | Response | Delta | JSON —
  the Summary includes a **donut** of the token distribution
  (cache_read/write/input/output, with % from cache) using theme
  variables, drawn by `detail/UsageDonut.vue` from `utils/donut.ts`; its
  fixed note ("most of the context comes from cache") is now conditional
  on the cache share (false for e.g. a compaction call, cache_read 0).
  A round trip that called the advisor gets **two donuts** — "pass 1 ·
  main model" (the usage columns) and "pass 2 · 🧭 advisor", pink — side
  by side when the panel is wide enough (`flex-wrap`, ~215 px each),
  stacked otherwise: 99% from cache next to 0% from cache is the teaching
  point, and the note under them says so. When `usage.iterations` has more
  than one pass the Summary adds a table of the passes (model, input /
  cache read / cache write / output; the advisor row highlighted) that
  fits the minimum panel width (320 px) and scrolls inside its own wrapper
  below that, plus a note on what the advisor is. `ContentBlock` renders
  `server_tool_use` (for the advisor: "input `{}` — the whole conversation
  is forwarded") and `advisor_tool_result` — readable advice as text; an
  encrypted result as a plain-words explanation (the API, not agentspy,
  returns an opaque blob of N characters that only the model can read;
  nothing else in the round trip is encrypted — see
  [service traffic](/design/service-traffic.md)), never the blob; a
  `thinking` block with no text says "not readable — only a signature"
  instead of an empty box — in the
  Response tab and wherever the blocks come back in a later request;
  A **side question** gets the header "💬 side question (/btw)" with a cyan
  `#n/total` pill (more than one in the session) instead of "round trip
  #i/n" — the turn position counts the main line only — and a dashed box
  opening the Summary: the question, then **in** (what it read and how
  much of it from cache), **out** (one answer, kept in the side thread,
  never added to the main context: the next main round trip carries
  neither question nor answer), **tools** (none) and a one-line contrast
  with a sub-agent; the question comes from the event summary, the detail
  row does not carry it.
  A **suggestion** or a **recap** gets the header "🔮 prompt suggestion" /
  "🔁 recap" with a neutral "⚙ auto" pill, and a dashed box: "made by
  Claude Code on its own — nobody typed it", when it fires, the answer
  (read from the response, the summary snippet is cut), then **in** (the
  whole main context plus Claude Code's instruction, with the cache
  share), **out** (suggestion: offered as your next prompt, enters only if
  you send it, as your own prompt; recap: shown to you, no later request
  carries it — both measured), **tools** (the main line's, sent unchanged:
  the request is the main line's own, which is what keeps it in cache;
  text-only answer) and the one-line lesson: nobody asked, it re-reads the
  whole context and is paid, mostly at cache price, at every turn end or
  pause.
  sub-components `ContentBlock`, `MessageBlock`, `JsonTree`,
  `SystemReminderText` (expanded/compact view of the `<system-reminder>`
  blocks **and of the skill invocations via slash-command**, persisted —
  see [skill & commands](/design/skill-recognition.md)).
- **ContextInventory** (modal opened from the "in context" chips in the
  timeline): cumulative list of what the context drags along the session,
  in order of first appearance. Two actions per row: clicking the row
  opens **ArtifactContentModal** — the reader of the content as it entered
  the context, fetched on demand from
  `GET /api/events/{id}/artifact` on the round trip of first appearance —
  and clicking the `from RT1` / `new · RTn` badge jumps to that round
  trip. The reader renders markdown (`utils/markdown.ts`, markdown-it with
  `html: false` so the injected markers stay visible and there is no
  injection) with a raw/rendered toggle, shows the images inline
  (`data:` URI) and the tool definitions as JSON. In the rendered view the
  `<n>\t` gutter that the Read tool prepends is stripped; the raw view
  keeps it, because those characters are in the context.
- **SessionsSidebar**: at the top the **AgentSpy** brand (in `App.vue`)
  and the "Sessions" label; a tree list; each row shows tag + optional
  title (the session UUID is omitted — the tag identifies) and, on the
  right, the badge with the round-trip count that encodes its state:
  vivid while the session runs, gray once the Stop has arrived (no more
  LIVE chip). Plus the unseen badge. The toggle between the two views
  (`ViewToggle`, "🕐 Timeline | 📊 Dashboard") lives in the central
  area's `SessionHeader`: on "Timeline" it opens the selected session
  (`featuredSessionId`, fallback `currentSessionId`, disabled if both are
  null). The selection is **one and common to both views**:
  `featuredSessionId` is written by the dashboard sidebar click and by
  `openSession`, so opening A in the timeline charts A on the dashboard,
  and picking B on the dashboard opens B on the way back;
  `currentSessionId` only means "what the timeline has loaded".
  `openSession` selects the session explicitly and delegates data loading
  to the private `loadSession`. Background reloads (WebSocket reconnect
  and session refresh) call `loadSession` directly, so refreshing the last
  timeline cannot replace a newer dashboard selection. Reconnect still
  refreshes the events/stats and preserves a paused playhead. Store tests
  cover both selection and playback across a reconnect.
  **Switching view does not cost the playhead**: re-entering the session
  the timeline already holds (`spy.currentSessionId === id`, checked in
  `SessionView.load`) passes `preservePlayback` to `openSession` — the same
  anchor-by-event-id restore the reconnect uses — so Timeline paused on RT
  12 → Dashboard → Timeline comes back on RT 12, not at the live edge;
  opening a *different* session stays a full reset. `TimelineView` follows:
  on mount it scrolls to the bottom only while live, otherwise to the
  cursor card (`scrollToCursor`, shared with the cursor watch) with
  `stickToBottom` off, so the next WS event does not drag the view down.
  `DashboardView` does the opposite on mount — it scrolls its root into
  view: the scroll container (`main.center`) is shared with the timeline
  and keeps its `scrollTop`, so arriving from the middle of a long timeline
  used to drop you halfway down the charts.
  In the dashboard, clicking a row does not navigate: it
  features the session in the charts. In the footer, the "?" (quick start
  modal) and ⚙️ Customize (light/dark theme) buttons.

The identity colors are CSS tokens in `App.vue`, redefined for the light
and dark themes: `--c-user` blue, `--c-tool` amber, `--c-llm` **green**
for the Claude/LLM bubble in the timeline, `--accent` for
selection/links, `--c-advisor` pink for the advisor, `--c-btw` cyan for the
side calls — `/btw`, suggestion, recap: one colour for "reads the context,
answers off it"; who starts it is told by the trigger and the glyph —
(`#0e7490` light, `#22d3ee` dark and on the dashboard's dark cards).

# Utilities

- `utils/pricing.ts` — API cost estimate in $/Mtoken (educational values),
  with a separate rate per cache-write TTL. `estimateCost(usage)` prices a
  Usage; `advisorCost()` prices an advisor call at the advisor model's full
  input rate; `seriesCost()` / `sessionCost()` are the totals every view
  uses (cards, player readout, cumulative selection, sub-agents), so the
  advisor cannot be counted in one place and missed in another. A family table (opus, sonnet,
  haiku, fable, glm = OpenRouter rates, kimi = Moonshot rates) plus a
  `VERSIONED` list of regexes on the model id for the generations that
  break away from their family: opus 5.5 ($4/$20, cache read at
  0.05×input), fable/mythos 5.1 (cache read at
  0.025×input), fable/mythos 5, sonnet 4.x — see
  [token accounting](/design/token-accounting.md).
- `utils/cache.ts` — `cacheWriteTiers()`: splits `cache_write` into
  5m / 1h / unknown tier. Used by the composition chart, the context-fill
  bars, the "cache write TTL" card and the detail panel, so the tiers read
  the same everywhere.
- `utils/playhead.ts` — `statsUpTo()` / `statsForEvent()`: the round trips
  up to the player's timestamp, and the one under the cursor. Pure
  functions (unit-tested) so the cut has one definition.
- `utils/roundTrips.ts` — `isFailedRoundTrip()` / `okRuns()` /
  `anchorIndex()`: which round trips failed (HTTP >= 400), the runs of
  successful ones a chart line is split into, and the successful neighbour
  an error mark hangs from (unit-tested).
- `utils/messageDelta.ts` — `messageDelta()` / `canonicalMessage()`: the
  Delta tab's comparison of two consecutive requests, on a canonical form
  (`cache_control` dropped, string content = single text block) because
  Claude Code moves the cache breakpoints at every request — on a copy of
  the live DB the raw JSON of the earlier messages differed on every pair,
  the canonical one on 10 of 759. What still differs is reported ("N
  earlier message(s) differ…": the prompt cache is invalidated from there)
  next to the added tail; a shorter history (compaction, side call) or a
  partial context gives no delta. The request it compares against is
  `previousOnMainLine()` (`utils/sideCall.ts`): the latest earlier
  round trip of the session that is not a side call. In time order
  the previous call could be a `/btw`, whose request is the main history
  plus the thread and the question: against it the next main round trip
  "lost" them and read as a rewrite (measured: rt 4208 against the side
  question 4205); the same for a suggestion or a recap and their
  instruction. The Delta tab says which side calls it skipped, per kind;
  a side call itself is compared with the main round trip it branched
  from, so its added messages are that round trip's answer, the earlier
  side questions (a `/btw` only: suggestions and recaps do not pile up)
  and the question or instruction. Compaction calls and failed attempts
  stay in: they are requests of the main line (the advisor is not a
  request at all).
- `utils/compaction.ts` — `compactLabel()` / `isCompactionCall()` /
  `landingRoundTrip()` / `lastCompactionCallAfter()`: the label of a
  compaction marker from the PreCompact `trigger`, which round trip is the
  compaction call, the round trip the context lands on, and the call to
  fall back on when nothing landed (unit-tested).
- `utils/sideCall.ts` — `sideCallKind()` / `isSideCall()` /
  `isAutomaticSideCall()` / `SIDE_CALLS` / `mainLine()` /
  `countSideCalls()` / `sideCallCountParts()` / `sideCallReadTokens()` /
  `branchIndex()` / `previousOnMainLine()`: the family of the calls that
  read the whole main context and answer outside it (`btw`, `suggestion`,
  `recap`), who starts each one and the words the UI may say about it
  (only claims measured on the payloads: "never" added to the context in
  every `out`), the main line without them, the per-kind counts, the
  round trip a chart branch leaves from and the Delta's previous request
  (unit-tested). `compaction.ts` never lands a compaction on a side call;
  `caption.ts` gives each kind its own caption.
- `utils/sideQuestion.ts` — `isSideQuestion()` / `sideQuestionThread()` /
  `sideQuestionLabel()` / `sideQuestionInput()` / `SIDE_QUESTION_CAPTION`:
  what is the `/btw`'s alone — the thread of a session (number, earlier
  answered ones, total, failed; suggestions and recaps are not in it) and
  the words of its in-flow (unit-tested).
- `utils/advisor.ts` — `hasAdvisor()` / `advisorTooltip()` /
  `ADVISOR_CAPTION` / `usageIterations()` / `advisorPassTokens()` /
  `advisorResult()` / `splitAdvisorResponse()`: the texts of an advisor
  call, the passes of `usage.iterations`, the advisor's pass summed for
  its donut, the content of an `advisor_tool_result` (object or JSON
  string; readable or encrypted), and a response's blocks split around
  its advisor call(s) — before / call / result / after (unit-tested).
- `utils/donut.ts` — `usageDonut()`: slices, conic gradient and cache
  share of ONE model pass; shared by the two donuts so they compare slice
  by slice (unit-tested). `utils/caption.ts` puts the advisor first in a round
  trip's caption.
- `utils/recentSessions.ts` — `touchRecent()` / `comparableRecent()` /
  `parseCompareCount()`: the most-recently-visited list behind the
  dashboard's "compare" (unit-tested).
- `utils/usage.ts` — `contextTokens` / `consumedTokens` / `aggregateUsage` /
  `totalConsumed` / `peakContext`: the token totals of a series of round
  trips, shared by MetricCards and the player readout. `consumedTokens`
  includes `advisorTokens()`, `contextTokens` never does;
  `totalAdvisorTokens()` is the labelled share and `sessionTokens()` the
  total of a session aggregate (header, sidebar, sub-agent block and bars).
- `composables/useSessionStats.ts` — per-round-trip stats of the open
  session kept fresh (`spy.stats` only loads at openSession; the composable
  reloads `statsBySession` as round trips arrive), used by
  `SessionSummaryBar` and `TimeControls`. `loadStatsFor` shares
  one in-flight `/stats` request per session: opening a timeline used to
  fire one from `loadSession` plus one per composable instance, and again
  at every round trip of a live session.
- `utils/model.ts` — model family/color/abbreviation (including the
  non-Claude families seen via gateway, e.g. `z-ai/glm-5.2` → glm, blue;
  `kimi-k3` / `moonshotai/kimi-k3` → kimi, pink).
- `utils/toolIcon.ts` — emoji per tool (Read 📄, Edit ✏️, Bash 💻, …;
  `Skill` → 🎓, `mcp__*` → 🔌).
- `utils/command.ts` — recognizes slash-commands / skills in user
  messages (see [skill & commands](/design/skill-recognition.md)).
- `utils/format.ts` — tokens, clock time and `formatDuration()` (ms →
  "3.91s" → "13m 49s" → "1h 02m 05s"), which rounds to the unit's
  resolution before choosing the unit, so a carry moves up a unit: 119.6 s
  is "2m 00s", never "1m 60s" (seen on a gap separator of session
  16d74db4).
- `composables/useElementSize.ts`.

# Codex support

Request rendering, snippets and artifacts accept request.normalized with a raw-body fallback. Raw JSON remains intact. Partial/reconstructed context is labeled; OpenAI costs come from a per-model-id list in `utils/pricing.ts` (`n/a` outside it); context limits are not guessed. See the [Codex runbook](/runbooks/codex.md).
