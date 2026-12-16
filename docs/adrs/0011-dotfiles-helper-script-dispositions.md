# ADR-0011: Dotfiles helper script dispositions

- **Status:** Accepted (2026-12-14)
- **Milestone:** M1b
- **Sources:** [#41][i41], [#41 follow-up plan][i41-plan], M1a exit audit ("Dotfiles helpers still required on PATH"), B9, B14
- **Related:** [0002](0002-code-layout-and-boundaries.md), [0006](0006-settings-layers-and-required-checks.md), [0007](0007-prompt-ownership.md), [0008](0008-prompt-delivery-and-composition.md), [0009](0009-agent-capability-contract.md), [0010](0010-telemetry-recording-subset.md)

## Decision

Fovea eliminates all 19 outside dotfiles helper scripts still referenced by M1a prompts and shipped skill scripts: **14 become `fovea` subcommands, 0 become new `assets/` scripts, and 5 are dropped**. The 3 scripts already shipped under `assets/skills/` (`github-review-poll.sh`, `github-review-state.sh`, `prompt-metrics.sh`) remain in place, and `wm` continues to come from `fovea install`. A static test in `tests/test_prompt_assets.py` enforces a shrink-only allowlist of the 19 helpers until [`#81`][i81] and [`N1`–`N7`][n1] land and [`N8`][i41-plan] empties it.

## Why

- **Self-contained runtime and settings:** Outside `PATH` helpers couple Fovea to an undeclared dotfiles checkout and read legacy files (`~/.config/local-review-only`, `~/.config/github-review-unattended`, `.start-ticket.conf`, `<git-dir>/*`) instead of layered settings ([0006](0006-settings-layers-and-required-checks.md)), record locks ([0003](0003-records-and-state-ownership.md)), and `<state-root>/worktrees/<hash>/` sandbox write paths (`B9`).
- **One Python CLI, not a parallel shell layer:** Several remaining helpers (`merge-run.sh`, `finalize-run.sh`, `sync-run.sh`, `pending-actions.sh`, `prune-worktrees.sh`) already wrap dotfiles Python modules behind a thin shell entry point, so porting one moves its behavior onto Fovea's adapters, required-check evaluation and record stores ([0002](0002-code-layout-and-boundaries.md)) rather than rewriting shell logic.

## Helper dispositions

Every helper from the M1a exit audit's "Dotfiles helpers still required on PATH" table receives one disposition (`fovea` subcommand, `assets/` script, or `Dropped`) and a delivering M1b ticket (`N1`–`N7` are filed; `N8` remains the [proposal][i41-plan]):

| Helper | Current callers | Disposition | Replacement / rationale | M1b ticket |
|---|---|---|---|---|
| `project-config.sh` | `session-rules`, `governor`, `groom`, `project-review` procedures, `project-lens-contract` | `fovea` subcommand | `fovea project-config` (`find`, `list`, `init` across repo files and personal project overlay) | [`N1`][n1] |
| `merge-run.sh` | `merge`, `land`, `session-rules` | `fovea` subcommand | `fovea merge` (enforces [0006](0006-settings-layers-and-required-checks.md) required reviews/conditions, sync gate, merge method, `MERGED` verification, remote branch delete) | [`N2`][n2] |
| `sync-gate.sh` | `merge` | `fovea` subcommand | Folded into `fovea merge` preflight gate | [`N2`][n2] |
| `sync-run.sh` | `sync`, `session-rules` | `fovea` subcommand | `fovea sync` (`--finish`; fetch, `origin/<base>` merge, conflict/divergence handoff, push) | [`N3`][n3] |
| `finalize-run.sh` | `finalize`, `session-rules` | `fovea` subcommand | `fovea finish` options (merge proof, ticket close / Shortcut handoff, base pull, worktree + branch removal, caller shutdown per `#15`, decided in [0005](0005-running-check-exit-resume-and-attention.md): Claude yes, OpenCode reported) | [`N4`][n4] |
| `finalize-check.sh` | `finalize` | `fovea` subcommand | Folded into `fovea finish` preflight check; refuses dirty, unpushed, or unmerged work before closing records | [`N4`][n4] |
| `prune-worktrees.sh` | `finalize` | `fovea` subcommand | `fovea worktree prune` (also reachable as `wm prune`) | [`N4`][n4] |
| `pr-body.sh` | `local-review-cycle`, `session-rules` | Dropped | Already superseded by `fovea open-pr` (`ui/documents.py`), `review-report.json`, and `fovea phase --review-summary`; remove stale prose in `skills/local-review-cycle/SKILL.md` | [`N5`][n5] |
| `request-review.sh` | `github-review-comments`, `session-rules` | `fovea` subcommand | `fovea request-review` (re-requests configured bot/workflow review via `adapters/forge/`) | [`N5`][n5] |
| `review-unattended.sh` | `github-review-comments`, `session-rules` | `fovea` subcommand | `fovea review-unattended` (`active`, `next-round`, `reset` backed by Fovea settings and `<state-root>/worktrees/<hash>/`) | [`N5`][n5] |
| `tracker.sh` | `project-review` procedures, `project-lens-contract`, `project-lens-ticket-triage` | `fovea` subcommand | `fovea tracker` (`list`, `create` through `adapters/tracker/`) | [`N6`][n6] |
| `repo-facts.sh` | `project-review`, `project-review-apply-procedure` | `fovea` subcommand | `fovea repo-facts` (`default-branch` and repo metadata via `adapters/worktree/git.py`) | [`N6`][n6] |
| `pending-actions.sh` | `project-review-apply-procedure`, `project-lens-contract` | `fovea` subcommand | `fovea pending-actions` (`upsert`, `has`, `list` over `record/pending.py`) | [`N6`][n6] |
| `project-review-apply.sh` | `project-review-apply-procedure` | `fovea` subcommand | `fovea project-review-apply` (`commands/project_review.py`) | [`N6`][n6] |
| `project-review-config.sh` | `project-review-apply-procedure` | `fovea` subcommand | `fovea project-review-config` (parses prose `project-review.md` in `commands/project_review.py`) | [`N6`][n6] |
| `wf-event.sh` | `assets/skills/github-review-procedure/github-review-state.sh` | Dropped | Replaced by `review.state` telemetry ([0010](0010-telemetry-recording-subset.md)); remove legacy fallback in `github-review-state.sh` | [`N7`][n7] |
| `session-label.sh` | `governor`, `backends/opencode` | Dropped | Replaced by `fovea session purpose governor` (`#62`) and Fovea title templates (`#74`) | [`N7`][n7] |
| `migrate-use-when.sh` | `local-review-cycle-procedure` | Dropped | One-time legacy reviewer frontmatter migration hint; remove prose line | [`N7`][n7] |
| `mem-guard.sh` | `start` (`skills/start/SKILL.md`, `commands/start.py`) | Dropped | Absorbed into `fovea start` and `fovea discuss` via native `adapters/host/memory.py` (`B14`); no standalone CLI script | [`#81`][i81] |

### Already-shipped scripts (unchanged)

| Script | Shipped path | Status |
|---|---|---|
| `github-review-poll.sh` | `assets/skills/github-review-procedure/github-review-poll.sh` | Kept under `assets/` |
| `github-review-state.sh` | `assets/skills/github-review-procedure/github-review-state.sh` | Kept under `assets/` (`wf-event.sh` call removed in `N7`) |
| `prompt-metrics.sh` | `assets/skills/prompt-review/prompt-metrics.sh` | Kept under `assets/` |

### Rejected options

| Option | Why not |
|---|---|
| Copy the 14 workflow helpers into `assets/` as shell scripts | Duplicates `adapters/{worktree,forge,tracker}/`, bypasses `fovea` settings/locking, and preserves `<git-dir>` writes that fail in Codex/`agy` sandboxes (`B9`). |
| Keep optional `command -v <helper>` fallbacks to dotfiles | Masks missing Fovea behavior on machines with `~/.local/bin` populated and lets behavior diverge by host. |

## Consequences

- `tests/test_prompt_assets.py` fails whenever any shipped prompt, skill, command, agent, hook or `assets/` script names a script Fovea does not ship outside `EXTERNAL_HELPER_ALLOWLIST`, and fails whenever an allowlist entry is no longer named in that corpus. Only the generic lint-example placeholders listed in the test's `GENERIC_PLACEHOLDER_REFS` (`path/to/file.py` and siblings) are exempt, and only as exact tokens, so a real `path/to/…` helper still fails. Each of [`N1`–`N7`][i41-plan] therefore drops its names from the prompts that call them and from the `Transitional tools (M1a)` block in `assets/prompts/session-rules.md`, so the set shrinks helper by helper.
- The audit reads shipped prompt and script text only, so a runtime call site is out of its reach: [`#81`][i81] deletes `MEM_GUARD` from `commands/start.py` in the same change that drops `mem-guard.sh` from the allowlist.
- Known limits, accepted while the allowlist is non-empty: a reference written as `>x.sh` or `${VAR:-default}/x.sh` is missed, only the first member of `{a.sh,b.sh}` is, a bare `.py` filename counts as a script reference, and any path prefix other than `${CLAUDE_PLUGIN_ROOT}/` or `<fovea_root>/` (for example `./`) is compared literally. No shipped file uses those shapes today; tighten the pattern if one appears.
- [`N8`][i41-plan] (depends on `N1`–`N7` and [`#81`][i81]) asserts an empty allowlist and removes the `Transitional tools (M1a)` section from `assets/prompts/session-rules.md`. This ADR adds two duties to the N8 proposal: extending the audit to script names in `src/fovea/`, so a runtime call site cannot outlive its prompt mention, and verifying the Claude and OpenCode workflows with dotfiles `tools/` off `PATH`.

[i41]: https://github.com/IdahoEv/Fovea/issues/41
[i41-plan]: https://github.com/IdahoEv/Fovea/issues/41#issuecomment-7646104931
[i81]: https://github.com/IdahoEv/Fovea/issues/81
[n1]: https://github.com/IdahoEv/Fovea/issues/116
[n2]: https://github.com/IdahoEv/Fovea/issues/112
[n3]: https://github.com/IdahoEv/Fovea/issues/113
[n4]: https://github.com/IdahoEv/Fovea/issues/111
[n5]: https://github.com/IdahoEv/Fovea/issues/114
[n6]: https://github.com/IdahoEv/Fovea/issues/117
[n7]: https://github.com/IdahoEv/Fovea/issues/115
