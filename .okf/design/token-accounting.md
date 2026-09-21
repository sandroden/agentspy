---
type: Design Note
title: Token accounting and cost estimation
description: Real usage from the API response for the totals; char/4 estimate for the per-component breakdown; educational pricing per model family and per cache TTL.
tags: [token, usage, costs, cache]
generated: { by: claude-code/claude-opus-5-5, at: 2026-10-02T00:00:00Z }
---

Two levels of precision, deliberate:

- **Real usage (exact)** — from the API response reconstructed from the
  SSE stream: `input_tokens`, `output_tokens`, `cache_read_tokens`,
  `cache_write_tokens` (5m/1h), thinking. It is the source for totals,
  context charts and costs.
- **Per-component estimate (approximate)** — `analyze_request_body()`
  breaks system/tools/messages down into characters and estimates the
  tokens as char/4. It serves the context-fill to show *what* the context
  is made of. Planned improvement: a `count_tokens` endpoint for
  precision.

# Occupancy, not throughput — and the advisor outside of it

The token columns carry the **occupancy** of the context window: the
prompt as `message_start` reports it (`_PROMPT_USAGE_KEYS` in
`providers/anthropic.py`), never the cumulative figures of
`message_delta`, which count the prompt once per pass and made the gauge
spike. It is what the gauge and the fill charts need, and the deliberate
choice ("option A") over billing-exact throughput.

A round trip that calls the **advisor** (a server-side tool, see
[service traffic](/design/service-traffic.md)) makes three passes in one
HTTP call, `usage.iterations` = `message → advisor_message → message`.
Event 2390 of the live DB:

| pass | model | input | cache read | cache write | output |
|---|---|---|---|---|---|
| message | opus-5 | 2 | 95,199 | 1,263 (1h) | 26 |
| advisor_message | opus-5 | **97,763** | **0** | 0 | 3,926 |
| message | opus-5 | 2 | 96,462 | 958 (5m) | 2,278 |

The columns hold the first pass's prompt, and `output_tokens` = 2,304 is
the sum of the two `message` passes: the advisor pass is in **no column**.
It is not occupancy — the main model's window never holds those 97k
tokens twice — so it must not move the gauge or the context chart; but it
is the most expensive thing in the round trip, read **uncached** (cache
read 0 in all 22 measured calls). `ProviderAdapter.advisor_summary` turns
it into a record of its own —
`{model, calls, input_tokens, cache_read_tokens, output_tokens, result, snippet}` —
stored in the event summary and exposed by `/events` and `/stats`
([SQLite schema](/interfaces/sqlite-schema.md),
[REST API](/interfaces/rest-api.md)). The UI gives it the weight of a model
pass: in the timeline a sub-card of its own under the round trip card
(model, its own gauge, in / uncached / out, the opening of the advice) next
to the chip of the call; in the detail panel a second donut — 0% from
cache — beside the main model's ~99%, and an iterations table; in the
context chart a pink diamond around the point, which does not move.

**How it enters the totals** — as a separate, labelled component, never
folded into `input_tokens`:

- *context* (`contextTokens`, peak, gauge, context and composition charts):
  never. Occupancy stays what it is.
- *consumed* (`consumedTokens`, the integral, the cumulative chart, the
  session totals in header / sidebar / sub-agent bars): yes — everything
  the round trip was billed for — with an "of which 🧭 advisor N" line on
  the card.
- *cost*: `advisorCost()` prices the advisor's input at the **full input
  rate of the advisor's own model** (no cache; a cache read would be
  priced as such should it ever appear), its output at the output rate;
  a missing model may use the session model, while unknown rates remain
  unavailable (`null`, displayed as `n/a`), including in combined totals. It is kept out of `estimateCost(usage)`:
  `seriesCost()` / `sessionCost()` add the two, and the cost card shows
  "of which 🧭 advisor $N". For sessions the server sums the records apart
  (`advisor` / `advisor_incl_children`, one entry per advisor model — see
  [REST API](/interfaces/rest-api.md)), so sub-agents that call the
  advisor are priced too (6 of the 22 calls).
- *still out*: the third pass, the main model re-reading the prompt after
  the advice (96,462 cache-read + 958 written in the example). It is
  throughput of the same kind as the multi-pass thinking turns, which
  option A leaves out on purpose; ~$0.05 against the advisor's $0.59 on
  that round trip.

