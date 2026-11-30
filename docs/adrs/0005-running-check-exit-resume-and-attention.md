# ADR-0005: Running check, exit, resume, and attention lifecycle

- **Status:** Proposed (draft, 2026-11-29)
- **Milestone:** M1a
- **Map items:** §1 lifecycle and schema attention rows, §5 scenarios 2–3, B4, B8
- **Sources:** [#274][i274]+[#275][i275] / PR #278 ([lifecycle §End and destroy][lifecycle-end], [schema §Attention][schema-attn]), [#279][i279] / PR #285, [#281][i281] / PR #287 ([UI §Attention][ui-attn]), B4, B8
- **Related:** [0003](0003-records-and-state-ownership.md), [0004](0004-session-identity-launch-and-linking.md), [0008](0008-prompt-delivery-and-composition.md), [0010](0010-telemetry-recording-subset.md)

## Decision

Nothing in Fovea depends on a `SessionEnd` hook firing. Running state is never stored; it is checked on demand from same-host evidence, never from record age.

### Running and removal check in M1a (B4)

| Agent | Hooks wired in M1a | Running & removal check (`adapters/agent/<tool>.py`) |
|---|---|---|
| **Claude Code** | `SessionStart` (`startup`, `resume`, `compact`, `clear`, `fork`), `SessionEnd`, `PermissionRequest`, `Notification`, `UserPromptSubmit`, `Stop` | Per-process session files + PID/start-time check (`process: {pid, started_at}`) and `claude agents --json`. |
| **OpenCode** | None in M1a (relies on launcher + `fovea prompt`) | `opencode session list --format json` in the worktree (plus herdr terminal state when running under `hc`) (B4, E3): absent from list = `removed` (`not running`); present in list = `running` if it is the current `--session` caller or `working`/`blocked` in herdr, else `"can't tell"` for lead check / `jump` (and destroyed on `/finalize` unless it is the caller or active in herdr). |

### Step-1 `fovea prompt <command>` reconciliation (B4)

Because OpenCode has no `SessionEnd` or `Resume` hook and question dialogs on any agent can omit `UserPromptSubmit`, `fovea prompt <command>` (step 1 of every command) resolves the calling session via the [0004](0004-session-identity-launch-and-linking.md) cascade, prints `session_id: <tool>-<native_id>` (E1), and performs three session reconciliations:

1. **Reopen on resume:** if the session record is `state: ended`, sets `state: open` and clears `end_reason`.
2. **Role sync:** prints the session's current `role` (`lead` or `helper`), explicitly warning a former `lead` if takeover demoted it to `helper` while inactive.
3. **Clear stale `[!]`:** clears any open `session.attention[]` entry on that session (`cleared_at` set, `attention.closed` logged), healing alerts left behind when an agent or dialog omitted `fovea phase --ok`.

### End and destroy rules

| Case | Rule |
|---|---|
| Linked session exits or is removed | Marked `state: ended` (if seen). Record stays until workstream `/finalize` or `drop`. |
| Linked session still running (or `"can't tell"`) during `/finalize` or `drop` | Logs `session.unlinked`, removes `workstream_id` and `role`, and leaves the record to follow the unlinked rule. |
| Unlinked session | Destroyed (after logging `session.destroyed`) once removed from the agent's list, or once `ended` / confirmed not running where removal isn't detected — **unless** it has an uncleared attention entry. |
| Any session with an uncleared attention entry | Never destroyed for having ended or stopped running; kept until the alert is cleared, or the session is removed or dismissed. |

### Attention (`[!]`) ownership and clearing

| Kind | Where stored | Raised by | Cleared when |
|---|---|---|---|
| **Session alert** (`question`, `permission`, `plan-approval`, `design-gate`) | `session.attention[]` (`wait_id`, `cause`, `request`, `since`, `cleared_at`) | `fovea phase --attn`; Claude `PermissionRequest` / `Notification` hooks | Reply to **that** session (`UserPromptSubmit`, `fovea phase --ok`, or next `fovea prompt`); user exit (`end_reason: exit`), `/clear`, or removal; lead replacement by takeover (prior entries only); `clear alert`. **Stays open** on crash or `end_reason: unknown` ("ended while asking"). |
| **Workstream alert** (`auth`, `reviewer-failed`, `review-stalled`, `no-pr`, failed finish) | `workstream.attention[]` (adds optional `subject`: `{source, reviewer}` or `{pr}`) | Workflow command failure handlers | Matching `subject` changes or is removed; failed command succeeds; `stage` changes to a new value (clears all); `clear alert`. Survives session exit. |
| **Derived `[!]`** (Ready to merge; Quota warning) | Not stored in `attention[]` | Read-time evaluation of merge readiness ([0006](0006-settings-layers-and-required-checks.md)) or quota threshold | Conditions change or quota drops below threshold (`clear alert` does not apply). |

Clearing a stored entry sets `cleared_at` (keeping the entry in the record) and emits `attention.closed` matching `wait_id` ([0010](0010-telemetry-recording-subset.md), B8).

## Consequences

- If OpenCode's shared server bleeds OSC 7501 `blocked` across terminals (`#276`), record-backed `session.attention[]` still identifies the exact asking session (map §5).
- During `/finalize` on OpenCode, `opencode session list --format json` checks linked sessions (E3), unlinks the calling session (and any session active in herdr), destroys all other linked session records (with `transcript_gap: "unsupported"`, B8), and prints the caller's session ID for manual close.

## Deferred

- Codex (`SessionEnd` + unverified lock-file running check) and agy (`presence/` lock files) running checks and hooks (M1b, `D2`, B9).
- External session stop cascade (`D15`, B15) for `drop` and `dismiss` (M1b).
- Live quota and cost readings for quota `[!]` alerts (`D10`, B11, M1b).

[i274]: https://github.com/IdahoEv/dotfiles/issues/274
[i275]: https://github.com/IdahoEv/dotfiles/issues/275
[i279]: https://github.com/IdahoEv/dotfiles/issues/279
[i281]: https://github.com/IdahoEv/dotfiles/issues/281
[lifecycle-end]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-lifecycle.md#end-and-destroy
[schema-attn]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-schema.md#attention
[ui-attn]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#attention
