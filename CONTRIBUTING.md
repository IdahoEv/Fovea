# Contributing

## Checks

CI runs these on every pull request; run them before pushing:

```sh
uv sync
uv run ruff check
uv run mypy --strict src
uv run lint-imports
uv run pytest
```

## Live contract tests

The end-to-end tests drive fake `claude` and `opencode` executables (`tests/fakes.py`). The live tests check each assumption those fakes make against the real binaries, so a fake that drifts from the real tool fails here instead of in a smoke run. They carry the `live` marker; the default run and CI skip them.

```sh
uv run pytest -m live
```

Run them when you change a fake or the adapter code that calls the tool, after upgrading `claude` or `opencode`, and before a release.

| Suite | Checks | Needs | Cost |
| --- | --- | --- | --- |
| `tests/test_live_opencode.py` | `session list` is scoped to the working directory, and its item shape; `session export` works from any directory, and exits 1 with `Session not found` for an unknown or deleted ID; `run --session` creates that ID in `$PWD` | `opencode` on `PATH` | Free: sessions are imported, and `run` uses a nonexistent model so no model call is made |
| `tests/test_live_claude.py` | `claude --bg` ignores `--session-id`; `agents --json` lists the session by `sessionId`; the SessionStart hook payload has the fields Fovea reads | `claude` on `PATH`, logged in | One short turn on `haiku`, about 10 seconds |

A suite skips with the reason when its binary is missing or, for `claude`, not logged in.

Each test runs against throwaway state, never yours: a temporary `CLAUDE_CONFIG_DIR` (with the test worktree pre-trusted), temporary `XDG_*` dirs, and `opencode --standalone` so commands bypass the shared OpenCode service. Tests delete the sessions they create and stop the Claude background daemon they started.

### When a live test fails

The real tool no longer behaves the way Fovea assumes.

1. Confirm the new behavior by hand with the command the test runs.
2. Update the fake in `tests/fakes.py` to match.
3. Fix the adapter in `src/fovea/adapters/` that relied on the old behavior, with a unit test for the new behavior.
4. Update the live test's expectation only after steps 2 and 3.

## Smoke runs

`scripts/smoke` runs the real workflow against isolated Fovea, Claude and OpenCode state, so a smoke run never reads or writes yours.

### Prerequisites

- `uv`, `gh` logged in, `claude` and `opencode` on `PATH`.
- A scratch GitHub repo cloned locally, with a default branch you don't mind having every other local branch deleted from.

### Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `FOVEA_SMOKE_ROOT` | `~/fovea-smoke` | Holds all smoke state: `state/`, `config/`, `claude/`, `bin/`, `watch.log` |
| `FOVEA_SMOKE_REPO` | required for `reset` and `seed` | Path to the scratch repo's main clone |

`scripts/smoke env` prints these exports:

| Export | Value |
| --- | --- |
| `XDG_STATE_HOME`, `XDG_CONFIG_HOME`, `CLAUDE_CONFIG_DIR` | `$FOVEA_SMOKE_ROOT/state`, `/config`, `/claude` |
| `OPENCODE_CONFIG_DIR` | `$FOVEA_SMOKE_ROOT/config/opencode`, overriding any you export |
| `GH_CONFIG_DIR` | Your real gh config dir, so gh stays logged in |
| `OPENCODE_DISABLE_CLAUDE_CODE` | `1`, so OpenCode skips `~/.claude` commands and skills |
| `FOVEA_CHECKOUT`, `CLAUDE_CODE_PLUGIN_DIRS` | This checkout, from `git rev-parse` |
| `FOVEA_SMOKE_ROOT`, `FOVEA_SMOKE_REPO` | As configured, so `scripts/smoke` works in any smoke shell |
| `PATH` | `$FOVEA_SMOKE_ROOT/bin` (the `wm` shim), then this checkout's `.venv/bin` (`fovea`, `fovea-hook`) |

OpenCode reads its global config from `$XDG_CONFIG_HOME/opencode` and extra config from `OPENCODE_CONFIG_DIR`. Both point under the smoke root, so your own OpenCode commands, which would shadow Fovea's, don't load in a smoke shell.

### Subcommands

| Command | Does |
| --- | --- |
| `reset` | Deletes and recreates `state/`, `config/`, `claude/` and `bin/` under the root (it refuses a root that is `/`, `$HOME`, or contains the checkout, and a scratch repo that holds this checkout). Pre-trusts the scratch repo's parent dir in the Claude config, runs `fovea install --yes --bin-dir $FOVEA_SMOKE_ROOT/bin` from this checkout, then removes every worktree and every local branch except the default from the scratch repo |
| `env` | Prints the exports above, for `eval "$(scripts/smoke env)"` |
| `seed N` | Opens N issues in the scratch repo from `scripts/smoke_templates/`. Each one asks for a small module plus a pytest file, and its requested tests skip a behavior that the spec requires, so review has something to flag |
| `watch [--interval S]` | Checks `$XDG_STATE_HOME/fovea` every second (default). When files change, appends `=== <time> <changed files>` followed by `fovea list` output to `$FOVEA_SMOKE_ROOT/watch.log` |

### A typical session

```sh
export FOVEA_SMOKE_ROOT=~/fovea-smoke FOVEA_SMOKE_REPO=~/src/fovea-scratch
scripts/smoke reset
scripts/smoke seed 3

# Tab 2: log state changes
eval "$(scripts/smoke env)"; scripts/smoke watch

# Tabs 3+: run the workflow
eval "$(scripts/smoke env)"; cd "$FOVEA_SMOKE_REPO"
claude                     # first run after a reset may need /login
opencode

# Tab 4
tail -f "$FOVEA_SMOKE_ROOT/watch.log"
```

`reset` wipes `claude/`, so Claude may ask you to log in again after each reset.
