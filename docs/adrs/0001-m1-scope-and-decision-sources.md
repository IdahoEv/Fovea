# ADR-0001: M1 scope split and decision sources

- **Status:** Proposed (draft, 2026-11-29)
- **Milestone:** M1a
- **Map items:** §1 precedence, §4, §6, B7
- **Sources:** [roadmap §Milestone 1][roadmap-m1], [roadmap §Commands][roadmap-cmd], [UI §Milestones][ui-ms], [#289][i289]
- **Related:** all ADRs in this set; [index](README.md)

## Decision

Milestone 1 ships in two slices.

| Slice | Scope | Exit criteria |
|---|---|---|
| **M1a** | Claude Code and OpenCode on one host: records and lifecycle, single-host `fovea list` / `fovea show`, settings, prompt delivery, the 15 basic commands at parity, telemetry recording subset | Below |
| **M1b** | Codex and agy, two hosts, Triage List and its views, collector and herdr panel, statuslines and templates, merge-readiness refresh, memory guard | `B10`–`B15` decided; `B9` target design gated on M1b opener spike ([index](README.md#m1b-decisions-b9b15)) |

**M1a exit criteria** (decision map §6):

| # | Criterion | ADR |
|---|---|---|
| 1 | `import-linter` passes for all eight layers plus the write guard; `fovea config validate` and `fovea config explain [--checks]` pass over five-layer fixtures, including `telemetry.pool`, the base-branch rule and the weakened-check warning | [0002](0002-code-layout-and-boundaries.md), [0006](0006-settings-layers-and-required-checks.md) |
| 2 | Session, workstream and open-workstream index records pass v0 validation, launcher and pending-launch creation, and atomic lock tests; single-host `fovea list` and `fovea show <id>` render agent, ticket/workstream, stage/tags, latest activity, and attention from local records (E8); converting a legacy `.workstream.json` leaves the five dotfiles readers passing | [0003](0003-records-and-state-ownership.md), [0004](0004-session-identity-launch-and-linking.md), [0005](0005-running-check-exit-resume-and-attention.md) |
| 3 | `claude plugin validate` and CI static checks pass; Claude loads Fovea through `CLAUDE_CODE_PLUGIN_DIRS`; `fovea install` writes OpenCode wrappers and delegation config without overwriting; `fovea prompt <command>` prints its full output | [0007](0007-prompt-ownership.md), [0008](0008-prompt-delivery-and-composition.md) |
| 4 | The 15 basic commands pass parity fixtures and one manual end-to-end run on each agent | [0009](0009-agent-capability-contract.md) |
| 5 | The telemetry log records the M1 event subset under lock; a simulated write failure blocks record destruction | [0010](0010-telemetry-recording-subset.md) |

**Basic commands (15):** `/governor`, `/pick`, `/groom`, `/start`, `/implement`, `/discuss`, `/talk`, `/local-review-cycle`, `/open-pr`, `/github-review-comments`, `/sync`, `/merge`, `/finalize`, `/land`, `/remind`.

**Parity rule** (owner, [roadmap][roadmap-cmd]): a command and agent pair is ported if it works in dotfiles today. `/project-review`, `/project-review-apply` and `/prompt-audit` therefore ship Claude-only in M1. `/iterate` is excluded from M1 exit criteria until its design ticket and its `#later` settings keys land (B7).

**Agent versions verified against:** Claude Code 2.1.332; OpenCode 2.3.2 (macOS, #289 checks) and 2.4.2 (Linux, herdr reruns).

**Source precedence**, applied throughout this set:

1. B1–B8 resolutions (2026-11-29) amend the passages they cite.
2. `fovea-roadmap.md` and `workstream-agents.md` (#289, PR #293) outrank #282 (PR #292), #280 (PR #286) and #288 (PR #291).
3. `workstream-concept.md` and #274–#282 outrank `workstream-roadmap.md` and older spikes, which are historical.
4. Anything precedence does not settle is flagged in the [index](README.md#flags-for-evan), not decided here.

## Consequences

- During M1a, work on the local host is visible through on-demand single-host `fovea list` and `fovea show <id>` (reading local `<state-root>/{sessions,open}/` and `<worktree>/.workstream.json`, E8) plus each agent's own UI (names, Claude agent view, OpenCode titles). Cross-host collection/cache, GitHub refresh, unlinked worktree scans (`○`), and the `herdr-app` panel remain in M1b (`B9`–`B12`).
- The roadmap and UI doc start M1 with the D11/D5/D1 discovery spike; this split runs M1a immediately and places the D11/D5/D1 spike at the start of M1b (E12).
- Codex and agy keep running the dotfiles workflow through their existing dotfiles wrappers during M1a. Fovea wrappers for them are M1b work (B13).

## Deferred

Everything the roadmap places in [M2, M3 or later][roadmap-def]: Codex parity and `/handoff` (M2), tmux view (M3), `fovea build`, prompt amendments, command hooks, cloud sessions, packaging for other users.

[roadmap-m1]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/fovea-roadmap.md#milestone-1
[roadmap-cmd]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/fovea-roadmap.md#commands
[roadmap-def]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/fovea-roadmap.md#deferred-to-later-milestones
[ui-ms]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#milestones
[i289]: https://github.com/IdahoEv/dotfiles/issues/289
