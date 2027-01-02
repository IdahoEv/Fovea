# Review commands

Manual commands that run part of the project's declared ticket cycle ([ADR-0017](adrs/0017-declarative-ticket-cycle.md)).

## Commands

| Command | Reviewers | Runs | Arguments |
|---|---|---|---|
| `/review-cycle`, `/review-round` | All in the project's review loops | Loop(s) to limit, or once | `[base] [quickly\|slowly] [unattended] [--rounds N] [--narrow]` (`unattended`, `--rounds` on `-cycle` only) |
| `/local-review-cycle`, `/local-review-round` | Local only | Same | Same |
| `/github-review-cycle`, `/github-review-round` | GitHub only; requests a review if none is waiting | Same | `[quickly\|slowly] [unattended] [--rounds N]` (`unattended`, `--rounds` on `-cycle` only) |
| `/github-review-comments` | Unresolved PR comments, people's included | Triage and repair once; requests nothing, never polls | `[automatically\|quickly\|slowly]` |
| `/open-pr` | None | Opens or updates the PR; requests nothing | `[--draft --issue <a,b>]` |

## Rules

| Case | Rule |
|---|---|
| Position | A command advances `fovea next` only when it matches the current pending step; otherwise the cycle position stays unchanged. |
| No PR | GitHub commands (and combined commands with GitHub reviews) open a PR via `/open-pr` first. |
| `max_rounds` | Manual rounds count toward the declared loop's `max_rounds`, but the limit never blocks a round or cycle you ask for. |
| Single round | Full review by default. Pass `--narrow` to run the narrowed design-and-correctness pass. |
| Quick and Slow modes | Ways of asking under `repair` in all seven repairing commands: `quickly` presents all findings at once and waits for free-text instructions; `slowly` walks through findings one by one with `AskUserQuestion`. |
| `unattended` | Argument on `/*-review-cycle` that ignores configured `stop` steps in the loop and defers non-auto findings for that run. Set `workflow.unattended: true` in config to select `cycles.unattended` for `fovea next`. |

## CLI helpers

- `fovea review-plan <command> --session <id> [--base <ref>] [--rounds N] [--mode default|quick|slow] [--unattended] [--narrow]` resolves the declared loops, cycle position match, and remaining rounds.
- `fovea request-review --if-idle` requests configured GitHub review bots only when no review is already waiting.
