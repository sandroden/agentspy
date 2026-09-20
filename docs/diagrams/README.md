# Course diagrams

Three standalone, interactive HTML diagrams built for teaching how a coding
agent uses its context window, with agentspy as the observation tool.
Diagram content (labels, notes, cards) is **in Italian**, because the course
is; the viewer chrome (Legend, Present, Export, guided-view controls) stays in
English — the renderer only localizes its UI for `en` and `zh-CN`.

| File | Type | What it shows |
|------|------|---------------|
| `agentspy-solo-proxy.html` | sequence | The minimal loop, for the opening of the course: prompt → `POST /v1/messages` → upstream → SSE → response → capture → UI, and the next round trip. Only the proxy channel: no hooks, no MCP, nothing to introduce yet beyond `ANTHROPIC_BASE_URL`. |
| `agentspy-round-trip.html` | sequence | The whole loop of one round trip: prompt → hook → `POST /v1/messages` → upstream → SSE → capture → correlation → live UI, and the next round trip carrying the same context plus the `tool_result`. |
| `agentspy-struttura-interna.html` | architecture | The internals: the two observation channels (proxy and hook/MCP ingest), the two specializable layers (`providers/` for the wire protocol, `runtimes/` for the agent conventions) and the path to SQLite, REST/WS and the frontend. |

Suggested order in class: the minimal loop first, then the full round trip once hooks and the
MCP wrapper have been introduced, then the internals. Going from the first to the
second, the single `agentspy` box splits into the proxy and the Collector, and the hook and
MCP channels appear beside them — the same system, told with one more layer of detail.

Each `.html` is self-contained (~800 KB, no network): open it in a browser,
or project it. Useful in class: Light/Dark switch, `Present` mode, the three
guided views at the top (they focus one part of the diagram at a time), search
and click-to-focus on a node, and `Export` to PNG/SVG for slides.

## Regenerating

The sources are the `.json` files next to the HTML; the renderer is the
[archify](https://github.com/tt-a1i/archify) skill (`~/.claude/skills/archify`):

```bash
cd ~/.claude/skills/archify
node bin/archify.mjs validate  sequence     <src>.json --quality showcase --json
node bin/archify.mjs deliver   sequence     <src>.json <out>.html --quality showcase --json
node bin/archify.mjs visual-check <out>.html --json      # browser evidence + screenshots
```

`visual-check` writes the `*.visual-check.*` sidecars (JSON receipt, and
light/dark screenshots at 1440×900 and 2048×1320) in this directory; they are
evidence, not deliverables.

The facts in both diagrams come from the OKF bundle: `.okf/architecture.md`,
`.okf/design/adapter-layers.md`, `.okf/design/correlation.md` and
`.okf/components/collector-server.md`.
