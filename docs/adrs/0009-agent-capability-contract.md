# ADR-0009: Agent capability contract, fallbacks, and subagent question routing

- **Status:** Accepted (2026-12-14)
- **Milestone:** M1a
- **Map items:** §1 agents row, §4 command support table, §6 M1a criterion 4, B1–B5, B7, B9, B13, B14, E10
- **Sources:** [#289][i289] / PR #293 ([agents §Missing features][agents-feat], [agents §Feature inventory][agents-inv]), [`opencode-local.md`][oc-local], B1–B5, B7, B9, B13, B14
- **Related:** [0001](0001-m1-scope-and-decision-sources.md), [0004](0004-session-identity-launch-and-linking.md), [0005](0005-running-check-exit-resume-and-attention.md), [0007](0007-prompt-ownership.md), [0008](0008-prompt-delivery-and-composition.md)

## Decision

`assets/data/commands.yaml` declares the target `agents`, `required` features, and `optional` features for every command.

- **Agent not listed:** `fovea install` writes no wrapper for that agent.
- **Required feature missing:** `fovea prompt <command>` (step 1) stops immediately and names the missing feature. It never runs subagent work inline as a fallback.
- **Optional feature missing:** `fovea prompt <command>` prints a notice, the command uses the feature's fallback below, and execution continues.

### Feature implementations and fallbacks on Claude Code and OpenCode

| Feature | Claude Code (`2.1.332`) | OpenCode (`2.3.2` / `2.4.2`) | Fallback when optional & missing |
|---|---|---|---|
| `subagent` | `fovea:<name>` plugin agent with fresh context | `general` subagent (1-level) or `workflow-manager` custom agent (2-level), reading the clone's agent/skill files and `backends/opencode.md` | **None** (required for review and Automatic repair; command stops) |
| `nested-subagent` | 3 levels supported by default | Requires `experimental.subagent_depth >= 2` and `workflow-manager` configured by `fovea install` | **None** (stops if OpenCode delegation setup is absent) |
| `parallel-subagents` | Parallel launches (up to 20) | Background subagent launches in batches | Run one subagent at a time |
| `ask-user` | `AskUserQuestion` in main session | `question` tool in main session | Print full self-contained question and end turn; never assume approval |
| `background-wait` | Background `github-review-poll.sh` | Unverified (`U`); uses fallback when unavailable | Print notice that the user must rerun `/github-review-comments` |
| `session-launch` | `adapters/launcher/claude.py` (`claude --bg`; interactive `claude` in a herdr tab or herdr-core terminal when launched by default from a herdr terminal) | `adapters/launcher/opencode.py` builds the TUI or `opencode run` command under a Fovea-chosen ID; `adapters/launcher/codex.py` (`codex --no-daemon`) and `adapters/launcher/agy.py` (`agy --prompt-interactive`) launch interactively in a herdr tab (`herdr-app do tab.new`), a herdr-core terminal (`hc run --bg`) when no app window is open, or a macOS Terminal.app tab; OpenCode uses the same two herdr targets; `adapters/launcher/display.py` owns the display target ([0004](0004-session-identity-launch-and-linking.md)); `lifecycle.session.prepare_launch` writes `fovea-pending-launch.json` (`<state-root>/worktrees/<hash>/` per B9) before the target opens and step 1 of `<kickoff>` runs `fovea prompt kickoff` | Print worktree and kickoff paths |
| `plan-gate` | `--permission-mode plan` at launch | None; uses fallback | Ask for plan approval via blocking `question` with a notice that the gate rests on written rules |
| `session-list` | `claude agents --json` + worktrees, PRs, Fovea records | `opencode session list --format json` per worktree + worktrees, PRs, Fovea records | Inspect worktrees and PRs only, and report that sessions weren't checked |
| `session-close` | `claude rm` in background sessions; fallback in interactive sessions | None; uses fallback | Print the session ID and how to close or delete it (`opencode session delete <native_id>` / `fovea dismiss <id>`) |
| `phase-display` | Claude agent view and statusline; `fovea-hook` returns the current templated name as `sessionTitle` on `UserPromptSubmit` and `Stop`, so `--bg` and interactive sessions update at the next turn boundary, not mid-turn, and a manual `/rename` is overwritten at that boundary; the herdr panel and footer render from records at read time, and herdr terminals show the Claude session name, so they follow on the same schedule | Session title prefix via `session_rename` | Fovea records still update |

### Subagent question routing (B3)

Subagents on Claude Code and OpenCode cannot prompt the user directly. When a subagent needs user input (including `local-review-cycle-manager` when `Confirm commits: yes` or at a `DESIGN: unsound` stop), it ends its report with the full self-contained question and waits. The parent session runs `fovea phase --attn --cause question --request "<the question>" --session <parent-id>`, asks the user via `AskUserQuestion` (Claude) or `question` (OpenCode), clears `[!]` via `fovea phase --ok --session <parent-id>`, and resumes the subagent with the answer.

### M1 command matrix (`commands.yaml` targeting across M1a and M1b)

| Commands | Required | Optional | M1a `agents` | M1b additional `agents` ([roadmap §Commands][roadmap-cmd], B13) |
|---|---|---|---|---|
| `/governor`, `/pick` | — | `session-list` (`+ phase-display` on `/governor`) | `claude`, `opencode` | `codex`, `agy` |
| `/remind` | — | `session-list` | `claude`, `opencode` | `codex`, `agy` |
| `/groom` | — | `ask-user`, `session-launch` | `claude`, `opencode` | `codex`, `agy` |
| `/start`, `/discuss` | — | `session-launch`, `plan-gate`, `phase-display` | `claude`, `opencode` (B1, B2) | `codex`, `agy` |
| `/implement`, `/talk` | — | `session-launch`, `plan-gate`, `phase-display` | `claude`, `opencode` (fixed skills) | `codex`, `agy` |
| `/local-review-cycle` | `subagent`, `nested-subagent` | `parallel-subagents`, `ask-user`, `phase-display` | `claude`, `opencode` (B3, B5) | `codex`, `agy` |
| `/open-pr` | — | `background-wait`, `session-launch`, `phase-display` | `claude`, `opencode` | `codex`, `agy` |
| `/github-review-comments` | `subagent` (Automatic mode) | `ask-user`, `background-wait`, `phase-display` | `claude`, `opencode` | `codex`, `agy` |
| `/handoff` | — | `session-launch` | `claude`, `opencode` | `codex`, `agy` |
| `/merge` | — | — | `claude`, `opencode` | `codex`, `agy` |
| `/sync` | — | — | `claude`, `opencode` | `codex`, `agy` |
| `/finalize`, `/land` | — | `session-close`, `phase-display`, `ask-user` | `claude`, `opencode` (B4, B8) | `codex`, `agy` |
| `/project-review`, `/project-review-apply` | `subagent`, `nested-subagent` | `parallel-subagents` | `claude` (Claude-only in M1) | — |
| `/prompt-audit` | `subagent` | — | `claude` (Claude-only in M1, B6) | — |
| `/iterate` | — | — | Excluded from M1 (B7) | Excluded from M1 (B7) |

Remaining gaps: the three Claude-only commands stay so by the roadmap (M2). Codex and agy now have verified `session-launch` (herdr tab or macOS Terminal.app tab; `assets/data/features.yaml`); they still lack verified `ask-user`, `session-list`, `plan-gate`, `session-close` and `phase-display`, so those commands use their fallbacks; Codex also lacks `background-wait`. `fovea install` grants agy `command(fovea <subcommand>)` for routine subcommands while excluding `fovea merge` so merges still prompt. When `fovea jump` cannot switch to a Codex session, it reports whether Codex ran in shared daemon mode or had no herdr terminal recorded (for example in an editor). Evidence: `docs/agent-feature-spike.md`. A daemon-mode session has no `HC_TERMINAL_ID`, and its thread lock is held by the daemon, so its terminal is found by Codex's `thread-id` terminal-title item, which `fovea install` adds to `tui.terminal_title` (verified on a 0.172.0 TUI with a 0.180.0 daemon: the title shows 29 characters of the ID and follows `/new` and `/resume`). A title naming another thread overrides every other claim on that terminal.

## Consequences

- OpenCode model hints in Claude agent frontmatter (`sonnet`, `auto`, etc.) are ignored on OpenCode; OpenCode subagents inherit the configured OpenCode model and log the actual model (`opencode-local.md` §Independent review).
- Unless a CLI script or hook enforces a stop (such as `fovea prompt <command>` enforcing `commands.yaml` required features or `fovea merge` enforcing required checks), workflow stops and read-only subagent boundaries on OpenCode rest on the agent following written rules.

## Deferred

- Native pre-launch memory guard (`adapters/host/memory.py`, `B14`, `E10`): built in M1b with hard-coded M1 thresholds and `opencode` added to default `mem_agent_names` (`claude,agy,codex,opencode`), attributing per-session `{memory}` where a distinct client/child process tree exists and showing `NA` when shared-server RSS cannot be split. During M1a, `fovea start` and `fovea discuss` call `mem-guard.sh` via `adapters/exec.py` when present on `PATH` (preserving exit-3 block parity fixtures and `--force`/`MEM_GUARD_OVERRIDE` handling) until `adapters/host/memory.py` replaces it in M1b.
- Codex (15 M1 commands in `${CODEX_HOME:-~/.codex}/skills/<name>/SKILL.md`, B13) and agy (15 M1 commands in `~/.gemini/config/skills/`) wrapper installation, sandbox allowlisting + bypass retry (`EPERM`/`EROFS` in `backends/codex.md`; `EPERM`/`EROFS`/`ENOENT` in `backends/agy.md`; B9), and runtime verification in M1b; the review commands run on both agents because `subagent`, `nested-subagent` and `parallel-subagents` were verified in real runs (`docs/agent-feature-spike.md`); `/project-review`, `/project-review-apply` and `/prompt-audit` stay Claude-only, with `/iterate` and any unverified features (`ask-user`, `session-list`, `session-launch`, `plan-gate`, `session-close`, `phase-display`, and `background-wait` on Codex) in M2 ([roadmap §M2][roadmap-m2]). M1b `herdr` runtime rules verified by B9: launch Codex inside `hc` with `--no-daemon` (daemon mode runs hooks/tools outside `hc` and shares the daemon's lock PID); `hc` CLI is blocked inside both Codex and `agy` sandboxes so `hc label` belongs strictly to unsandboxed launcher, `SessionStart` hook, or collector code; `codex 0.177.3` surfaces startup folder-trust dialogs in child `records["startup/trust"]` while root `status` is `null`.

[i289]: https://github.com/IdahoEv/dotfiles/issues/289
[agents-feat]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-agents.md#missing-features
[agents-inv]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-agents.md#feature-inventory
[oc-local]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/workflow/adapters/opencode-local.md
[roadmap-cmd]: ../fovea-roadmap.md#commands
[roadmap-m2]: ../fovea-roadmap.md#milestone-2
