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
