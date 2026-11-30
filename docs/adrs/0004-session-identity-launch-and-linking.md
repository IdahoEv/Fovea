# ADR-0004: Session identity, launch, linking, and takeover

- **Status:** Proposed (draft, 2026-11-29)
- **Milestone:** M1a
- **Map items:** §1 lifecycle rows, §4 (`/start`, `/discuss`), §5 scenario 1, B1, B2, B4
- **Sources:** [#274][i274]+[#275][i275] / PR #278 ([lifecycle][lifecycle]), [#280][i280] / PR #286, [#281][i281] / PR #287 ([UI §Identity][ui-id]), B1, B2, B4
- **Related:** [0002](0002-code-layout-and-boundaries.md), [0003](0003-records-and-state-ownership.md), [0005](0005-running-check-exit-resume-and-attention.md), [0008](0008-prompt-delivery-and-composition.md)

## Decision

A session gets a `workstream_id` and `role` only from an explicit Fovea launch or command, a user instruction, or carry-over across resume, compact, `/clear`, or fork. **A session's `cwd` never links it (B2).**

### Record creation and linking at launch (B1, B2)

`#274`'s ban on launcher record creation and `#280`'s `cwd`-linking walkthrough (steps 3–5) are superseded:

| Launch path | What happens |
|---|---|
| Launcher knows or assigns `native_id` at launch | The launching command (`/start`, `/discuss`, `fovea takeover`) calls `lifecycle.session.start` immediately and writes `<state-root>/sessions/<tool>-<native_id>.json` with the declared `workstream_id` (none for `/discuss`), `role` (`lead` for `/start` and `takeover`), and `purpose` (`purpose_source: "launcher"`). |
| Launcher lacks `native_id` at launch | The launching command writes a one-shot pending-launch file in `<worktree>/.git/` holding `tool`, `workstream_id`, `role`, `purpose`, and `purpose_source: "launcher"`. The first `SessionStart` hook (`fovea-hook`) or `fovea prompt <command>` in that worktree for that `tool` atomically consumes the file and creates the linked session record. |
| Hand-started session in any directory (including a worktree) | When no pending-launch file applies, its start hook or first `fovea prompt` creates an unlinked record (`workstream_id` and `role` unset). It stays standalone until told otherwise. |

### Transitions after start

| Event | Record effect |
|---|---|
| Resume | Reopens the existing `<tool>-<native_id>` record (`state: open`). If another session took `lead` while it was ended, its `role` is now `helper`; the resume hook or next `fovea prompt` tells the agent so (B4). |
| Compact | Updates the same record. |
| `/clear` with new ID | Marks old record `ended` (`end_reason: clear`); creates new record with `previous_id` set to old `id`. Linked sessions carry over `workstream_id` and `purpose` (`lead` becomes `list`-consistent: new record takes `lead`, old becomes `helper`); unlinked sessions carry over `purpose` only for `talk` or `governor`. |
| Fork | Original unchanged; fork gets a new record (`role: helper` if linked). |
| Talk promotion | Creates worktree and workstream record; updates the existing talk session record in place with `workstream_id`, `role: lead`, `purpose: implement`. |
| Set purpose to `talk` or `governor` | Removes `workstream_id` and `role` (logs `session.unlinked`). An agent's guessed purpose never changes a link. |

### Lead check and takeover (B2)

Starting a session never runs `lifecycle.lead.check` (B2). The lead check runs only when a user or command asks a session to resume work in a workstream, or when a governor checks workstreams:

| Lead state found | Session asked to resume | Governor |
|---|---|---|
| `ended` or confirmed not running ([0005](0005-running-check-exit-resume-and-attention.md)) | Takes `lead` and tells user | Launches new `lead` and tells user |
| `running` | Leaves it untouched | Leaves it untouched |
| No lead record (including converted legacy records) or `"can't tell"` | Asks: `"I can't find a lead session for this worktree. Shall I take that role?"` (unattended stops) | Asks: `"I can't find a lead session for this worktree. Shall I start a new one for you?"` |

**Takeover (`fovea takeover`):** replaces the lead on explicit request (after warning if the old lead is `running` or `"can't tell"`). It marks the old lead `state: ended`, `end_reason: replaced` and clears its earlier attention entries while keeping `role: lead` on the old record so a failed launch stays findable; launches the new session with the record, ticket, code, and old `transcript_path`; and once the new session record is created, `lifecycle.lead.assign_role` makes the new session `lead` and demotes the old record to `helper`.

## Consequences

- Two simultaneous sessions in the same worktree (e.g., a launched `lead` and an ad-hoc terminal or `helper`) never collide on `role: lead`: the ad-hoc terminal does not auto-link by `cwd`, and the pending-launch file is consumed once by the launched session.
- **Open gap for Evan ([E1](README.md#needs-a-decision), [E2](README.md#needs-a-decision)):**
  - When a session runs `fovea prompt <command>` or another `fovea` CLI subcommand from its shell tool without a hook payload on stdin, `fovea` must resolve the calling session's `(tool, native_id)` (e.g., via agent env var, `opencode run` JSON output at launch, or `opencode session list --format json` in the worktree).
  - The exact filename, schema, and stale/concurrency rules for the pending-launch file in `<worktree>/.git/` need a small specification before coding.

## Deferred

- `/handoff <agent>` (cooperative handoff with a written summary before quota exhaustion) is M2 ([roadmap §M2][roadmap-m2]).
- Cross-host takeover and remote session launch wait on M1b (`D5`, B9, B10).

[i274]: https://github.com/IdahoEv/dotfiles/issues/274
[i275]: https://github.com/IdahoEv/dotfiles/issues/275
[i280]: https://github.com/IdahoEv/dotfiles/issues/280
[i281]: https://github.com/IdahoEv/dotfiles/issues/281
[lifecycle]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-lifecycle.md
[ui-id]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#identity
[roadmap-m2]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/fovea-roadmap.md#milestone-2
