# ADR-0005: Running check, exit, resume, and attention lifecycle

- **Status:** Accepted (2026-12-14)
- **Milestone:** M1a
- **Map items:** §1 lifecycle and schema attention rows, §5 scenarios 2–3, B4, B8
- **Sources:** [#274][i274]+[#275][i275] / PR #278 ([lifecycle §End and destroy][lifecycle-end], [schema §Attention][schema-attn]), [#279][i279] / PR #285, [#281][i281] / PR #287 ([UI §Attention][ui-attn]), B4, B8
- **Related:** [0003](0003-records-and-state-ownership.md), [0004](0004-session-identity-launch-and-linking.md), [0008](0008-prompt-delivery-and-composition.md), [0010](0010-telemetry-recording-subset.md)

## Decision

Nothing in Fovea depends on a `SessionEnd` hook firing. Running state is never stored; it is checked on demand from same-host evidence, never from record age.

### Running and removal check in M1a (B4, E3)

| Agent | Hooks wired in M1a | Running & removal check (`adapters/agent/<tool>.py`) |
|---|---|---|
| **Claude Code** | `SessionStart` (`startup`, `resume`, `compact`, `clear`, `fork`), `SessionEnd`, `PermissionRequest`, `Notification`, `UserPromptSubmit`, `PostToolUse` (`AskUserQuestion`, `ExitPlanMode`), `Stop` | Per-process session files + PID/start-time check (`process: {pid, started_at}`) and `claude agents --json`. |
| **OpenCode** | None in M1a (relies on launcher + `fovea prompt` / `fovea phase`) | `opencode session list --format json` in the worktree (B4, E3): absent from the list and not found by ID = `removed` (`not running`; subagent child sessions are never listed); present in list = `running` if it is the current `--session` caller (plus `working`/`blocked` in herdr once M1b `B9` joins terminals), else `"can't tell"` for lead check, `/finalize`, and `jump`. |

### `fovea prompt` and `fovea phase` session reconciliation (B4)

Because OpenCode has no `SessionEnd` or `Resume` hook and question dialogs on any agent can omit `UserPromptSubmit`, both `fovea prompt <command|kickoff>` (step 1 of every command and generated kickoff) and `fovea phase` resolve the calling session via the [0004](0004-session-identity-launch-and-linking.md) cascade, print `session_id: <tool>-<native_id>` (E1), update `activity: {value, updated_at}`, and perform three session reconciliations:

1. **Reopen on resume:** if the session record is `state: ended`, sets `state: open` and clears `end_reason`.
2. **Role sync:** prints the session's current `role` (`lead` or `helper`), explicitly warning a former `lead` if takeover demoted it to `helper` while inactive (and running `lifecycle.lead.check` when an unlinked session invokes a workstream delivery/review command in a worktree with a `.workstream.json`; [0004](0004-session-identity-launch-and-linking.md)).
3. **Clear stale `[!]`:** on `fovea prompt` and non-`--attn` `fovea phase` calls (`WIP`, `--plan-reviews`, `--ok`), clears any open `session.attention[]` entry on that session (`cleared_at` set, `attention.closed` logged), healing alerts left behind when an agent or dialog omitted `fovea phase --ok`.

When `--ok` is the only action, an ended session keeps its state, end reason, and activity while its alert is cleared.

### End and destroy rules

| Case | Rule |
|---|---|
| Linked session exits or is removed | Marked `state: ended` (if seen). Record stays until workstream `/finalize` or `drop`. |
| Linked session confirmed not running (`ended` or `removed`) during `/finalize` or `drop` | Logs `session.destroyed` (with `transcript_path` or `transcript_gap: "unsupported"`, B8) and deletes the session record before destroying the workstream record. |
| Linked session still running (the caller), or `"can't tell"` with an uncleared attention entry, during `/finalize` or `drop` | Logs `session.unlinked`, removes `workstream_id` and `role`, and leaves the record to follow the unlinked rule. |
| Linked session whose running state is `unknown` (OpenCode sessions still in the agent's list; Claude print-mode sessions), other than the caller and without an uncleared attention entry, during `/finalize` or `drop` | Treated as finished with its workstream: logs `session.destroyed` (`transcript_gap: "unsupported"` where there is no `transcript_path`) and deletes the record. Nothing is deleted in the agent. A session used again writes a fresh unlinked record: hidden once its directory is gone, or shown with `[!]` if it holds an alert, which `fovea dismiss <id>` clears. `drop` differs on alerts: its confirmed summary clears them and destroys every listed session. |
| Unlinked session | Destroyed (after logging `session.destroyed`) once removed from the agent's list, or once `ended` / confirmed not running where removal isn't detected — **unless** it has an uncleared attention entry. |
| Unlinked record under a scratch folder (#258) | The sweep destroys it whenever the running check is not `running` and no open attention entry remains: a session under `tempfile`'s root (`$TMPDIR`, else `/tmp`) or `~/.claude/jobs/*/tmp` is throwaway by definition, so `unknown` does not protect its record. |
| Permission alert on an unlinked session confirmed not running (#258) | The sweep clears it first (`attention.closed` with `cleared_by: "sweep"`, `resolution: "cancelled"`), so nothing that can never be answered holds a record. Running or `unknown` sessions, and other alert causes, keep their alerts. |
| Any session with an uncleared attention entry | Never destroyed for having ended or stopped running; kept until the alert is cleared, the sweep cancels it (#258), or the session is removed or dismissed. |

### Attention (`[!]`) ownership and clearing

| Kind | Where stored | Raised by | Cleared when |
|---|---|---|---|
| **Session alert** (`question`, `permission`, `plan-approval`, `design-gate`) | `session.attention[]` (`wait_id`, `cause`, `request`, `since`, `cleared_at`) | `fovea phase --attn --request <r> [--cause <c>] [--effort <e>] [--holds-up <h>]` (`cause` defaults to `question`; an empty `--request` is rejected); Claude `PermissionRequest` / `Notification` hooks | Reply to **that** session (`UserPromptSubmit`, `fovea phase --ok [--session <id>]`, non-`--attn` `fovea phase`, or next `fovea prompt`); Claude `PostToolUse` on `AskUserQuestion` or `ExitPlanMode`; user exit (`end_reason: exit`), `/clear`, or removal; lead replacement by takeover or handoff (prior entries only); the sweep cancelling a `permission` alert whose session is confirmed not running (#258, `cleared_by: "sweep"`); `clear alert`. **Stays open** on crash or `end_reason: unknown` ("ended while asking"). |
| **Workstream alert** (`auth`, `reviewer-failed`, `review-stalled`, `no-pr`, failed finish, `blocker-closed`) | `workstream.attention[]` (adds optional `subject`: `{source, reviewer}` or `{pr}`) | Workflow command failure handlers; `blocker-closed` when a parked workstream's blocker closes | Matching `subject` changes or is removed; failed command succeeds; `stage` changes to a new value (clears all); `fovea phase --ok --workstream <id>` / `clear alert`; `blocker-closed` also on a user prompt in a linked session. Survives session exit. |
| **Derived `[!]`** (Ready to merge; Quota warning) | Not stored in `attention[]` | Read-time evaluation of merge readiness ([0006](0006-settings-layers-and-required-checks.md); backed in M1b by `<state-root>/cache/prs/<owner>__<repo>__<number>.json`, B11) or quota threshold (`<state-root>/readings/<session-id>.json`, B11) | Conditions change or quota drops below threshold (`clear alert` does not apply). |

Clearing a stored entry sets `cleared_at` (keeping the entry in the record) and emits `attention.closed` matching `wait_id` ([0010](0010-telemetry-recording-subset.md), B8).

## Automatic sweep and throwaway recording (#258)

`fovea panel` / `fovea list` triggers the sweep on their refresh at most once per `sessions.sweep_interval` (default 900 s), guarded by a flock'd marker (`<state-root>/cache/sweep.json`). The sweep runs detached (`fovea session sweep`, logged to `<state-root>/cache/sweep.log`), so a refresh and every agent hook stay undelayed and a failed sweep never breaks the view; nothing in the hook path triggers it, and no other view that builds the listing (`header`, `remove`) triggers it either.

A run that nobody can answer never gets a record (`lifecycle/throwaway.py`), whichever path would create it: every hook entry (`startup`, `resume`, `fork`, `clear`) and the E1 CLI cascade, which answers a throwaway caller with an error instead of a record. A session with no launcher declaration that is headless — Claude print mode (`CLAUDE_CODE_ENTRYPOINT=sdk-cli`; `--bg` jobs report `cli` and stay recorded), or agy print mode (the SessionStart payload carries the initial prompt in `lastUserInput`) — or whose working directory is under a scratch folder (`tempfile`'s root, `~/.claude/jobs/*/tmp`) gets no record. Codex `exec` cannot be told apart at hook time (verified on codex-cli 0.172.0: same payload, same env), and an `opencode run` one-shot caller in a worktree cannot either (no env marker), so both records appear and the sweep removes each once the run exits. A Fovea launch (a pending launch declaration, including `opencode-headless`) or a subagent of a recorded session is always recorded, whatever its working directory. An agy conversation is recorded only at its `SessionStart`: the print-mode signal lives in that payload alone, so a later event (`PreInvocation`, `Stop`) refreshes an existing record or applies a declaration but never founds one.

## Consequences

- If OpenCode's shared server bleeds OSC 7501 `blocked` across terminals (`#276`), record-backed `session.attention[]` still identifies the exact asking session (map §5).
- During `/finalize` on OpenCode, `opencode session list --format json` checks linked sessions (E3): any linked OpenCode session absent from the list and not found by ID (`removed`) is destroyed immediately (with `transcript_gap: "unsupported"`, B8); any other linked OpenCode session still present in the list (`"can't tell"`, since OpenCode exposes no open/closed signal) is destroyed with its workstream, because it can never be confirmed stopped; the caller (`running`) and any session with an uncleared attention entry are unlinked instead, and `/finalize` prints a closing notice for each, naming `fovea dismiss <id>` (and `opencode session delete <native_id>`). A linked session in an unknown state does not block `fovea finish`; a running one, or an unlinked unknown one inside the worktree, does.

- **Caller shutdown (#15):** `fovea finish` shuts down the session that ran `/finalize` through the agent adapter's `schedule_shutdown`, after the worktree and branch are removed. **Claude:** a detached `claude rm <job id>`, resolved from the recorded `native_id` through `~/.claude/sessions/<pid>.json` (falling back to the `native_id`), never `CLAUDE_JOB_DIR` and never the id requested at launch, so a session claimed from a pre-warmed spare is still removed. It runs after the caller's turn returns, so `/finalize` can finish its reply. When the worktree is locked by an agent-view session, that `claude rm` is what removes the checkout and the branch is deleted after it. **OpenCode:** not shut down. A running session cannot delete itself and the server is shared, so `fovea finish` prints "The workstream is finalized. This session is safe to close. Fovea cannot close OpenCode sessions for you." with `fovea dismiss <id>` (if the session still appears in `fovea list`) or `opencode session delete <native_id>`. A failed spawn is reported the same way and never fails the finish.

## Deferred

- M1b running checks and hooks (verified by B9, 2026-12-12; `D2`, `D9`, `D11`): **Claude** `claude agents --json` + `~/.claude/sessions/<pid>.json` cover both interactive and `--bg` sessions (`kind: "interactive"|"bg"` + `jobId` resolve `D9`). **Codex** combines non-blocking `flock` on `~/.codex/thread-writer-locks/<id>.lock` (mandatory because `thread/list` reports live `--no-daemon` sessions as `notLoaded`) with `thread/list`. **agy** combines non-blocking `flock` on `~/.gemini/antigravity-cli/presence/<id>.lock` with `conversation_summaries.db` (bare `agy` creates neither before the first prompt; `agy conversations` CLI is absent on `1.5.18`). **OpenCode** stays `unknown` outside `herdr` (`opencode api session.list` returns all projects and `parentID` subagent filtering, but killed sessions retain `time.busy` with no `time.idle`, and OSC 7501 child records bleed across shared-server terminals).
- External session stop cascade (`D15`, settled by B15 for M1b `drop` and `dismiss`, orchestrated in `commands/{drop,session}.py` per [0002](0002-code-layout-and-boundaries.md)): `hc` terminal stop via `adapters/ui/herdr.py` when joined → per-agent stop primitive in `adapters/agent/<tool>.py` (`claude rm` → `SIGTERM` on a PID verified by `process.started_at`, never killing OpenCode's shared server) → interactive manual-stop prompt and recheck in `commands/` (never deleting a worktree with a still-running session unless explicitly confirmed in the `drop` summary). **Cross-host guard (B9):** remote mutating actions (`stop`, `dismiss`, `drop`, `phase`, `hc kill`) stay **off** in M1b until target-side ownership (`host_id`/`core_id`) and freshness (`updated_at` CAS) verification land; remote rows show read-only status and `jump`, and print the owning-host command for mutations.
- Live quota/cost readings (`<state-root>/readings/<session-id>.json`) and cached PR check/approval state (`<state-root>/cache/prs/<owner>__<repo>__<number>.json`, settled by B11 for M1b) for quota and Ready-to-merge `[!]` alerts (`D10`, `D14`).

[i274]: https://github.com/IdahoEv/dotfiles/issues/274
[i275]: https://github.com/IdahoEv/dotfiles/issues/275
[i279]: https://github.com/IdahoEv/dotfiles/issues/279
[i281]: https://github.com/IdahoEv/dotfiles/issues/281
[lifecycle-end]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-lifecycle.md#end-and-destroy
[schema-attn]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-schema.md#attention
[ui-attn]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#attention
