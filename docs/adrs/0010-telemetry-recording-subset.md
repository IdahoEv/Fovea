# ADR-0010: M1 telemetry recording subset and record-destruction gate

- **Status:** Accepted (2026-12-14)
- **Milestone:** M1a
- **Map items:** §1 telemetry and migration rows, §6 M1a criterion 5, B8
- **Sources:** [#279][i279] / PR #285 ([telemetry design][telemetry], [telemetry migration][telemetry-mig]), [#274][i274] ([lifecycle §Before a record is destroyed][lifecycle-destroy]), [roadmap §Telemetry][roadmap-tel], B8
- **Related:** [0002](0002-code-layout-and-boundaries.md), [0003](0003-records-and-state-ownership.md), [0005](0005-running-check-exit-resume-and-attention.md), [0006](0006-settings-layers-and-required-checks.md)

## Decision

M1a implements recording only — no general analytics queries, reports, dashboards, SSH pulls, or legacy log imports — for a 10-event `schema_version: 0` subset (B8, E7: 7 lifecycle + 2 attention + `review.state`). `#280`'s requirement to append legacy v1 `events.jsonl` events is dropped. Two project-review events (`project_review.run`, `project_review.finding`) and `fovea project-review-report` were added later (12 events total).

### Storage, host identity, and common fields (B8)

| Item | Contract |
|---|---|
| **Event log** | `${FOVEA_STATE_DIR:-${XDG_STATE_HOME:-~/.local/state}/fovea}/telemetry/log/<YYYY-MM>.jsonl` (overridable via `telemetry.log_path` in `U`, `P`). Append-only, one JSON object per line under an exclusive writer lock. |
| **Host state** | `${FOVEA_STATE_DIR:-${XDG_STATE_HOME:-~/.local/state}/fovea}/telemetry/host.json`, persisting a random installation `host_id` (never the hostname) and the monotonic integer `seq` incremented under the writer lock. |
| **Pool** | `telemetry.pool` setting (default `"personal"`, layers `UP`), written to every event's `pool` field. |
| **Common fields** | `schema_version` (`0`), `event_id` (128-bit random), `type`, `time` (UTC ms), `logged_at`, `pool`, `host_id`, `seq`, `producer`, `producer_version`, `quality`, plus contextual `tool`, `session_id`, `workstream_id`, `repo`, `tickets`. |

### Event catalog (7 lifecycle + 2 attention + 1 review + 2 project review events)

| Event | Trigger in `lifecycle/` | Required event-specific fields |
|---|---|---|
| `workstream.created` | `lifecycle.workstream.create` (kickoff, talk promotion, request) | `origin` (`ticket`, `iterate`, `talk`, `request`), `slug`, `repo`, `branch`, `tickets` (with tracker descriptions) |
| `workstream.updated` | Description/title/slug/ticket edits | Same description fields with all current values |
| `workstream.stage` | `lifecycle.reviews.set_stage`, or `finish_stage` once the PR is merged | `stage` (`plan`, `wip`, `review`, `done`) |
| `workstream.closed` | `lifecycle.workstream.finish` or `drop`, before destroying record | `outcome` (`finished`, `dropped`), `stage`, `repo`, `slug`, `title`, `tickets`, `prs`, `pr_state` (`refreshed`, `stale`) (`+ drop_reason` when dropped) |
| `session.linked` | Join workstream or change `role` | `role` (`lead`, `helper`), `reason` (`created`, `declared`, `promoted`, `takeover`, `lead_check`, `resume`, `fork`, `clear`, `subagent`, `handoff`) |
| `session.unlinked` | Leave workstream | `reason` (`purpose`, `finished`, `dropped`, `gone`) |
| `session.destroyed` | Final log before deleting session record | `tool`, `native_id`, and `transcript_path` (full path, never truncated) **or** `transcript_gap: "unsupported"` (B8); plus `workstream_id` and `tickets` if linked |
| `attention.opened` | `lifecycle.attention.raise_entry` | `wait_id`, `scope` (`session`, `workstream`), `cause` |
| `attention.closed` | `lifecycle.attention.clear` | `wait_id`, `cleared_by`, `resolution` |
| `review.state` | `lifecycle.reviews` (`start`, `accept`, `reset`, round/cycle summary, E7) | `source`, `change` (`planned`, `round_started`, `round_ended`, `accepted`, `reset`, `removed`, `summary`); except on `summary`, `status` (`planned`, `running`, `accepted`, `removed`) and `round`; optional `reviewer`, `head_sha`, `fixed`, `dismissed`, `deferred`, `findings_count` |
| `project_review.run` | `fovea project-review-record` (called by `project-review-procedure`) | `run_id`, `outcome` (`completed`, `skipped`, `aborted`); optional `default_branch`, `head_sha`, `window_days`, `tracker_status`, `lenses_run`, `lenses_skipped`, `findings_count`, `closures_count` |
| `project_review.finding` | `fovea project-review-record` (one event per contributing lens per finding) | `run_id`, `lens`, `severity` (`P0`–`P3`), `status` (`NEW`, `KNOWN`, `ALREADY TICKETED`), `finding_key` (SHA-1 hash, no raw title/body/path); optional `recurring` |

`fovea project-review-report [--repo] [--since YYYY-MM-DD] [--format table|json]` aggregates `project_review.run` and `project_review.finding` from completed runs by lens (runs, lens-attributed findings, findings/run, severity and status counts).

### Record-destruction gate and transcript fallback (B8)

- **Required writes:** `session.destroyed` and `workstream.closed` must succeed before `record/write.py:destroy` deletes the corresponding record. If a required telemetry write fails while `telemetry.enabled: true`, the record is **kept** so a retry can log and destroy it. When `telemetry.enabled: false`, destruction proceeds immediately.
- **No final-usage gate in M1:** attempting final token-usage capture before record destruction is deferred (`#279`).
- **Missing transcript path (B8, B9):** `agy` `SessionStart` supplies `transcriptPath` (`~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript_full.jsonl`) on both `1.5.18` and `1.5.29`, so hooked `agy` sessions record `transcript_path`. On agents or sessions without a hook-supplied or discoverable transcript path in M1 (such as OpenCode or unhooked `agy` sessions), `session.destroyed` emits `transcript_gap: "unsupported"` so destruction succeeds cleanly.

### Privacy exclusions and allowlist caps

The writer validates each event against its type allowlist, never stores prompts, responses, code, diffs, commands, credentials, emails, hostnames, or absolute paths other than `transcript_path`, and caps allowed free text (`attention.request` and `drop_reason` ≤ 200 chars; `attention.effort` ≤ 40; `workstream.title` ≤ 120; tracker `type`, `labels`, `workstream_type`, `estimate` ≤ 100).

## Consequences

- Every destroyed session and closed workstream is permanently recorded with its tickets and transcript pointer (or explicit gap reason) from day one of Fovea use.
- Recording `review.state` in M1a (E7) allows PR body generation (`ui/documents.py`) to read review round and summary events (`fixed`, `dismissed`, `deferred`, `findings_count`) from the telemetry log alongside `<worktree>/.workstream.json` (`reviews[]`) and `review-report.json` (`<state-root>/worktrees/<hash>/` per B9).

## Deferred

- All other `#279` events (`session.started`, `session.updated`, `session.ended`, `turn.*`, `span.completed`, `usage.snapshot`, `quota.sample`, `review.launch`, `review.finding`, `pr.state`, `command.completed`, `prompt.labeled`, `host.profile`, `gap.recorded`, `away.declared`).
- Usage-extractor trial (`agentsview` vs `ccusage` vs native parsers), SSH log pulling, SQLite index, batch prompt classifier, and telemetry reports/dashboards.
- Old dotfiles telemetry import: not planned ([`workflow-telemetry-migration.md`][telemetry-mig]).

[i274]: https://github.com/IdahoEv/dotfiles/issues/274
[i279]: https://github.com/IdahoEv/dotfiles/issues/279
[telemetry]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/fovea/telemetry-design.md
[telemetry-mig]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workflow-telemetry-migration.md
[lifecycle-destroy]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-lifecycle.md#before-a-record-is-destroyed
[roadmap-tel]: ../fovea-roadmap.md#telemetry
