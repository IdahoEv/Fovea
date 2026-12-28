# ADR-0002: Code layout and layer boundaries

- **Status:** Accepted (2026-12-14)
- **Milestone:** M1a
- **Map items:** §1 code-layout row, §3, B1, B2, B3, B8, B10–B12, B15, E8, E9
- **Sources:** [#280][i280] / PR #286 ([code layout][layout]), amended by [#289][i289] ([effects on other issues][agents-effects]), B1–B3, B8, B10–B12, B15
- **Related:** [0003](0003-records-and-state-ownership.md), [0004](0004-session-identity-launch-and-linking.md), [0005](0005-running-check-exit-resume-and-attention.md), [0008](0008-prompt-delivery-and-composition.md), [0010](0010-telemetry-recording-subset.md)

## Decision

Fovea is one Python 3.13 package with two entry points, `fovea` and `fovea-hook`, and eight internal layers composed only by `commands`, as in [#280][layout-modules]:

`contracts` · `record` · `lifecycle` · `settings` · `adapters` · `telemetry` · `ui` · `install`

- Runtime dependencies: standard library and PyYAML. Dev tooling: pytest, ruff, mypy strict, import-linter.
- Local installation onto `PATH` (E9, amended 2026-12-12 by B9 spike): daily multi-repo use installs non-editably (`uv tool install <clone>`) so `agy --sandbox` can import `fovea` from `~/.local/share/uv/tools/fovea/` outside the Fovea repo; `--editable` is for Fovea development only. Both place `fovea` and `fovea-hook` (Python 3.13) into `~/.local/bin`, and `fovea install` writes the `wm` alias/shim.
- Imports point one way; `record` imports only the standard library. `record/write.py` is importable only from `lifecycle/`. Code adapters accept and return `contracts` dataclasses, never record types, never import another adapter's module, never prompt the user, and never emit telemetry. `adapters/exec.py` strips `HC_TERMINAL_ID` and `HC_SCOPE` when spawning detached non-herdr launchers (`claude --bg`, `opencode run`) so caller terminals never leak into child sessions.
- import-linter declares one contract per module row plus the write guard; `tests/test_boundaries.py` fails for any `src/fovea/` directory without a contract.
- No daemon or background record writer. Records are files; a hook or the next command notices changes.

### Amendments to #280

| #280 says | M1 contract | Source |
|---|---|---|
| Commands in `assets/commands/*.md` | Commands are skills; plugin folder layout is whatever `plugin.json` requires, keeping the 9 non-command procedure/rubric skills separate from the 18 command skills for non-Claude skill pointers ([0008](0008-prompt-delivery-and-composition.md)) | #289, B3 |
| No `commands/prompt.py`; no `list`/`show`/`dismiss` verb mapping | Add `commands/prompt.py` for `fovea prompt <command\|kickoff>`; dispatch `fovea list` and `fovea show [<id>]` to `commands/snapshot.py` and `fovea dismiss <id>` to `commands/session.py` | #289, E8, B15 |
| Adds nothing under `assets/prompts/` beyond kickoff, governor, project-review, backends | Adds `session-rules.md`, `defaults/`, `providers/`; adds `assets/data/commands.yaml` and `assets/data/hooks.yaml` | #289 |
| `install/` renders assets per backend; release archive; `bootstrap.sh` | `install/` is the pointer script: wrappers, hook pointers, OpenCode delegation config, sandbox allowlisting (`B9`). `fovea install` writes the allowlist per agent — Codex `[sandbox_workspace_write] writable_roots` in `config.toml`, agy `write_file(<dir>/**)` permission grants — covering `<state-root>` (which must be a real directory, not a symlink or home/root ancestor) and the git common dir of the clone and each repo the owner lists in user config `install.repos` or passes with `--repo` (never derived from agent-writable `<state-root>` records); rerunning install reconciles manifest-owned entries to the current list, so `--repo` grants apply only to that run while `install.repos` persists, idempotently and without overwriting user config; `fovea uninstall` removes only the entries install added. agy launches also need `--add-dir` for those paths (terminal sandbox). Claude loads the clone. Cloud archive and `fovea build` deferred | #289, B9 |
| `find_asset` resolves prose by same name across layers | No cross-layer replacement; PR and project lenses are discovered additively ([0008](0008-prompt-delivery-and-composition.md)) | #289, B5 |
| Launcher writes no records; the start hook links by `cwd`; `fovea session check` runs on every start | `lifecycle.session` writes `<state-root>/worktrees/<hash>/fovea-pending-launch.json` **before** `adapters/launcher/<agent>.py` spawns the session (or writes the session record directly when `native_id` is known); never link by `cwd`; no lead check on start ([0004](0004-session-identity-launch-and-linking.md)) | B1, B2, E2, B9 |
| `fovea statusline` and its shim write no state | Read-only for session and workstream records, but atomically write disposable live session readings to `<state-root>/readings/<session-id>.json` via `record/` ([0003](0003-records-and-state-ownership.md)) | B11 |
| No store for `projects.json`, `readings/`, or `cache/{hosts,prs}/` | `record/` owns atomic persistence and `record/query.py` reads for `projects.json`, `readings/`, and `cache/{hosts,prs}/`; `record/paths.py` resolves `.git` commondir in pure stdlib (`pathlib`) so `fovea-hook` (`lifecycle/session.py` → `record/write.py`) registers project roots without importing `adapters/worktree` or spawning `git` | B11, B12 |
| No external session stop orchestration seam | `commands/{drop,session}.py` orchestrates external session stop (`hc` terminal stop via `adapters/ui/herdr.py` → per-agent stop primitive in `adapters/agent/<tool>.py` → interactive manual-stop prompt and recheck in `commands/`) ([0005](0005-running-check-exit-resume-and-attention.md)) | B15 |
| Telemetry appends the dotfiles v1 JSONL schema | v0-only log ([0010](0010-telemetry-recording-subset.md)) | B8 |
| `ui/tags.py` emits `MERGED` | `DONE` replaces `MERGED` | #275 |
| `/remind` stays in dotfiles | `/remind` ships in Fovea | #289 |
| Phase 7 tests a same-name override | Dropped | #289 |

### Layering of B1

B1 says "launchers create the session record". Within these boundaries that means:

1. Before invoking `adapters/launcher/<agent>.py`, the launching command (`/start`, `/discuss`, `fovea takeover`) calls `lifecycle.session.prepare_launch`, which writes `fovea-pending-launch.json` under `<state-root>/worktrees/<hash>/` under `with_record_lock` (or writes `<state-root>/sessions/<tool>-<native_id>.json` immediately if `native_id` is pre-assigned). It is record-layer storage, kept apart from `record/pending.py` (the project-review pending-actions queue).
2. The launcher code adapter (`adapters/launcher/<agent>.py`) starts the session and returns a `contracts` fact carrying `native_id` when it can learn it.
3. If `native_id` is returned and the pending-launch file was not already consumed by a `SessionStart` hook or step-1 `fovea prompt kickoff` during launch, `lifecycle.session.start` atomically consumes the pending-launch file and writes the session record.

## Consequences

- Hook, `fovea prompt` and launch all reach the same `lifecycle.session` use cases, so the three entry paths cannot diverge on link, role or purpose rules.
- Hot-path budgets (`fovea statusline` ≤ 100 ms p50, `fovea-hook` ≤ 100 ms p50) remain the gate, with a compiled per-entry shim if Python misses, never a daemon. `fovea-hook` exists in M1a for Claude, but the budget gate runs with the statusline in M1b (map §6 M1b criterion 3).
- The `bench.py` harness from the shell-to-Python spike lived outside the repo, and work-machine baselines were never measured (map §2). The budget gate needs both.
- Migration phases in [#280][layout-migration] remain the order of work; phase 7's override test is gone, and phase 8 cutover is per agent.

## Deferred

- Cloud release archive and standalone binary distribution (`uv tool install <clone>` covers local M1 use, E9; `--editable` for Fovea dev only).
- TUI library for the dashboard (M3).
- Whether `no-cd-write.py` ever moves into Fovea. It stays standalone in M1.

[i280]: https://github.com/IdahoEv/dotfiles/issues/280
[i289]: https://github.com/IdahoEv/dotfiles/issues/289
[layout]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-code-layout.md
[layout-modules]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-code-layout.md#modules-responsibility-entry-points-dependencies
[layout-migration]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-code-layout.md#migration-order
[agents-effects]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-agents.md#effects-on-other-issues
