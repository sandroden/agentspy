# Codex through AgentSpy

Use a dedicated instance for Codex: each collector has one provider, runtime,
and upstream. The Claude Code defaults remain available on their usual port.

## Start the collector and CLI

From the AgentSpy checkout, build the UI once:

```bash
npm --prefix frontend ci
npm --prefix frontend run build
```

For Codex signed in with ChatGPT:

```bash
AGENTSPY_PROVIDER=openai-responses AGENTSPY_RUNTIME=codex \
AGENTSPY_UPSTREAM=https://chatgpt.com AGENTSPY_PORT=8085 \
AGENTSPY_DB=agentspy-codex.db uv run --project server agentspy
```

In another terminal, from the project you want to observe:

```bash
/path/to/agentspy/scripts/codex-spy --spy-tag baseline
```

Open <http://127.0.0.1:8085/ui/>. The launcher uses the existing Codex login
and sets a custom Responses provider for that invocation. It does not edit
personal configuration. Codex arguments can follow `--`, for example
`codex-spy -- exec 'Explain this project'`.

For API-key authentication, run the collector with
`AGENTSPY_UPSTREAM=https://api.openai.com` instead, export `OPENAI_API_KEY` in
the CLI terminal, and launch with `--spy-auth api`. The launcher selects
`/v1/responses` for API keys and `/backend-api/codex/responses` for ChatGPT.
The collector upstream must be the matching origin, without those paths.

HTTP/SSE is the default. Add `--spy-websocket` to allow Codex to use the
Responses WebSocket transport. The UI live channel remains `/ws`; model
traffic uses its Responses path. `--spy-url` selects a different collector.

## Optional lifecycle hooks

Proxy capture already uses Codex thread and turn IDs when present. Hooks add
prompt markers, session endings, tool lifecycle events and parent/child links.
Without hooks, prompt counts/markers and subagent relationships are incomplete.

Generate a reviewable hook configuration (stdout only):

```bash
python3 /path/to/agentspy/hooks/codex/install.py
```

To merge it into the observed project's hooks file, preserving existing handlers:

```bash
python3 /path/to/agentspy/hooks/codex/install.py --output /path/to/project/.codex/hooks.json
```

Review and trust the generated handlers with Codex `/hooks`. Codex requires
trust before non-managed hooks execute; project-local hooks also require a
trusted project. See the [official hook documentation](https://learn.chatgpt.com/docs/hooks).
The launcher passes `AGENTSPY_URL` and `AGENTSPY_TAG` to hooks. The bridge posts
with a short timeout, returns empty JSON, and fails silently if the collector
is unavailable. Moving the checkout requires regenerating the absolute command.

## Capture semantics and limits

- Raw requests remain intact in the JSON tab; a separate normalized view powers
  messages, tool calls, images, instructions and artifacts. Unknown items and
  encrypted reasoning remain opaque. No external images are fetched.
- With a ChatGPT login Codex sends neither `tools` nor `instructions`: the tools
  arrive as an `additional_tools` input item grouped in namespaces, the
  instructions as leading `developer` messages. The normalized view maps them to
  tools and instructions, so the context composition (system / tools / messages)
  is meaningful; the JSON tab still shows the request as sent.
- `authorization` and `chatgpt-account-id` are redacted in stored headers.
- `previous_response_id` chains are reconstructed from captured records, including
  after a collector restart. Missing predecessors and server-side conversation
  state are marked partial; AgentSpy cannot infer context it has never observed.
- Reported input tokens include cached tokens in OpenAI usage. AgentSpy subtracts
  the cache share from its new-input column. Reasoning tokens are already part
  of output and are not added again. Character analysis is an estimate of the
  normalized content, not an exact tokenizer measurement.
- Costs use the OpenAI standard-tier list by model id (`frontend/src/utils/pricing.ts`);
  a model outside the list shows `n/a` instead of inheriting Claude rates. With a
  ChatGPT login nothing is billed per token: the figure is the API-equivalent
  cost, for comparison. Context limits are not guessed: an unknown window draws
  no limit line.
- Auxiliary requests with a Codex `request_kind` other than `turn` have separate
  service sessions. WebSocket warmup (`generate: false`) is also a service
  session; its record remains available for context reconstruction. Compaction calls at `/responses/compact` are forwarded but
  are not model round trips; compacted/opaque items remain visible in raw JSON.
- Chat Completions and Realtime are not implemented. The existing MCP wrapper
  can capture transport independently; Codex-specific MCP metadata linking is
  not part of this integration. No local transcript reader is required.

## Verification

```bash
uv run --project server pytest server/tests -q
npm --prefix frontend test -- --run
npm --prefix frontend run build
AGENTSPY_TEST_CODEX_CLI=1 uv run --project server pytest server/tests/test_codex_integration.py -q
```

The optional smoke test runs the installed Codex CLI against a local simulated
Responses upstream using a fake API key. It verifies the launcher, actual wire
format, session persistence and redaction without consuming API tokens.
Coverage also includes HTTP/SSE, WebSocket continuation/disconnect, durable
context reconstruction, identical prompts in different threads, native turn
IDs and subagent hook correlation. CLI behavior was checked with 0.155.1;
remote authentication/availability depends on the installed CLI and account.

A live smoke check on 2026-09-21 used the existing ChatGPT login and a small
`gpt-6-astra` prompt through both HTTP and WebSocket. Both returned the expected
text and captured token usage. The ChatGPT SSE response omitted Content-Type;
the provider recognizes successful streaming requests with that missing header.
This checks basic authentication/capture, not all remote lifecycle/tool flows.
