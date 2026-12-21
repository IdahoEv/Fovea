# Fovea roadmap

**Milestone 1 gets the basic features working for the owner:** one list of all agent work across agents, needs-you alerts, and the basic commands on more than one agent. Milestone 2 focuses on multi-agent and multi-host capability, including Codex parity and handoff; milestone 3 on attention focus; milestone 4 on other users, including a tmux view; and milestone 5 on agent performance and guarantees, including `fovea build`. Adding to or turning off a default prompt is deferred with no milestone number. [Prompts and agents](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-agents.md) has the M1 prompt design.

This page records when things get built. The linked docs define what they are. **Owner** in a source column means a decision made on 2026-11-29 while scoping [#289](https://github.com/IdahoEv/dotfiles/issues/289).

**Canonical copy:** this file. The dotfiles repo's `docs/fovea-roadmap.md` is a pointer here — edit this copy.

## Overview

### Milestone Summary

- Milestone 1: Most of the capabilities of IdahoEv/dotfiles, re-architected as Fovea features.
- Milestone 2: Multi-agent and multi-host capability. Handoff workstreams between agents, Herder views show agents from multiple hosts. Basic telemetry and telemetry analysis.
- Milestone 3: Improved attention-focus tooling. Agentic triage & prioritization of "needs you" sessions. Polished Herdr views.
- Milestone 4: Better support for other users. UI views expanded to include tmux, interactive installer, better installer language, hygenic respect for users' existing files.
- Milestone 5: Agent performance and stronger guarantees across agents.

### Scope rule

- M1, and M2 primarily serve the owner's needs. For other users, the only requirement is to avoid architectural choices that would make supporting them harder.
- Early priorities are multi-agent panels, needs-you alerts, multi-host panels and handoff.
- Basic command parity across agents comes before prompt overrides, adapter performance and equally strong guarantees on every agent.

## Milestone 1

M1 Acceptance Criteria:

- [ ] The [UI milestone](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#milestones) is done when the list works under herdr, with each agent's gaps named in the view or its docs.
- [ ] The [basic commands](#commands) run on Claude and OpenCode.
- [ ] Owner (Evan) verifies end-to-end workflow on one host, in both Claude and OpenCode, and switches to using Fovea instead of Dotfiles for working on Fovea itself.

M1 starts by testing [D11, D5 and D1](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#unresolved-dependencies): finding sessions, collecting across hosts and matching records to terminals. M1 acceptance is scoped to one host; the criteria above remain open until met. Two-host collection is already built, and its acceptance is in M2.

### Records and views

| Item | Source |
| --- | --- |
| Records and discovery for all four agents | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#milestones) |
| The Triage List and its first urgency order, including needs-you | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#urgency-and-status) |
| Terminal view, collector, and herdr panel with Detail and jump | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#milestones) |
| Attributes including the summary, templates with defaults matching today's, statuslines, and herdr footers where feasible | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#milestones), [templates](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-templates.md) |
| Filtering and grouping; slug rename, set summary, clear alert, clear stale | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#actions) |
| Show detail, jump, expand helpers; preview a template | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#actions) |
| Drop a workstream or worktree; dismiss a session | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#drop) |
| Readiness with GitHub refresh; stale and quota handling | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#merge-readiness) |
| `/finalize` and `/land` update records | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#finishing) |
| For a kept alert, Fovea shows the resume command | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#attention) |

### Commands

**The basic commands are required on Claude and OpenCode; Codex and agy run every basic command in M1 except `/project-review`, `/project-review-apply` and `/prompt-audit`** (owner). "Today" means dotfiles has the command or a wrapper for it; I haven't test-run them.

| Basic command | Works today on |
| --- | --- |
| `/governor`, `/start`, `/discuss`, `/pick`, `/open-pr`, `/finalize`, `/land`, `/merge`, `/local-review-cycle`, `/github-review-comments` | Claude, OpenCode, Codex, agy |
| `/groom`, `/sync` | Claude, OpenCode, Codex; new on agy |
| `/remind` | Claude, agy; new on OpenCode and Codex |
| `/talk`, `/implement`: fixed commands that run `/discuss` and `/start`, with no alias setting | New on Claude, OpenCode, Codex and agy |
| `/iterate` | None; [not built, design provisional](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-prompts.md#iterate-provisional) |

`/project-review`, `/project-review-apply` and `/prompt-audit` work on Claude today, so the parity rule below puts them in M1 on Claude. The first two can stay Claude-only in early milestones (owner).

**Parity rule** (owner): every command that works in dotfiles today on an agent should ideally be ported to that agent in Fovea's first implementation. A command and agent pair is left out of M1 only if it doesn't exist or work today. This covers commands Fovea ships; [retired and personal ones](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-prompts.md#inventory-and-classification) don't move.

### Prompts and agents

| Decision | Source |
| --- | --- |
| Prompts stay in Claude format, and other agents use adapters | Owner |
| A prompt change needs static checks plus testing on Claude and OpenCode, at least through M1 | Owner |
| A command stops when a required agent feature is missing; a missing optional feature raises a notice | Owner |
| Claude loads Fovea as a plugin straight from a clone named in `CLAUDE_CODE_PLUGIN_DIRS`; other agents get pointers and wrappers from a script that copies no prompt text ([delivery](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-agents.md#delivery)) | Owner |
| No same-name replacement: users customize through settings and amendments, a fork, or a command with a different name | Owner |
| The `cd` guard hook stays outside Fovea | [Code layout](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-code-layout.md#runtime-and-distribution) |
| `/tighten` stays in dotfiles | Owner, [code layout](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-code-layout.md#what-each-current-entry-point-becomes) |
| The owner's global `CLAUDE.md` / `AGENTS.md` style preferences keep working: Fovea doesn't stop agents reading them | Owner |
| File the `fovea build` ticket in Fovea along with the M1 tickets | Owner |

### Settings

| Item | Source |
| --- | --- |
| Layered `config.yaml` files with the keys in the [inventory](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-config.md#inventory), except those marked later, `prompts.<name>.enabled` and `aliases` | [Settings](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-config.md) |
| `config explain` and `config validate`; files are edited by hand or by an agent | [Settings](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-config.md#inspection) |
| Required reviews and conditions block `fovea merge`; none is required by default | [Settings](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-config.md#required-checks) |
| No environment overrides, and no runtime reading of dotfiles settings; you convert them once | [Settings](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-config.md#migration-from-current-settings) |
| Project review settings stay in a prose file | [Settings](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-config.md#later) |

### Telemetry

| Item | Source |
| --- | --- |
| Before Fovea is used for real work: record workstream creation, updates, stages and closing, session linking and unlinking, and destroyed sessions with transcript paths | [Telemetry](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/fovea/telemetry-design.md#status) |
| If cheap: record Fovea's own attention entries opening and closing | [Telemetry](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/fovea/telemetry-design.md#status) |
| The rest of M1 doesn't wait for the decision on outside telemetry tools | [Telemetry](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/fovea/telemetry-design.md#status) |

## Milestone 2

**M2 focuses on overall multi-agent capability: parity, handoffs and the like** (owner).

| Item | Source |
| --- | --- |
| Complete Codex and agy parity with Claude through adapters: `/iterate`, `/project-review`, `/project-review-apply`, `/prompt-audit` and the features [not yet verified](agent-feature-spike.md) on those agents | Owner |
| herdr header, early in M2, if herdr works out | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#milestones) |
| Multi-host: herdr views show agents from multiple hosts, with two-host acceptance | Owner, [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#milestones) |
| Basic telemetry and telemetry analysis: turns, usage, quota, review events and queries; some history may be unrecoverable | Owner, [telemetry](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/fovea/telemetry-design.md#status) |
| `/handoff` first, then takeover from a Fovea view | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#switch-the-lead-agent) |
| Faster finishing that checks for blockers and closes sessions | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#finishing) |
| Parking; editing title, tickets, settings or purpose; retitling and cleaning up sessions | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#actions) |
| One-step resume; starting ticket work, a talk or a governor from Fovea | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#actions) |

Until these exist, you start and switch agents with the basic commands or by asking an agent.

## Milestone 3

| Item | Source |
| --- | --- |
| Agentic triage and prioritization of needs-you sessions | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#milestones) |
| Polished herdr views | Owner |

## Milestone 4

| Item | Source |
| --- | --- |
| A tmux view of all sessions and workstreams on one host, grown from `agy-tmux`; earlier if herdr proves inadequate | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#milestones) |
| Packaging for other users, with an interactive installer and better installer language | Owner, [concept](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-concept.md#settings-and-code-boundaries) |
| Hygienic respect for users' existing files | Owner |
| Settings conflict warning script | [Prompts](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-prompts.md#respecting-a-users-existing-setup) |
| tmux view with feature parity to the Herdr view | Owner |

## Milestone 5

| Item | Source |
| --- | --- |
| **`fovea build`**: research prior art and tradeoffs, choose Claude-format or neutral source, then compile each in-use agent's prompts and hooks | Owner |
| With it: improve agent performance, reduce adapter overhead, and close gaps in enforcement and guarantees between agents | Owner |

## Deferred to later milestones

### Prompts and agents

| Item | Source |
| --- | --- |
| Amending a default prompt with `.append.md`, and turning one off with `prompts.<name>.enabled` ([design](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-prompts.md#what-a-user-must-be-able-to-do)) | Owner |
| Command hooks, including the low-priority `chezmoi` deploy after `/finalize` | Owner, [settings](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-config.md#later) |

### Settings

| Item | Source |
| --- | --- |
| Model and agent per role or reviewer; unattended review; background permission mode and memory guard settings | [Settings](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-config.md#later) |
| Custom steps, `/iterate` project keys and light review, reviewer retrieval budget | [Settings](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-config.md#later) |
| `config set`, environment overrides and an editor schema | [Settings](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-config.md#later) |
| Investigate how a repo file or branch can weaken safety settings or a required reviewer's prompt | [Settings](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-config.md#later) |
| Telemetry settings: classifier model and account, typing speed, retention, ticket-type mapping | [Settings](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-config.md#later) |

### Views, records and telemetry

| Item | Source |
| --- | --- |
| Replies from a view, notifications and PR history | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#milestones) |
| Custom readiness checks | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#merge-readiness) |
| Alerts on unusual values, saved usage history and reports | [Templates](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-templates.md#future-possibilities) |
| Telemetry reports and dashboards beyond M2's basic analysis | [Telemetry](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/fovea/telemetry-design.md#status) |
| Explicit dependencies between workstreams (left out of early milestones) | [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#the-triage-list) |
| Moving a workstream between hosts | [Concept](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-concept.md#switching-agents-and-hosts) |
| Cloud sessions (past M1) | Owner, [UI](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#parity) |

## Not approved or not planned

| Item | Source |
| --- | --- |
| Tracking the status of planned steps: unproven, not approved for building | [Concept](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-concept.md#unproven-tracking-step-status) |
| Display variations by host and screen width: possible, not planned | [Templates](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-templates.md#future-possibilities) |
| Importing old dotfiles telemetry into Fovea: no Fovea support; an optional dotfiles script may never be built | [Migration](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workflow-telemetry-migration.md) |

## No milestone yet

These are designed or named, but I found no milestone for them.

| Item | Source |
| --- | --- |
| `/prompt-audit` on agents where they don't work today | [Prompts](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-prompts.md#inventory-and-classification) |
| Which provider modules ship beyond those the settings keys name | [Prompts](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-prompts.md#mixed-files) |
| Workstream naming prompt, style section, agent-neutral AI disclosure, prompt-writing skill | [Prompts](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-prompts.md#fovea-needs-dotfiles-lacks) |

Neither the [code layout's build phases](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-code-layout.md#migration-order) nor the [older roadmap's phases](https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-roadmap.md#phases) are mapped to these milestones. The build phases give an order of work.
