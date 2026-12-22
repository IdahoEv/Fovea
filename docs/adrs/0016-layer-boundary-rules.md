# ADR-0016: Layer boundary rules and their purpose

- **Status:** Accepted (2026-12-22)
- **Milestone:** M1b
- **Related:** [0002](0002-code-layout-and-boundaries.md), [0003](0003-records-and-state-ownership.md)

## Decision

Enforced by `[[tool.importlinter.contracts]]` in `pyproject.toml` and `tests/test_boundaries.py` (AST check). Each rule needs a reason below; a rule with no reason is a candidate for removal.

`lifecycle` may import `ui` (the former ban had no recorded rationale and blocked #186). Everything else is unchanged.

## What each layer may import

| Layer | May import | Must not import | Purpose |
|---|---|---|---|
| `contracts` | stdlib | everything else | Shared dataclasses; a leaf so any layer can use it without cycles. |
| `record` | stdlib, `record` | everything else | Persistence format stays independent of behavior; `record/paths.py` is pure stdlib so the hook can register projects without `git`. |
| `record.write` | importable only from `lifecycle`, `record` | all other layers | One write path: every state change goes through a lifecycle use case that validates and emits telemetry. Commands and hooks reach it only indirectly. |
| `settings` | `contracts`, `settings` | the rest | Config resolution has no side effects and no knowledge of records or agents. |
| `telemetry` | `contracts`, `telemetry` | the rest | Leaf sink; nothing can fail because logging pulled in other layers. |
| `lifecycle` | `contracts`, `record`, `settings`, `telemetry`, `ui` | `adapters`, `install`, `commands`, `cli`, `hook` | State transitions with no external effects (no agent, git, forge or terminal calls), so they are testable with files alone and shared by the CLI, the hook and launch. |
| `ui` | `contracts`, `settings`, `record.query` | `record.write`, `lifecycle`, `adapters`, `telemetry`, `install`, `commands`, `cli`, `hook` | Read-only rendering from records: a display change cannot mutate state. Names and tags are pure functions of a record. |
| `install` | `contracts`, `settings` | the rest | Pointer-script delivery stays independent of runtime state. |
| `adapters` | `contracts`, `settings`, `telemetry` (sinks only; ADR-0002 bars emitting), `adapters.exec` | `record`, `lifecycle`, `install`, `commands`, `cli`, `hook`; other adapter domains | Adapters wrap one external tool, take and return `contracts` dataclasses, and never see record types; swapping or faking one cannot touch state. |
| `commands` | all layers except direct `record.write` | `record.write` | The only composition layer: wires adapters to lifecycle, ui and settings. |
| `cli` | `commands` | all other layers | Argument dispatch only. |
| `hook` | `lifecycle`, `settings`, `telemetry`, `contracts`, `adapters.agent` | direct `record`, `ui`, `install`, `commands`, `cli`, slow adapters (tracker, forge, worktree, launcher, host, ui) | Keeps `fovea-hook` under its 100 ms p50 budget: no `git`, network or UI imports on the hot path. Indirect imports through `lifecycle` are allowed. |

## Why the `lifecycle → ui` ban is gone

`ui/names.py` and `ui/tags.py` import only `contracts` and `settings`; `ui` forbids `lifecycle`, so no cycle forms. The hook needs the rendered session name (#186) and may only reach it through `lifecycle`.

## Open question

Whether `hook` should still forbid direct `ui` and `record` imports depends on measured hook latency, not on layering; revisit if the hot-path test shows headroom.
