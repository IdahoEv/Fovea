# Project review settings

Inputs for the periodic, whole-project review (`/project-review`), not for PR review. Lenses read this file; keep project facts here, not in lens agents. A value still in `<...>` form counts as unset.

## Plans
Where the project is going, for the plan and docs lenses. Any file names; the tracker's open milestones and epics are read without listing them here.
- `<path>` — <what it plans>

## Review state
Paths the apply step may edit. Omit a line to make that item report-only.
- backlog: `<path>`
- archive: `<path>`
- pending-actions: `<path>`

## Cadence
- Window: 7
- Activity globs: `<glob>`, `<glob>`

## Scope
Subsystem → paths, for the architecture lens.
- <subsystem>: `<path>`, `<path>`

## Invariants
Each probe is a deterministic command with its expected result.
- <invariant>: `<command>` → <expected result>

Conventions docs:
- `<path>` — <what it governs>

## Lenses
Skip: <lens-name>, <lens-name>

## Actions
What `/project-review-apply` does with the report. Omit this section for report-only.
- file-tickets: off
<!-- off | <severity> <status>: file tickets for findings at that severity or higher (P0-P3); status NEW or ANY. e.g. `P1 NEW` -->
- ticket-labels: `<label>`, `<label>`
- queue-ticket-closures: off
<!-- on: queue triage closures and redefinitions in § Review state pending-actions; tickets are never closed or edited -->
- doc-pr: off
<!-- on: one PR updating the § Review state docs -->

## Delivery
inline
<!-- inline | file:<path> | email:<address> -->
- fallback: inline
<!-- used when email has no mail connector: inline | file:<path> -->
