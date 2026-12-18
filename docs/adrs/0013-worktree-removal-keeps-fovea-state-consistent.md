# ADR-0013: Worktree removal keeps Fovea state consistent

- **Status:** Accepted (2026-12-18)
- **Milestone:** M1b
- **Related:** [0003](0003-records-and-state-ownership.md), [0005](0005-running-check-exit-resume-and-attention.md), [0011](0011-dotfiles-helper-script-dispositions.md)

## Decision

Fovea commands do not remove a worktree and leave Fovea state pointing at it. By default, `fovea worktree remove` and `fovea worktree prune` refuse or skip a worktree with an open workstream record or index entry, linked sessions or sessions whose cwd is inside it, open alerts, pending cleanup, a dirty or unreadable tree, or a git lock. Prune also requires merge proof.

Two mutually exclusive flags escape that default: `--cleanup` removes the worktree and closes its Fovea state; `--force` removes it raw and leaves records, sessions, and alerts stale. A command rejects both flags together.

| Command | Default | `--cleanup` | `--force` |
|---|---|---|---|
| `worktree remove <target>` | Remove one clean, unencumbered worktree; leave its branch | Stop linked and inside-cwd sessions, remove the worktree, clear alerts and session records, close the workstream record and index as `finished` when merge proof is ready and `dropped` otherwise. Leave the branch, PR, tickets, and base alone. Refuse dirty, unreadable, or locked trees. | Remove the named worktree raw, despite guards or dirty files; print what becomes stale; leave Fovea state in place |
| `worktree prune` (dry run; `--yes` executes) | Remove only merge-proven worktrees and orphan branches with no Fovea attachments or sessions and a clean tree. Skip recorded workstreams, session-bearing worktrees, dirty or locked trees, and unmerged or unpushed work. Report open index entries whose worktree is gone as stale records. | Removal candidates that are recorded, merge-proven workstreams run through `fovea finish` after stopping their sessions; a finish handoff keeps the candidate and reports why. Unrecorded merge-proven worktrees with sessions stop and clear them, then remove the worktree and branch. Stale records clear their sessions and close. Dirty, locked, and pending-cleanup candidates stay skipped. | Keep prune's merge-proof requirement, but remove its candidates raw despite dirty files, sessions, locks, or records, and delete their branches. Print what becomes stale; leave records, sessions, and alerts in place. Stale records stay stale. |

## Why

`fovea worktree remove` and `fovea worktree prune` removed checkouts without checking Fovea's index entries, workstream records, or sessions. A merged workstream swept by prune, or a hand removal, left a `gone` row forever. Sessions with open alerts stayed visible after their worktree disappeared.

Fovea cannot control `git worktree remove`, and git remains the raw deletion tool. Fovea's own commands should keep Fovea's records, sessions, and index entries consistent unless the user explicitly asks to break them.

## Consequences

- `--cleanup` is orderly close, not stronger force. It uses the existing finish, drop, and session paths; it does not introduce another close implementation.
- A dirty, locked, or unreadable worktree needs a manual fix, `fovea drop`, or `--force`. `--cleanup` does not discard uncommitted work.
- `--force` can still fail on a git lock. Unlock the worktree or use `git worktree remove` when raw deletion is the goal.
- Removing a recorded worktree with `--force` or `git worktree remove` still leaves stale records for `fovea drop`, `fovea worktree prune --cleanup`, or manual cleanup.
- `prune --cleanup` does not bypass finish's ticket, base-pull, or session rules; a candidate that cannot finish stays listed as skipped.
