---
name: open-pr
description: Push the current branch, open (or reuse) its PR with a generated body, record it on the workstream, and request the first bot review.
argument-hint: "[--draft --issue <a,b>] [--review copilot|none]"
---

# Open a Pull Request

Push the current branch, open or reuse its PR, and trigger reviews — the middle leg of a workstream, after `/local-review-cycle` and before `/github-review-comments`. Invoking it authorizes its push and PR actions.

**Step 1 — load Fovea context.** Run `fovea prompt open-pr` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the provider modules and settings it prints.

## Usage

```text
/open-pr
/open-pr --review none|copilot     # default: copilot; none when reviews.github.request is false
/open-pr --draft --issue <a,b>     # chain stopped early: draft PR naming only the completed tickets
```

## Steps

### 1. Preflight

Run from the workstream's worktree. Stop if the tree is dirty (commit or ask first), if HEAD is the base branch, or if there are no commits ahead of the base.

### 2. Draft the two model sections

Unless `pr-draft.json` for the current HEAD already exists in the worktree state dir (`${FOVEA_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/fovea}/worktrees/<hash>/`, where `<hash>` is the first 16 hex chars of the SHA-256 of the resolved worktree path — compute with `python3 -I -c 'import hashlib,pathlib,subprocess; print(hashlib.sha256(str(pathlib.Path(subprocess.check_output(["git","rev-parse","--show-toplevel"],text=True).strip()).resolve()).encode()).hexdigest()[:16])'`; create the dir first — the local review cycle writes it there), write it yourself from `git diff origin/<base>...HEAD` only:

```json
{"base": "origin/<base>", "head": "<sha>", "summary": ["<at most 3 one-line bullets>"], "judgment": ["<at most 3 items, or none>"]}
```

Summary says what changed and why; "Needs your judgment" lists decisions a reviewer should check (design choices, deferred findings), or is empty. `fovea open-pr` assembles the rest: Review (from `review-report.json` and `review.state` telemetry), ticket closing lines, the Fovea source line and the AI disclosure.

### 3. Ship

Run `fovea open-pr --session <id>` (plus `--draft --issue <a,b>` for an early-stopped chain, `--review none` when asked). It pushes the branch, opens the PR (title from the naming settings and the workstream title) or updates the body of the open one, records the PR in `prs[]`, plans the GitHub review in `reviews[]`, and requests the first bot review on a new PR when `reviews.github.request` is true (bot module: "Request a review").

A push or `gh` failure stops: report the error and how to fix it (for example `gh auth login`), then `fovea phase --attn --cause auth --request "Sign in: <the login command>" --session <id>` if sign-in is needed. Never force-push.

### 4. Relay

Print the PR URL and whether it was created or updated, and which review was requested. Then follow the kickoff's sequence (usually `/github-review-comments`).
