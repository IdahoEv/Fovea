---
name: open-pr
description: Push the current branch, open (or update) its PR with a generated body, and record it on the workstream. Requests no review.
argument-hint: "[--draft --issue <a,b>]"
---

# Open a Pull Request

Push the current branch and open or update its PR — requests no review. Invoking it authorizes its push and PR actions. Moves the cycle position only when `open-pr` is the current step.

**Step 1 — load Fovea context.** Run `fovea prompt open-pr` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the provider modules and settings it prints.

## Usage

```text
/open-pr
/open-pr --draft --issue <a,b>     # chain stopped early: draft PR naming only the completed tickets
```

## Steps

### 1. Preflight

Run from the workstream's worktree. Stop if the tree is dirty (commit or ask first), if HEAD is the base branch, or if there are no commits ahead of the base.

### 2. Draft the two model sections

Unless `pr-draft.json` for the current HEAD already exists in the worktree state dir (`fovea state-dir`; create the dir first), write it yourself from `git diff origin/<base>...HEAD` only:

```json
{"base": "origin/<base>", "head": "<sha>", "summary": ["<at most 3 one-line bullets>"], "judgment": ["<at most 3 items, or none>"]}
```

Summary says what changed and why; "Needs your judgment" lists decisions a reviewer should check (design choices, deferred findings), or is empty. `fovea open-pr` assembles the rest: Review (from `review-report.json` and `review.state` telemetry), ticket closing lines, the Fovea source line and the AI disclosure.

### 3. Ship

Run `fovea open-pr --session <id>` (plus `--draft --issue <a,b>` for an early-stopped chain). It pushes the branch, opens the PR (title from the naming settings and the workstream title) or updates the body of the open one, records the PR in `prs[]`, and plans GitHub reviews in `reviews[]`. It requests no review.

A push or `gh` failure stops: report the error and how to fix it (for example `gh auth login`), then `fovea phase --attn --cause auth --request "Sign in: <the login command>" --session <id>` if sign-in is needed. Never force-push.

### 4. Relay

Print the PR URL and whether it was created or updated. After a stalled chain's `--draft`, stop. Advance the cycle position with `fovea next --done` only when `open-pr` is the current pending step; otherwise leave the cycle position unchanged.
