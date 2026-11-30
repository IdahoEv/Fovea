# ADR-0009: Agent capability contract, fallbacks, and subagent question routing

- **Status:** Proposed (draft, 2026-11-29)
- **Milestone:** M1a
- **Map items:** §1 agents row, §4 command support table, §6 M1a criterion 4, B1–B5, B7
- **Sources:** [#289][i289] / PR #293 ([agents §Missing features][agents-feat], [agents §Feature inventory][agents-inv]), [`opencode-local.md`][oc-local], B1–B5, B7
- **Related:** [0001](0001-m1-scope-and-decision-sources.md), [0004](0004-session-identity-launch-and-linking.md), [0005](0005-running-check-exit-resume-and-attention.md), [0007](0007-prompt-ownership.md), [0008](0008-prompt-delivery-and-composition.md)

## Decision

`assets/data/commands.yaml` declares the target `agents`, `required` features, and `optional` features for every command.

- **Agent not listed:** `fovea install` writes no wrapper for that agent.
- **Required feature missing:** the command stops immediately and names the missing feature. It never runs subagent work inline as a fallback.
- **Optional feature missing:** the command prints a notice, uses the feature's fallback below, and continues.

### Feature implementations and fallbacks on Claude Code and OpenCode

| Feature | Claude Code (`2.1.332`) | OpenCode (`2.3.2` / `2.4.2`) | Fallback when optional & missing |
|---|---|---|---|
| `subagent` | `fovea:<name>` plugin agent with fresh context | `general` subagent (1-level) or `workflow-manager` custom agent (2-level), reading the clone's agent/skill files and `backends/opencode.md` | **None** (required for review and Automatic repair; command stops) |
| `nested-subagent` | 3 levels supported by default | Requires `experimental.subagent_depth >= 2` and `workflow-manager` configured by `fovea install` | **None** (stops if OpenCode delegation setup is absent) |
| `parallel-subagents` | Parallel launches (up to 20) | Background subagent launches in batches | Run one subagent at a time |
| `ask-user` | `AskUserQuestion` in main session | `question` tool in main session | Print full self-contained question and end turn; never assume approval |
| `background-wait` | Background `github-review-poll.sh` | Unverified (`U`); uses fallback when unavailable | Print notice that the user must rerun `/github-review-comments` |
| `session-launch` | `claude --bg` | `opencode run --title '<label>' "$(cat <kickoff>)"` on the shared server | Print worktree and kickoff paths |
| `plan-gate` | `--permission-mode plan` at launch | None; uses fallback | Ask for plan approval via blocking `question` with a notice that the gate rests on written rules |
| `session-list` | `claude agents --json` + worktrees, PRs, Fovea records | `opencode session list --format json` per worktree + worktrees, PRs, Fovea records | Inspect worktrees and PRs only, and report that sessions weren't checked |
| `session-close` | `claude rm` in background sessions; fallback in interactive sessions | None; uses fallback | Print the session ID and how to close or delete it |
| `phase-display` | Claude agent view and statusline | Session title prefix via `session_rename` | Fovea records still update |

### Subagent question routing (B3)

Subagents on Claude Code and OpenCode cannot prompt the user directly. When a subagent needs user input (including `local-review-cycle-manager` at `--confirm-commits` or a `DESIGN: unsound` stop), it ends its report with the full self-contained question and waits. The parent session asks the user via `AskUserQuestion` (Claude) or `question` (OpenCode), then resumes the subagent with the answer.

### M1a command matrix

| Commands | Required | Optional | M1a support |
|---|---|---|---|
| `/governor` | — | `session-list`, `phase-display` | Claude + OpenCode |
| `/pick`, `/remind` | — | `session-list` (`+ phase-display` where applicable) | Claude + OpenCode |
| `/groom` | — | `ask-user`, `session-launch` | Claude + OpenCode |
| `/start`, `/implement`, `/discuss`, `/talk` | — | `session-launch`, `plan-gate`, `phase-display` | Claude + OpenCode (B1, B2) |
| `/local-review-cycle` | `subagent`, `nested-subagent` | `parallel-subagents`, `ask-user`, `phase-display` | Claude + OpenCode (B3, B5) |
| `/open-pr` | — | `background-wait`, `session-launch`, `phase-display` | Claude + OpenCode |
| `/github-review-comments` | `subagent` (Automatic mode) | `ask-user`, `background-wait`, `phase-display` | Claude + OpenCode |
| `/merge`, `/sync` | — | — | Claude + OpenCode |
| `/finalize`, `/land` | — | `session-close`, `phase-display`, `ask-user` | Claude + OpenCode (B4, B8) |
| `/project-review`, `/project-review-apply` | `subagent`, `nested-subagent` | `parallel-subagents` | Claude-only in M1 |
| `/prompt-audit` | `subagent` | — | Claude-only in M1 (B6) |
| `/iterate` | — | — | Excluded from M1 (B7) |

## Consequences

- OpenCode model hints in Claude agent frontmatter (`sonnet`, `auto`, etc.) are ignored on OpenCode; OpenCode subagents inherit the configured OpenCode model and log the actual model (`opencode-local.md` §Independent review).
- Unless a CLI script or hook enforces a stop (such as `fovea merge` enforcing required checks), workflow stops and read-only subagent boundaries on OpenCode rest on the agent following written rules.

## Deferred

- Pre-launch memory guard (`adapters/host/memory.py`, `B14`): kept in M1b (`E10`); M1a skips native pre-launch memory guard (or falls back to dotfiles `mem-guard.sh` when on `PATH`).
- Codex and agy runtime verification in M1b (B9, B13) and full Codex command parity in M2 ([roadmap §M2][roadmap-m2]).

[i289]: https://github.com/IdahoEv/dotfiles/issues/289
[agents-feat]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-agents.md#missing-features
[agents-inv]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-agents.md#feature-inventory
[oc-local]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/workflow/adapters/opencode-local.md
[roadmap-m2]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/fovea-roadmap.md#milestone-2