What it changes, measured: event 2390 goes from $0.118 to $0.705
(97,763 × $5/M + 3,926 × $25/M = $0.587 for the advisor alone); session
`20103e96…` — 7 advisor calls, 1.03M tokens re-read uncached — gains $5.70
on a $48.28 estimate. An uncached re-read of the whole conversation costs
10× the cached one the main model pays at every round trip: that is the
lesson the separate line is there to teach.

# Cache write: the TTL is part of the data

A cache write is billed by the TTL it was made with: **5 minutes =
1.25×input**, **1 hour = 2×input**. The API reports the split in
`usage.cache_creation` (`ephemeral_5m_input_tokens` /
`ephemeral_1h_input_tokens`); `normalize_usage` promotes it to the
`cache_write_5m_tokens` / `cache_write_1h_tokens` columns. A provider that
doesn't report the tier leaves them **null** — "unknown tier", which stays
distinct from "0 tokens in that tier" and is priced at the cheaper 5m rate
so it can never inflate the estimate. `frontend/src/utils/cache.ts`
(`cacheWriteTiers`) derives the unknown share as
`cache_write - 5m - 1h`; charts and the TTL card read it from there.

Observed on the live DB (471 round trips): a round trip writes with one
TTL only, never both; **top-level Claude Code sessions write at 1h, Task
subagents at 5m**. Merging the two would have hidden both the strategy and
the cost.

# Cost estimation

`frontend/src/utils/pricing.ts` applies prices in $/Mtoken (educational
values, not an official price list). The family table is the fallback;
above it a short ordered list of regexes on the model id (`VERSIONED`,
same approach as `contextSizeFor()`) catches the generations that no
longer share their family's tier. Rates checked against the Anthropic
price list on 2026-09-25:

| model | in | out | cache read | write 5m / 1h |
| --- | --- | --- | --- | --- |
| opus 5.5 | 4 | 20 | **0.2** | 5 / 8 |
| opus (4.5→5) | 5 | 25 | 0.5 | 6.25 / 10 |
| sonnet 5 | 2 | 10 | 0.2 | 2.5 / 4 |
| sonnet 4.x | 3 | 15 | 0.3 | 3.75 / 6 |
| haiku 4.5 | 1 | 5 | 0.1 | 1.25 / 2 |
| fable/mythos 5.1 | 10 | 50 | **0.25** | 12.5 / 20 |
| fable/mythos 5 | 10 | 50 | 1 | 12.5 / 20 |

The uniform rule "cache read = 0.1×input, write = 1.25× (5m) / 2× (1h)"
holds everywhere **except the cache read of Fable/Mythos 5.1**, billed at
0.025×input: on those models a reread costs a fortieth of the input, not
a tenth, which changes the answer to "is it worth caching" by an order of
magnitude. **Opus 5.5** breaks it too, at 0.05×input (a twentieth), and is
also cheaper than the rest of the Opus family ($4/$20 instead of $5/$25). Sonnet 5 is a second trap: it is on a cheaper tier ($2/$10)
than Sonnet 4.x ($3/$15), so the family alone is not enough.

Non-Anthropic gateways, family-level and unverified since 2026-07: glm
`{0.97, 3.06, 0.18, 0.97 / 0.97}` (OpenRouter rates for glm-5.2; cache
writes are not billed separately there, so both tiers are charged as
plain input; the flash variants are overestimated), kimi
`{3, 15, 0.3, 3 / 3}` (Moonshot kimi-k3 list prices; same convention as
glm; the K2 variants are approximated at this tier). Retired models
(Opus 4.1/4 at $15/$75, Haiku 3.5) are not covered: they fall back to
their family and are underestimated. Only real data, no hypothetical
projection.

# Aggregation

The subagents' tokens (child sessions) are aggregated into the parent
session (`get_sessions` computes the aggregates including recursive
descendants — see [SQLite schema](/interfaces/sqlite-schema.md)); the
advisor calls are aggregated next to them, never into them. The
"cumulative consumption" in the dashboard is the integral of the tokens
over time.

# Codex support

For OpenAI Responses, new input is input_tokens minus input_tokens_details.cached_tokens. Output includes reasoning already; no extra reasoning charge is added. Rates come from the OpenAI list by model id (longest matching id; cached input = cache read, no cache write; `-pro` and unlisted ids → n/a), as an API-equivalent figure also for a ChatGPT login. Unavailable context limits have no reference line. See the [Codex runbook](/runbooks/codex.md).
