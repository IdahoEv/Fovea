# ADR-0003: Records and state ownership

- **Status:** Proposed (draft, 2026-11-29)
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

`<state-root>` is `${XDG_STATE_HOME:-~/.local/state}/fovea/` (B8 unifies the root; the XDG form follows the telemetry design, [A1](README.md#requirements-these-drafts-add)).

### Shape and authority

| Rule | Contract |
|---|---|
| **Format & version** | JSON with UTC timestamps (`schema_version: 0`). Tools meeting a higher version report it and do not write ([schema][schema]). |
| **One-way link & role** | Session stores `workstream_id` and `role` (`lead` or `helper`, at most one `lead` created by v0 commands). Workstream stores no session list. Governor and talk sessions are never linked; subagents get no record. |
| **Stored states** | Session `state`: `open` or `ended` (`end_reason`); destroyed = file deleted; running state is never stored ([0005](0005-running-check-exit-resume-and-attention.md)). Workstream state: **active** only (`finished` and `dropped` are outcomes logged at destruction). |
| **Provisional fields** | `activity` and `herdr` are not written in M1a; `process` is written only when the agent adapter supplies it (pending B9). |
| **Write path & locks** | All reads/writes go through `record/`; writes go through `lifecycle/` into `record/write.py` (validates, bumps `updated_at`, writes atomically). Workstream writes hold the per-worktree lock (`with_record_lock`); session read-modify-write holds a per-session lock ([A2](README.md#requirements-these-drafts-add)). |
| **Authority & surprises** | git and GitHub own their facts; workstream record owns `slug`, `title`, `tickets[]`, and `settings`. Expected changes sync silently; surprises pause, flag, suggest a fix, and wait ([concept][concept-storage]). |

### Lifetime

| Record | Created by | Destroyed |
|---|---|---|
| Workstream + index entry | `/start` kickoff, talk promotion, your request for an existing worktree | `/finalize` (so `/land`) or drop. A merge only marks the PR merged |
| Session | [0004](0004-session-identity-launch-and-linking.md) | Per the [end and destroy rules][lifecycle-end] ([0005](0005-running-check-exit-resume-and-attention.md)) |

Finish and drop destroy linked session records first, then the workstream record and index entry, each after its required telemetry write ([0010](0010-telemetry-recording-subset.md)). Drop saves a temporary copy of the records outside the worktree until the whole drop succeeds.

### Legacy records

Convert on write, per the [migration table][schema-migrate]: new code reads both formats, and the first write rewrites as v0, assigns `id` and adds the index entry. `<git-dir>/chain` files load read-only. A companion dotfiles PR teaches the five readers (`workstream.py`, `repo_facts.py`, `repo-facts.sh`, `open-pr.sh`, `github-review-state.sh`) to read v0, and ships with Fovea's first real conversion.

### Generated tags

Tags follow [generated displays][schema-tags]: `PLAN`/`WIP`, review group (`L2✓ G2`), `PR`, `TALK`/`ITERATE`, and gray `DONE`, which replaces `MERGED`. `[L- G-]` no longer shows before a review starts.

## Consequences

- A converted workstream has no lead record until a lead check runs; `codex_sessions` is dropped, so Codex can no longer reuse a recorded thread.
- A push after acceptance leaves a review `accepted`; the record stores no reviewed SHA. Post-merge acceptances count as `planned`.
- No command records rounds per GitHub bot.
- Hand-deleted worktrees take their record with them, log no outcome, and leave a stale index entry. Nothing repairs this automatically ([tolerated cleanup][lifecycle-cleanup]).
- `review-report.json` and `pr-draft.json` stay in `<git-dir>` for `ui/documents.py` (map §2).

## Deferred

- General `updated_at` on workstream and index records, and a host snapshot format (B10).
- Triage List data format and cache (B11, D13).
- `herdr` and `activity` fields (B9).
- General step tracking: not approved ([concept][concept-steps]).

[i272]: https://github.com/IdahoEv/dotfiles/issues/272
[i273]: https://github.com/IdahoEv/dotfiles/issues/273
[i274]: https://github.com/IdahoEv/dotfiles/issues/274
[i275]: https://github.com/IdahoEv/dotfiles/issues/275
[i281]: https://github.com/IdahoEv/dotfiles/issues/281
[concept-two]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-concept.md#two-records
[concept-storage]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-concept.md#records-and-storage
[concept-steps]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-concept.md#unproven-tracking-step-status
[schema]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-schema.md
[schema-migrate]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-schema.md#migrating-workstreamjson
[schema-tags]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-schema.md#generated-displays
[lifecycle-ws]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-lifecycle.md#workstream-record
[lifecycle-end]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-lifecycle.md#end-and-destroy
[lifecycle-cleanup]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-lifecycle.md#tolerated-and-manual-cleanup
