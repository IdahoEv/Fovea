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

## Test runtime

`uv run pytest` runs one worker per core. Use `-n 0` to debug or to read test output in order.

The full run takes about 30 seconds on an idle 10-core Mac; over 45 is a regression.
CI fails the test step after 3 minutes. If your change slows it, compare against the default branch:

```sh
uv run pytest --durations=25
```

Most of the cost is process spawns. In new tests, build repos with `conftest.make_repo`, which copies a template instead of running git, and replace `PATH` with `conftest.SYSTEM_PATH` rather than `/usr/bin`.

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

## Compatibility before 1.0.0

Fovea is unreleased and has no version number yet. Before 1.0.0, carry zero machinery for compatibility with sessions or state from older Fovea versions: no legacy read fallbacks, cross-version locks, cleanup of old paths, or dual-path support for previous releases. Move a file or format outright and update its code and tests; keep only migrations an active milestone explicitly requires for a non-Fovea writer, such as dotfiles records.

## Releasing

One release per milestone. Versions are `0.N.0` for milestone N until Fovea is used on a work machine or by a second person, which makes it 1.0.0. From then on, versions follow [SemVer](https://semver.org), so a breaking change bumps the major number.

1. Run the [live contract tests](#live-contract-tests).
2. In a PR, set the version in `pyproject.toml` and `.claude-plugin/plugin.json`, then run `uv lock`. Claude Code picks up a plugin update only when the `plugin.json` version changes.
3. Merge once CI passes.
4. Create the tag and release, with notes generated from merged PRs:

   ```sh
   gh release create vX.Y.Z --target main --title "vX.Y.Z (MN)" --generate-notes
   ```

The first release also uncomments the release badge in `README.md`.

## Smoke runs

`scripts/smoke` runs the real workflow against isolated Fovea, Claude, OpenCode and Codex state, and installs agy wrappers under the smoke root with `--agy-dir`, so a smoke run never reads or writes yours. The full manual, covering the env exports, what `reset` deletes, the log format and troubleshooting, is in [docs/smoke-harness.md](docs/smoke-harness.md).

**Prerequisites:** `uv`, `gh` logged in, and `claude` and `opencode` on `PATH`. You also need a scratch GitHub repo cloned **outside `$HOME`**. Claude reads every `CLAUDE.md` above its working directory, including `~/.claude/CLAUDE.md`, and `reset` refuses a repo that would pick one up.

| Variable | Default | Meaning |
| --- | --- | --- |
| `FOVEA_SMOKE_ROOT` | `~/fovea-smoke` | All smoke state: `state/`, `config/`, `data/`, `claude/`, `codex/`, `home/`, `gemini/config/`, `bin/`, `watch.log` |
| `FOVEA_SMOKE_REPO` | required by `reset`, `seed`, `rollback` and `check` | The scratch repo's main clone |

| Command | Does |
| --- | --- |
| `reset` | Wipes the smoke state, config, Claude, Codex, OpenCode home, agy and bin dirs. Runs `fovea install` from this checkout into them, then removes the scratch repo's worktrees and every local branch except the default |
| `env` | Prints the exports for `eval "$(scripts/smoke env)"`. These cover isolated `FOVEA_STATE_DIR`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `OPENCODE_CONFIG_DIR` and `OPENCODE_TEST_HOME`, your real `GH_CONFIG_DIR`, `OPENCODE_DISABLE_CLAUDE_CODE=1`, and this checkout first on `PATH` |
| `seed N` | Opens N scratch issues from the 16 templates in `scripts/smoke_templates/`, advancing a rotation cursor so successive calls use fresh scenarios. Each lists acceptance criteria for a small module plus a pytest file, and its requested tests leave a gap a reviewer should flag |
| `rollback` | Deletes `smoke/` and `tests/` from the scratch repo's default branch, commits, and pushes without force |
| `watch` | Appends `fovea list` to `$FOVEA_SMOKE_ROOT/watch.log` and prints it on each state change, labeled with the time and the changed files |
| `check` | Exits 1 if Claude or OpenCode in a smoke shell sees your `~/.claude/CLAUDE.md` or an `~/.agents` skill. Costs one model turn per agent per probe |

A typical session:

```sh
export FOVEA_SMOKE_ROOT=~/fovea-smoke FOVEA_SMOKE_REPO=/Users/Shared/fovea-scratch
scripts/smoke reset
eval "$(scripts/smoke env)"; claude auth login   # reset wipes the smoke Claude login
scripts/smoke check
scripts/smoke seed 3
scripts/smoke watch                              # tab 2, after the same eval
cd "$FOVEA_SMOKE_REPO"; claude                   # tabs 3+, after the same eval
```
