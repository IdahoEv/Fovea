---
name: merge
description: Merges this worktree's PR on GitHub only if local state is exactly what the PR holds, then deletes the remote branch. Run from the PR's worktree. Does **not** run `/finalize` (that is `/land`) and makes no code changes.
---

# Merge the PR from the session

Merges this worktree's PR on GitHub only if local state is exactly what the PR holds, then
deletes the remote branch. Run from the PR's worktree. Does **not** run `/finalize` (that
is `/land`) and makes no code changes.

**Step 1 — load Fovea context.** Run `fovea prompt merge` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the session rules, provider modules, and settings it prints; settings it prints override numbers written below.

## Steps

### 1. Run

```bash
fovea merge
```

Add `--session <id>` when a `session_id:` line is already in this conversation. It runs the
sync gate preflight, refuses when any required review or condition is unmet or unknown,
resolves the merge method, merges, verifies the PR reads `MERGED`, and deletes the remote
branch. Act on the exit code:

- **0** — merged. Relay the printed line and any `warning=` line (the branch merged but its
  remote copy remains). Stop; write no report.
- **2** — `stopped=<reason>`, with `reason=`: nothing was merged. Relay the reason in one
  line and stop.
  - `required-checks` — a required review or condition is unmet or unknown. Relay each
    `blocked by` block, including the setting and its `file:line`, and the `reason=` line.
    Do not merge around it; only the user can waive a check.
  - `dirty` — list the changed files. Commit and push them, then re-run, **only if the user
    asked you to**; otherwise leave them alone.
  - `unpushed` / `behind-pr` / `diverged` — name the commits that differ
    (`git log <pr_head>..HEAD`, `git log HEAD..<pr_head>`). Push or pull only if the user
    asked.
  - `conflict` — tell the user to run `/sync`.
  - `merge-method-ambiguous` / `merge-method-not-allowed` / `merge-method-unknown` — name the allowed methods and the
    `git.merge_method` setting.
  - Anything else (`status-unknown`, `no-pr`, `draft`, `closed`, `already-merged`,
    `mergeable-unknown`, `unknown`, `merge-failed`, `not-merged`, `merge-state-unknown`) —
    relay `reason=`; for `already-merged` suggest `/finalize`.
- **1** — usage or precondition error: relay stderr and stop.
