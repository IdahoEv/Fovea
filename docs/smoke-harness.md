# Smoke harness manual

`scripts/smoke` runs the real Fovea workflow with Claude and OpenCode against throwaway state. It handles resetting, the environment, scratch issues and the `fovea list` log, which leaves you to drive the agents and judge the results. It never reads or writes your own Fovea, Claude, OpenCode, Codex or agy wrapper state.

## Setup

1. Install `uv`, `gh` (logged in), `claude` and `opencode`, and put them on `PATH`.
2. Create a scratch GitHub repo and clone it **outside `$HOME`**, for example `/Users/Shared/fovea-scratch` on macOS. Claude reads `CLAUDE.md` files in every directory above its working directory. Under `$HOME` that includes your `~/.claude/CLAUDE.md`, which would mix your preferences into the results. `reset` and `check` refuse a repo that has any `CLAUDE.md` above it.
3. Export the two settings, in your shell profile or per session:

| Variable | Default | Meaning |
| --- | --- | --- |
| `FOVEA_SMOKE_ROOT` | `~/fovea-smoke` | Holds all smoke state. `reset` refuses `/`, `$HOME` and any directory that contains this checkout |
| `FOVEA_SMOKE_REPO` | none; `reset`, `seed`, `rollback` and `check` need it | The scratch repo: a plain clone, or a bare layout's root or default-branch checkout. Must not be this repo |

Two scratch repo layouts are supported:

- **Plain clone** — `<repo>/.git` plus the checkout at `<repo>`, the way `git clone` leaves it. Point `FOVEA_SMOKE_REPO` at `<repo>`.
- **Bare layout** — `<repo>/.git` is a bare repository and the checkouts, including `<repo>/main` (or whatever the default branch is called), sit beside it. Set it up with `git clone --bare <url> <repo>/.git` then `git -C <repo>/.git worktree add <repo>/main main`. Point `FOVEA_SMOKE_REPO` at `<repo>` or at `<repo>/main`; both name the same repo. The default-branch checkout survives `reset`, every other worktree goes, and `seed` and `check` run in that checkout. The root's own `CLAUDE.md` counts as inherited instructions, because every worktree under it would load it.

Anything else — a bare repository with no default-branch checkout, or a non-default worktree of a bare layout — is refused before `reset` deletes anything.

4. Run `scripts/smoke reset`, then log Claude in under the smoke config: `eval "$(scripts/smoke env)"; claude auth login`. Every `reset` wipes that login, so repeat it after each one.
5. Run `scripts/smoke check`. It must print `clean` for every probe and agent before you trust a run.

Commands below are run from the checkout root. Each one uses that checkout's code, whatever `fovea` is installed elsewhere.

## Commands

| Command | Does | Touches |
| --- | --- | --- |
| `reset` | Wipes the smoke state, reinstalls Fovea from this checkout, and cleans the scratch repo | `state/`, `config/`, `data/`, `claude/`, `codex/`, `home/`, `herdr-app/`, `gemini/config/`, `gemini/antigravity-cli/` and `bin/` under the root; worktrees and local branches of the scratch repo |
| `env` | Prints `export` lines for `eval "$(scripts/smoke env)"` | Nothing |
| `seed N` | Opens N issues in the scratch repo, advancing the rotation cursor | GitHub issues on the scratch repo; `$FOVEA_SMOKE_ROOT/state/seed-cursor` |
| `rollback` | Deletes `smoke/` and `tests/` from the scratch repo's default branch, commits, and pushes | The scratch repo and its remote |
| `watch [--interval S]` | Logs and prints `fovea list` each time Fovea state changes | `$FOVEA_SMOKE_ROOT/watch.log` |
| `check` | Asks each agent whether your `~/.claude/CLAUDE.md` or an `~/.agents` skill is in its context. Exits 1 unless every probe is clean | One short model turn per agent per probe |

### `reset`

1. Refuses, before deleting anything, if the scratch repo is a layout it can't clean, holds this checkout, sits inside a directory `reset` wipes, or has a `CLAUDE.md` above any of its worktrees.
2. Stops the smoke profile's Claude daemon with `claude daemon stop --any` under the smoke env, which also terminates its background sessions, and reports the daemon PID and session count, or that nothing was running. Only the smoke profile is affected: your own daemon and sessions keep running. A missing `claude` binary or a daemon that isn't running is fine; any other stop failure aborts `reset` before anything is deleted.
3. Deletes and recreates `state/`, `config/`, `data/`, `claude/`, `codex/`, `home/`, `herdr-app/`, `gemini/config/`, `gemini/antigravity-cli/` and `bin/` under the root. `watch.log` survives.
4. Writes `claude/.claude.json`, with onboarding done and the default-branch checkout's parent directory trusted, because Fovea creates worktrees beside that checkout.
5. Runs `fovea install --yes --bin-dir $FOVEA_SMOKE_ROOT/bin --agy-dir $FOVEA_SMOKE_ROOT/gemini/config --agy-cli-dir $FOVEA_SMOKE_ROOT/gemini/antigravity-cli --repo <default-branch checkout>` under the smoke env, so the OpenCode, Codex and agy wrappers, hooks, config, `wm` shim and allowlist land under the root and cover the scratch repo.
6. Removes every worktree of the scratch repo except the default-branch checkout, switches that checkout to the default branch, and deletes every other local branch. Remote branches and issues are left alone.

