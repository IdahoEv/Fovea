# ADR-0002: Code layout and layer boundaries

- **Status:** Proposed (draft, 2026-11-29)
- **Milestone:** M1a
- **Map items:** §1 code-layout row, §3, B1, B2, B3, B8
- **Sources:** [#280][i280] / PR #286 ([code layout][layout]), amended by [#289][i289] ([effects on other issues][agents-effects]), B1–B3, B8
- **Related:** [0003](0003-records-and-state-ownership.md), [0004](0004-session-identity-launch-and-linking.md), [0008](0008-prompt-delivery-and-composition.md), [0010](0010-telemetry-recording-subset.md)

## Decision

Fovea is one Python 3.13 package with two entry points, `fovea` and `fovea-hook`, and eight internal layers composed only by `commands`, as in [#280][layout-modules]:

`contracts` · `record` · `lifecycle` · `settings` · `adapters` · `telemetry` · `ui` · `install`

- Runtime dependencies: standard library and PyYAML. Dev tooling: pytest, ruff, mypy strict, import-linter.
- Local installation onto `PATH` (E9): `uv tool install --editable <clone>` places the `fovea` and `fovea-hook` console scripts (with a Python 3.13 interpreter) into `~/.local/bin`, and `fovea install` writes the `wm` alias/shim.
- Imports point one way; `record` imports only the standard library. `record/write.py` is importable only from `lifecycle/`. Code adapters accept and return `contracts` dataclasses, never record types, and never emit telemetry.
- import-linter declares one contract per module row plus the write guard; `tests/test_boundaries.py` fails for any `src/fovea/` directory without a contract.
- No daemon or background record writer. Records are files; a hook or the next command notices changes.

### Amendments to #280

| #280 says | M1 contract | Source |
|---|---|---|
| Commands in `assets/commands/*.md` | Commands are skills; plugin folder layout is whatever `plugin.json` requires ([0008](0008-prompt-delivery-and-composition.md)) | #289, B3 |
| No `commands/prompt.py` | Add `commands/prompt.py` for `fovea prompt <command>` | #289 |
| Adds nothing under `assets/prompts/` beyond kickoff, governor, project-review, backends | Adds `session-rules.md`, `defaults/`, `providers/`; adds `assets/data/commands.yaml` and `assets/data/hooks.yaml` | #289 |
| `install/` renders assets per backend; release archive; `bootstrap.sh` | `install/` is the pointer script: wrappers, hook pointers, OpenCode delegation config. Claude loads the clone. Cloud archive and `fovea build` deferred | #289 |
| `find_asset` resolves prose by same name across layers | No cross-layer replacement; reviewers and lenses are discovered additively ([0008](0008-prompt-delivery-and-composition.md)) | #289, B5 |
| Launcher writes no records; the start hook links by `cwd`; `fovea session check` runs on every start | The launching command writes the session record or a pending-launch file; never link by `cwd`; no lead check on start ([0004](0004-session-identity-launch-and-linking.md)) | B1, B2 |
| Telemetry appends the dotfiles v1 JSONL schema | v0-only log ([0010](0010-telemetry-recording-subset.md)) | B8 |
| `ui/tags.py` emits `MERGED` | `DONE` replaces `MERGED` | #275 |
| `/remind` stays in dotfiles | `/remind` ships in Fovea | #289 |
| Phase 7 tests a same-name override | Dropped | #289 |

### Layering of B1

B1 says "launchers create the session record". Within these boundaries that means:

1. The launcher code adapter (`adapters/launcher/<agent>.py`) starts the session and returns a `contracts` fact carrying `native_id` when it can learn it.
2. The launching command passes that fact to a `lifecycle.session` use case, which writes the record.
3. When no `native_id` comes back, the same use case writes the pending-launch file. It is record-layer storage, kept apart from `record/pending.py`, which is the project-review pending-actions queue.

## Consequences

- Hook, `fovea prompt` and launch all reach the same `lifecycle.session` use cases, so the three entry paths cannot diverge on link, role or purpose rules.
- Hot-path budgets (`fovea statusline` ≤ 45 ms p50, `fovea-hook` ≤ 40 ms p50) remain the gate, with a compiled per-entry shim if Python misses, never a daemon. `fovea-hook` exists in M1a for Claude, but the budget gate runs with the statusline in M1b (map §6 M1b criterion 3).
- The `bench.py` harness from the shell-to-Python spike lived outside the repo, and work-machine baselines were never measured (map §2). The budget gate needs both.
- Migration phases in [#280][layout-migration] remain the order of work; phase 7's override test is gone, and phase 8 cutover is per agent.

## Deferred

- Cloud release archive and standalone binary distribution (`uv tool install --editable <clone>` covers local M1 use, E9).
- TUI library for the dashboard (M3).
- Whether `no-cd-write.py` ever moves into Fovea. It stays standalone in M1.

[i280]: https://github.com/IdahoEv/dotfiles/issues/280
[i289]: https://github.com/IdahoEv/dotfiles/issues/289
[layout]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-code-layout.md
[layout-modules]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-code-layout.md#modules-responsibility-entry-points-dependencies
[layout-migration]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-code-layout.md#migration-order
[agents-effects]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-agents.md#effects-on-other-issues
