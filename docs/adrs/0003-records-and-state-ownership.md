# ADR-0003: Records and state ownership

- **Status:** Accepted (2026-12-14)
- **Milestone:** M1a
- **Map items:** §1 concept and schema rows, §5, B8 (paths)
- **Sources:** [#272][i272]/[#273][i273] ([concept][concept-two]), [#274][i274]+[#275][i275] / PR #278 ([schema][schema], [lifecycle][lifecycle-ws]), [#281][i281] / PR #287, B8
- **Related:** [0002](0002-code-layout-and-boundaries.md), [0004](0004-session-identity-launch-and-linking.md), [0005](0005-running-check-exit-resume-and-attention.md), [0010](0010-telemetry-recording-subset.md); [state ownership table](README.md#state-ownership)

## Decision

**Three stored records are the only session and workstream state.** Tags, `[!]`, statuslines, session names and panels are generated from them and never read back.

| Record | Path | Key |
|---|---|---|
| Session | `<state-root>/sessions/<id>.json` | `id` = `<tool>-<native_id>` |
| Workstream | `<worktree>/.workstream.json`, listed in `.git/info/exclude` | `id` = `ws-` + 12 random hex digits; never changes |
| Open-workstream index entry | `<state-root>/open/<ws-id>.json` | Workstream `id`, plus absolute `path` |

`<state-root>` is `${FOVEA_STATE_DIR:-${XDG_STATE_HOME:-~/.local/state}/fovea}/` (B8, A1; `FOVEA_STATE_DIR` added 2026-12-12 after B9 spike so isolated Fovea runs do not divert OpenCode's `XDG_STATE_HOME` and hang `opencode` subprocesses).

### Shape and authority

| Rule | Contract |
|---|---|
| **Format, version & `updated_at` (`B10`)** | JSON with UTC timestamps (`schema_version: 0`). Session, workstream, and open-workstream index records all carry `updated_at`, bumped on every write by `record/write.py` (B10). Both `record/write.py` and `record/query.py` enforce `schema_version <= SCHEMA_VERSION`: tools meeting a higher `schema_version` report it (`status: "unreadable"`, `schema_version_unsupported` in snapshots) and do not write ([schema][schema]). |
| **One-way link & role** | Session stores `workstream_id` and `role` (`lead` or `helper`, at most one `lead` created by v0 commands). Workstream stores no session list. Governor and talk sessions are never linked. A subagent running inside its parent's session gets no record; one that is a session of its own (OpenCode) and calls Fovea is recorded with `parent_id`, as a `helper` of its nearest recorded ancestor's workstream. |
| **Stored states** | Session `state`: `open` or `ended` (`end_reason`); destroyed = file deleted; running state is never stored ([0005](0005-running-check-exit-resume-and-attention.md)). Workstream state: **active** or **cleanup-pending** (finish's close steps are done and the checkout is still to be removed; held on the open index entry with a copy of the record, since removal takes the record file with it). `finished` and `dropped` are outcomes logged at destruction. |
| **Provisional fields (`B9`)** | `process: {pid, started_at}` is written when the agent adapter supplies it; `activity: {value, updated_at}` is written in M1a by Claude hooks (`SessionStart`, `UserPromptSubmit`, `PermissionRequest`, `Notification`, `Stop`) and by `fovea prompt` / `fovea phase` on OpenCode (with Codex and agy activity signals gated on M1b `D2`); `herdr: {terminal, core_id, captured_at}` requires terminal and core ID together (core-local terminal ID + permanent core UUID, never a machine alias) and is written only from the session's own environment; `captured_at` rejects a later program in the same terminal; a launched session keeps its `launch_id` and is populated in M1b via the verified `B9` 3-step join cascade (child-captured `HC_TERMINAL_ID` + `core_id`, never `claude` `kind: "bg"` or caller env → `hc run --label fovea_launch=<launch_id>` / collector-owned `fovea_session=<id>` validated against live `foreground` → unambiguous same-host PID match via Claude `<pid>.json` / `attach <jobId>`, Codex `--no-daemon` `thread-writer-locks` `flock` PID, or `agy` `presence` `flock` PID; multi-terminal OpenCode child records rejected). |
| **Write path & locks** | All reads/writes go through `record/`; session, workstream, index, and `projects.json` writes go through `lifecycle/` into `record/write.py` (validates, bumps `updated_at`, writes atomically; `record/paths.py` resolves `.git` commondir in pure stdlib). Disposable `readings/` and `cache/{hosts,prs,issues}/` files use atomic `record/` store helpers read by `record/query.py` ([0002](0002-code-layout-and-boundaries.md)). Workstream writes hold the per-worktree lock (`with_record_lock`); session read-modify-write holds a per-session lock (A2). |
| **Cycle position** | Optional `cycle` on the workstream record: the snapshot of the declared cycle, completed step ids, exited loops, open findings questions and the HEAD SHA at each completed step. Written by `fovea next` ([0017](0017-declarative-ticket-cycle.md)). |
| **Park** | Optional `park` on the workstream record: `since`, optional `reason`, optional `until` (`provider`, `id`, `repo`). Written by `fovea park`; removed by `fovea unpark`, a user prompt in a linked session, or the blocker closing. |
| **Authority & surprises** | git and GitHub own their facts; workstream record owns `slug`, `title`, `tickets[]`, and `settings`. Expected changes sync silently; surprises pause, flag, suggest a fix, and wait ([concept][concept-storage]). |

### Lifetime

| Record | Created by | Destroyed |
|---|---|---|
| Workstream + index entry | `/start` kickoff, talk promotion, your request for an existing worktree | `/finalize` (so `/land`) or drop. A merge only marks the PR merged |
| Session | [0004](0004-session-identity-launch-and-linking.md) | Per the [end and destroy rules][lifecycle-end] ([0005](0005-running-check-exit-resume-and-attention.md)) |

Finish and drop destroy linked session records first, then the workstream record and index entry, each after its required telemetry write ([0010](0010-telemetry-recording-subset.md)). Drop saves a temporary copy of the records outside the worktree until the whole drop succeeds. Finish logs `workstream.closed` and deletes the index entry only after the worktree and branch are removed; a rerun on a `cleanup-pending` workstream repeats no close step. A checkout that has changed branch or gained commits returns the workstream to active.

### Legacy records

Convert on write, per the [migration table][schema-migrate]: new code reads both formats, and the first write rewrites as v0, assigns `id` and adds the index entry. `<git-dir>/chain` files load read-only. A companion dotfiles PR teaches the five readers (`workstream.py`, `repo_facts.py`, `repo-facts.sh`, `open-pr.sh`, `github-review-state.sh`) to read v0, and ships with Fovea's first real conversion.

The dotfiles writer (`workstream.py`, behind `agent-phase.sh` and `open-pr.sh`) still saves a v0 record back in legacy shape, dropping `id`, `title` and `reviews[]`. Every Fovea write also saves the record to a last-good backup at `<state-root>/worktrees/<hash>/fovea-workstream.json` (per B9 because Codex and `agy` sandboxes mount `.git/` read-only); reads and writes lay a legacy rewrite over that copy, taking only review progress, PRs and a later stage. Destroy removes it.

### Generated tags

Tags follow [generated displays][schema-tags]: `PLAN`/`WIP`, review group (`L2✓ G2`), `PR`, `TALK`/`ITERATE`/`WALK`, and gray `DONE`, which replaces `MERGED`. `[L- G-]` no longer shows before a review starts.

## Consequences

- A converted workstream has no lead record until a lead check runs; `codex_sessions` is dropped, so Codex can no longer reuse a recorded thread.
- A push after acceptance leaves a review `accepted`; the record stores no reviewed SHA. Post-merge acceptances count as `planned`.
- No command records rounds per GitHub bot.
- Hand-deleted worktrees take their record with them, log no outcome, and leave a stale index entry. Nothing repairs this automatically ([tolerated cleanup][lifecycle-cleanup]).
- `review-report.json`, `pr-draft.json`, `fovea-pending-launch.json` and `fovea-workstream.json` live under `<state-root>/worktrees/<hash>/` (B9; `pr-draft.json`/`review-report.json` read by `ui/documents.py` via `fovea open-pr`), so sandboxed Codex and `agy` sessions never write `.git/` for them. The per-worktree record lock, kickoff files, launch logs, the PR body file and `fovea sync` state (`fovea-sync-state.json`) likewise live under `<state-root>`. The only steady-state `<git-dir>` write is `.git/info/exclude` (git's own file, covered by the sandbox allowlist in [0002](0002-code-layout-and-boundaries.md)).

## Deferred

- M1b implementation of cross-host collector (`fovea snapshot --host-json` outputting `{schema_version: 0, host_id, herdr_core_id?, read_at, sessions, running_checks, workstreams, readings, unlinked_worktrees, projects, joins}`, B10; `joins` is decided on the owning host, one `{session_id, terminal, via, status?, status_at?}` or `{session_id, ambiguous}` per session, and a stale snapshot supplies none; collector wraps `hc exec` in an external deadline and binds `(core_id, host_id)` in `<state-root>/host-bindings.json`, outside the disposable cache; a failed read keeps the cached snapshot and marks it with `collect_error`), auto-registered known-project registry `<state-root>/projects.json` for unlinked worktree (`○`) discovery (`git worktree list` excluding main/deploy checkouts, B12), and on-demand Triage List build in `ui/view.py` (via `record/query.py`) over disposable `<state-root>/cache/hosts/<host_id>.json`, `<state-root>/cache/prs/<owner>__<repo>__<number>.json` (with `read_at`), and `<state-root>/readings/<session-id>.json` (B11).

[i272]: https://github.com/IdahoEv/dotfiles/issues/272
[i273]: https://github.com/IdahoEv/dotfiles/issues/273
[i274]: https://github.com/IdahoEv/dotfiles/issues/274
[i275]: https://github.com/IdahoEv/dotfiles/issues/275
[i281]: https://github.com/IdahoEv/dotfiles/issues/281
[concept-two]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-concept.md#two-records
[concept-storage]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-concept.md#records-and-storage
[schema]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-schema.md
[schema-migrate]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-schema.md#migrating-workstreamjson
[schema-tags]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-schema.md#generated-displays
[lifecycle-ws]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-lifecycle.md#workstream-record
[lifecycle-end]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-lifecycle.md#end-and-destroy
[lifecycle-cleanup]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-lifecycle.md#tolerated-and-manual-cleanup