### `env`

| Export | Value | Why |
| --- | --- | --- |
| `FOVEA_STATE_DIR` | `$FOVEA_SMOKE_ROOT/state` | Fovea records. OpenCode's own `XDG_STATE_HOME` stays real, so its subprocesses don't hang |
| `XDG_DATA_HOME` | `$FOVEA_SMOKE_ROOT/data` | OpenCode's session database. Your OpenCode login isn't stored here and survives `reset`. gh extensions also live here, so they're unavailable in smoke shells |
| `XDG_CONFIG_HOME` | `$FOVEA_SMOKE_ROOT/config` | Fovea settings, the install manifest, and OpenCode's global config |
| `OPENCODE_CONFIG_DIR` | `$FOVEA_SMOKE_ROOT/config/opencode` | Overrides any you export, which OpenCode would load as well |
| `CLAUDE_CONFIG_DIR` | `$FOVEA_SMOKE_ROOT/claude` | Claude settings, sessions and login |
| `CODEX_HOME` | `$FOVEA_SMOKE_ROOT/codex` | Codex skill pointer wrappers and hooks, isolated from your `~/.codex` |
| `OPENCODE_TEST_HOME` | `$FOVEA_SMOKE_ROOT/home` | OpenCode's home override: stops it discovering skills in your `~/.agents` and `~/.claude` |
| `GH_CONFIG_DIR` | Your real gh config dir | Keeps gh logged in |
| `OPENCODE_DISABLE_CLAUDE_CODE` | `1` | OpenCode otherwise loads `~/.claude/CLAUDE.md`, commands and skills |
| `DISABLE_AUTOUPDATER` | `1` | Claude's native updater installs under `XDG_DATA_HOME` and repoints your real `~/.local/bin/claude` there; `reset` wipes `data/`, leaving that symlink dangling |
| `FOVEA_CHECKOUT`, `CLAUDE_CODE_PLUGIN_DIRS` | This checkout | Claude loads Fovea's plugin from it |
| `FOVEA_SMOKE_ROOT`, `FOVEA_SMOKE_REPO` | As configured | `scripts/smoke` behaves the same in every smoke shell |
| `PATH` | `$FOVEA_SMOKE_ROOT/bin`, then `<checkout>/.venv/bin`, then yours | `wm`, `fovea` and `fovea-hook` come from this checkout |

HOME stays unchanged: Claude can't find its login under a different HOME. OpenCode discovers `~/.agents` and `~/.claude` skills from its home, so `OPENCODE_TEST_HOME` points that home at the empty `home/` directory instead. Claude has no override for `~/.agents` skills; `check` probes both agents for them.

agy has no config-dir environment variable, so `reset` passes `--agy-dir $FOVEA_SMOKE_ROOT/gemini/config` and `--agy-cli-dir $FOVEA_SMOKE_ROOT/gemini/antigravity-cli` to `fovea install`; a manual install in a smoke shell needs the same flags. This isolates only the wrappers and settings `fovea install` writes; an `agy` process started in a smoke shell still uses `~/.gemini/config`.

### `seed N`

Opens N issues through `gh issue create`, cycling through the 16 templates in `scripts/smoke_templates/*.md`. The first line of each template, `# Title`, becomes the issue title, with `[smoke <stamp>.i]` appended. Each issue asks for a small module under `smoke/` with a pytest file, its requirements listed under `## Acceptance criteria`. The criteria require a behavior that the requested tests skip, so the review flow has a gap to flag. Each URL prints as soon as its issue exists. To add a scenario, drop a new template in that directory.

`seed` remembers where the next run starts in `$FOVEA_SMOKE_ROOT/state/seed-cursor`, so successive `seed` calls walk the pool instead of reopening its first templates: with 16 scenarios, four parallel agents can run four batches before any scenario repeats. `seed N` starts at the cursor and cycles if N exceeds the remaining pool; the cursor advances as each issue is created. `reset` wipes `state/`, resetting the cursor to the first template.

