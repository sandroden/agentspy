# Installation

Two install scripts automate the setup: `install.sh` (Linux/macOS) and
`install.ps1` (Windows PowerShell). Both are idempotent (safe to re-run) and
reversible.

## What the scripts do

- generate `~/.config/agentspy/hooks.json` from `hooks/settings-example.json`,
  substituting the real path of this checkout for the `/PATH/TO/agentspy`
  placeholder;
- add a `claude-spy [--new] [tag]` function to your shell so a session is spied
  on with a single command.

```bash
git clone <this repo> && cd agentspy
bash install.sh          # or: chmod +x install.sh && ./install.sh
# open a new shell (or: source ~/.bashrc / ~/.zshrc)

cd agentspy && just up
cd my-project-to-spy
claude-spy my-tag
```

On Windows:

```powershell
.\install.ps1
# open a new PowerShell (or: . $PROFILE)
```

## The `claude-spy` shell function

The generated function wraps a single `claude` invocation with everything
needed to spy on it: it points `ANTHROPIC_BASE_URL` at the collector
(`http://127.0.0.1:8082`), sets the tag on both channels
(`ANTHROPIC_CUSTOM_HEADERS: x-agentspy-tag: <tag>` and `AGENTSPY_TAG`), clears
`ANTHROPIC_API_KEY`, and loads the generated `hooks.json` with `--settings`.
The tag argument defaults to `spy` when omitted (`claude-spy` == `claude-spy
spy`), and any other argument is forwarded to `claude` as-is, so `claude-spy
mytag -c` resumes the last conversation. `claude-spy -h` prints the usage
(`-Help` on Windows).

### `--new`: a session with no memory

```bash
cd my-project
claude-spy --new baseline     # virgin session, tagged "baseline"
claude-spy with-memory        # your usual session, tagged "with-memory"
```

Same prompt in both, then compare the two collections in the UI.

`--new` points `CLAUDE_CONFIG_DIR` at a fresh `mktemp -d` directory, so the
session starts with **no user-level state at all**: no `~/.claude/CLAUDE.md`,
no auto-memory (`~/.claude/projects/<slug>/memory/`), no session history, no
`~/.claude/settings.json`, no locally installed plugins, skills, agents,
output styles, and no user-scoped MCP servers. It is the clean arm of an A/B
comparison: same prompt, same project, one run with your accumulated context
and one without — see [run tagging](run-tagging.md) for how the two show up
side by side in the UI.

What it does **not** change, on purpose:

- **the project layer**: `./CLAUDE.md`, `./.claude/settings.json` and
  `./.mcp.json` of the directory you are in are read as usual — `--new` wipes
  *your* context, not the project's;
- **`$HOME`**: git identity, `uv`/`npm` caches and the hook script's
  interpreter keep working (pointing `HOME` at an empty directory would break
  all of them);
- **the login**: `~/.claude/.credentials.json` is copied into the new
  directory (mode `600`), so no re-authentication. Skills synced from your
  Claude account come back too — they live in the account, not on disk, and
  are therefore identical in both arms of the comparison.

Three pieces of UI state are pre-answered in the new directory, so a `--new`
session lands straight on the prompt instead of on a wizard: the first-run
theme picker, the trust dialog for the current directory, and the plugin
marketplace auto-install (which would otherwise clone ~17 MB on every run).

### The one leak: `~/.claude/CLAUDE.md`

Claude Code looks for `CLAUDE.md` and `.claude/CLAUDE.md` in every ancestor of
the working directory, so from any project under `$HOME` it finds
`~/.claude/CLAUDE.md` — not as your global memory this time, but as the project
file of the `$HOME` directory. `CLAUDE_CONFIG_DIR` cannot hide it (neither
could an empty `HOME`: the scan follows the *working directory*, not the home
directory), so `--new` prints a note when the file is there:

```
note: /home/you/.claude/CLAUDE.md is still loaded here (ancestor project file)
```

Verified on Claude Code 2.1.276: from a working directory outside `$HOME` the
file is not loaded at all. For a genuinely clean run, move it aside for the
duration of the comparison:

```bash
mv ~/.claude/CLAUDE.md ~/.claude/CLAUDE.md.off
claude-spy --new baseline
mv ~/.claude/CLAUDE.md.off ~/.claude/CLAUDE.md
```

Everything else stays out: the collected session shows no auto-memory, no
user-level MCP servers and no locally installed plugins — which is exactly what
the payload of the run confirms in the UI.

The directory is printed on startup and **left on disk**, so you can inspect
what the session wrote into it (whether it created any memory, for instance).
Remove the ones you no longer need — each holds a copy of your credentials:

```bash
rm -rf /tmp/claude-spy-new.*
```

## Flags

- `install.sh --uninstall` / `install.ps1 -Uninstall`: remove the `claude-spy`
  function from the shell rc files (the generated `hooks.json` is left in
  place; remove it by hand if you want).
- `install.sh --no-rc` / `install.ps1 -NoRc`: write `hooks.json` only and print
  the function instead of touching your shell config.
- `install.sh --help`.

The function itself has `claude-spy -h` / `claude-spy -Help` (Windows).

`install.ps1` is community-contributed and not covered by CI on Windows —
please report issues.

## Service commands (justfile)

The `justfile` in the repo root drives the collector ([just](https://just.systems)):

| Command | Effect |
|---------|--------|
| `just up` | build the frontend, then start the collector in the background (default port 8082, DB `./agentspy.db`) |
| `just down` | stop the collector |
| `just restart` | `down` + `up` (migrations and rehydration run on start) |
| `just status` | is the collector running? |
| `just build` | build the UI only (served by the collector on `/ui`) |
| `just seed` | populate the demo DB and print how to run it |
| `just test` | run the collector tests |

### Upgrading from a version without event summaries

The timeline and the charts read a small per-event summary instead of the full
payloads. Events recorded by an older version do not have one: `just up` tells
you (with the count and the command) when that is the case. They are summarized
on the fly the first time their session is opened — slow on large sessions — or
all at once, in a few seconds and with the collector running:

```bash
cd server && uv run agentspy-backfill --db ./agentspy.db
```

Variables are overridable: `just port=8082 db=./server/agentspy.db up`. There
is no `just install` — the initial setup is `install.sh` / `install.ps1`.

## See also

- [Providers and gateways](providers-and-gateways.md) — routing one instance
  per upstream (Anthropic, OpenRouter).
- [Hooks](hooks.md) — the hooks channel that `hooks.json` sets up.
- [Development](development.md) — running from source, tests, demo seed.
- [`.okf/runbooks/quickstart.md`](../.okf/runbooks/quickstart.md) — the
  internal quick-start runbook.
