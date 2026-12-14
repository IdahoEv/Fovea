---
name: sync
description: Brings `origin/<base>` into this feature branch and pushes. Run from the ticket's worktree. The model is needed only when the merge conflicts.
---

# Sync the branch with its base

Brings `origin/<base>` into this feature branch and pushes. Run from the ticket's worktree.
The model is needed only when the merge conflicts.

**Step 1 — load Fovea context.** Run `fovea prompt sync` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the session rules, provider modules, and settings it prints; settings it prints override numbers written below.

## Steps

### 1. Run

```bash
fovea sync
```

Act on the exit code:

- **0** — relay the printed line and stop. Write no report.
- **1** — precondition failed (dirty tree, detached HEAD, on the base branch, a merge
  already in progress, bad `git.sync_method`): relay stderr and stop.
- **3** — `handoff=<reason>`, with `files=`, `base=`, `method=`, `next=`:
  - `conflict` — the merge (or rebase) is left in place. Go to step 2.
  - `push-failed` — the sync is not pushed (usually the remote branch has commits this
    one lacks; a rebase stops before rewriting in that case). Report `detail=`; do not
    force-push. Once the user reconciles the remote:
    - a rebase stopped before rewriting (`origin/<base>` not yet in HEAD) — run plain
      `fovea sync`; `--finish` refuses.
    - `origin/<branch>` has no remote ref yet or still lacks `origin/<base>` while HEAD
      already contains `origin/<base>` — `fovea sync --finish` (`next=`) retries the
      push; a plain re-run prints "up to date" without pushing.
    - `origin/<branch>` already contains `origin/<base>`, or holds commits this branch
      lacks — neither command pushes it; report that and stop.
  - `unresolved` — paths still conflicted after `--finish`, including the next commit of a
    multi-commit rebase; `files=` lists them. Return to step 2.

### 2. Resolve conflicts

Read each file in `files=`, resolve it, and `git add` it. Judge each resolution:

- **Risky** — both sides changed logic, or you chose between behaviours. Run the project's
  relevant tests before finishing.
- **Not risky** — adjacent edits, imports, lockfiles or other generated files. Skip the tests.

If you cannot resolve a file with confidence, or the tests fail, stop: leave the merge state
as it is, describe it (files, what each side did, the failing test), and push nothing.

Otherwise run `fovea sync --finish`; it completes the merge and pushes.

### 3. Report (conflict path only)

```
Synced <branch> with <base>: conflicts resolved
- Conflicted files: <files>
- Tests: <ran: <command> → pass | skipped: <why the resolution was not risky>>
```