Every run generates a unique `HHMMSS`-and-UUID stamp. Each issue substitutes that stamp plus its 1-based ordinal for `{run}` in the templates' paths, so stamp `143000` gives the first issue `smoke/slug_143000_1.py` and `tests/test_slug_143000_1.py`. Earlier runs' merges stay on the default branch, but neither their files nor a sibling ticket's files can satisfy a freshly seeded ticket: each one needs new code. That is why the harness never rewinds the default branch, and never force-pushes the scratch repo. Keep `{run}` in the module and test paths of any template you add.

### `rollback`

Deletes `smoke/` and `tests/` from the scratch repo's default-branch checkout, commits the deletion, and pushes it to `origin` without force. It uses the same scratch-repo layout validation and refusal rules as `reset`, so it refuses a layout it cannot clean, the checkout's own repo, a repo inside a wipe target, and a repo that inherits instructions. When only one of the two directories exists, it deletes that one; when neither exists, it prints a clear no-op message and leaves the repo untouched. `rollback` does not move the seed rotation cursor; `reset` resets that along with the smoke state.

### `watch`

Polls `$FOVEA_SMOKE_ROOT/state` every second, or every `--interval` seconds. On each change it appends this block to `watch.log` and prints it to stdout:

```text
=== 2026-12-10T12:00:00 open/Is3.json sessions/abc.json
<fovea list output>
```

Stop it with Ctrl-C.

### `check`

Fails first, with a hint to run `reset`, if a Claude daemon for the smoke profile is still running from before the last `reset`: it answers `claude daemon status` under the smoke env, but the `daemon.json` that `reset` wiped is still gone. Such a daemon holds the wiped login, so anything launched through it fails with `EAUTH`.

Takes the longest line of your real `~/.claude/CLAUDE.md` as a canary, and the first model-visible skill in your real `~/.agents/skills` that Fovea does not itself install, when one exists. It then asks `claude -p --model haiku` and `opencode run`, in the scratch repo under the smoke env, whether that text is in their instructions and whether that skill is among their available skills. Each agent's result prints per probe; the `~/.agents` probe names the skill path:

| Result | Meaning |
| --- | --- |
| `clean` | The agent doesn't see your CLAUDE.md or that `~/.agents` skill |
| `LOADS ~/.claude/CLAUDE.md` | Isolation is broken; don't trust the run |
| `LOADS ~/.agents/skills/<path>` | OpenCode can discover your `~/.agents` skill; confirm the shell ran `eval "$(scripts/smoke env)"` |
| `probe failed (logged in?)` | The agent exited non-zero or gave no YES/NO answer. Usually Claude isn't logged in after a `reset` |

If neither `~/.claude/CLAUDE.md` nor an eligible `~/.agents` skill exists, there is nothing to probe. The probes run without Fovea's plugin, so they add no session to the smoke state.

## A typical session

```sh
export FOVEA_SMOKE_ROOT=~/fovea-smoke FOVEA_SMOKE_REPO=/Users/Shared/fovea-scratch
scripts/smoke reset
eval "$(scripts/smoke env)"; claude auth login
scripts/smoke check
scripts/smoke seed 3

# Tab 2
eval "$(scripts/smoke env)"; scripts/smoke watch

# Tabs 3+: drive the workflow
eval "$(scripts/smoke env)"; cd "$FOVEA_SMOKE_REPO"
claude      # or opencode; then /start an issue that seed opened
```

When you're done, run `scripts/smoke rollback` to remove the seeded implementations from the scratch repo, and close the seeded issues on GitHub if you like. The next `reset` clears everything local.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `refusing scratch repo …: agents there would load …` | Move the scratch repo to a directory with no `CLAUDE.md` above it |
| `refusing scratch repo …: it holds this checkout` | `FOVEA_SMOKE_REPO` points at the Fovea repo; point it at the scratch repo |
| `fovea install exited 1` with `clash:` lines | A file under the smoke root wasn't written by Fovea. Delete it and rerun `reset` |
| Claude says `Not logged in` or `Login expired` | Run `claude auth login` in a smoke shell |
| `fovea start` fails with `EAUTH` from `claude --bg`, even after `claude auth login` | A Claude daemon from before the last `reset` still holds the wiped login. Run `scripts/smoke reset` to stop it, then `claude auth login` again |
| `claude: command not found` after `reset`, outside smoke shells | An auto-update from a smoke shell moved `claude` into the wiped `data/`. Repoint it: `ln -sfn ~/.local/share/claude/versions/<ver> ~/.local/bin/claude` |
| gh asks you to log in | `GH_CONFIG_DIR` is wrong. Run `scripts/smoke env` in a non-smoke shell and check it |
| Your own `/commands` or `~/.agents` skills appear in OpenCode | Run `scripts/smoke check` and confirm the shell ran `eval "$(scripts/smoke env)"` |
