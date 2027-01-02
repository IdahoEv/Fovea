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
2. Run `fovea iterate "<description>"` (add `--session <id>` when known). Handle the result:
   - Calling session already has a Fovea role -> launches a new session. Report the `session=` ID and any `hc attach` command with any `not shown in the herdr app:` line.
   - Calling session has no role yet (`launched=in_place`) -> links the current session in place; work in the printed `worktree=` path.
   - Ambiguous (`placement=ask`, exit 2) -> ask the user before proceeding.
   - Memory guard blocked (exit 3) -> report the printed message and stop unless the user asks to rerun with `--force`.
   - Launch failed (`launched=no`) -> report the printed `worktree=`, `kickoff=`, and `manual=` command.
3. Work one verified change per round trip, appending notes to the printed `log=` path:
   - Run the printed `verify=` command (`iterate.verify`) when set.
   - Do not commit during a pass when `iterate.auto_review` is `false` (default).
   - When `iterate.auto_review` is `true`, commit each accepted change and run `/local-review-cycle` using `iterate.review_cycle` (default `[{"review": "local"}]`, which delegates rounds/runners to `reviews.local`) without blocking the next change.
4. When queue labels are configured (`iterate.labels` or `--label`), fetch the matching open issues JSON with `fovea iterate --list-queue` (pass the same `--label` flags when not set in `iterate.labels`) and work through them one at a time.
5. Only on explicit request, ship a single PR via `/open-pr` summarizing the running log and listing `Closes #<n>` for any completed queued issues.
