---
name: iterate
description: Start a long-lived exploratory workstream with a running log, optional issue queue, and single PR on request
argument-hint: <description>
---

# Iterate

Creates a worktree, branch, and workstream immediately (`origin: "iterate"`, `purpose: "iterate"`, `[ITERATE]` tag) with an `iterate-`-prefixed slug and an untracked running log at `<state-root>/worktrees/<hash>/iterate-log.md`.

**Step 1 — load Fovea context.** Run `fovea prompt iterate` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message.

## Steps

1. Take the goal description from `$ARGUMENTS`. If missing, ask for one.
2. Run `fovea iterate "<description>" --session <id>`. It checks caller role placement:
   - Calling session already has a Fovea role -> launches a new session.
   - Calling session has no role yet -> links and uses the current session in place.
   - Ambiguous (`placement=ask`, exit 2) -> ask the user before proceeding.
3. Work one verified change per round trip, appending notes to the printed `log=` path.
   - Leave changes uncommitted during a pass when `iterate.auto_review` is `false` (default).
   - When `iterate.auto_review` is `true`, commit each accepted change and run `iterate.review_cycle` (default: 1 round, 1 runner) without blocking the next change.
4. When queue labels are set (`iterate.labels` or `--label`), fetch open labeled issues one at a time with `fovea iterate --list-queue`.
5. Only when the owner asks to ship, run `/open-pr` with a summary of the running log and `Closes #<n>` for completed queued issues.
