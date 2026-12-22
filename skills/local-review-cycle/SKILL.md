---
name: local-review-cycle
description: Run the bounded pre-PR review-and-fix cycle on the current branch
argument-hint: "[base] [--confirm-commits] [--rounds N]"
---

# Local Review Cycle

```text
/local-review-cycle                  # commit each round, review on the PR
/local-review-cycle --confirm-commits
/local-review-cycle origin/main
/local-review-cycle <sha> --rounds 1   # chain link: one design/correctness pass over <sha>..HEAD
```

**Step 1 — load Fovea context.** Run `fovea prompt local-review-cycle` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the session rules, provider modules, and settings it prints; settings it prints override numbers written below.

This session is the launcher. It never reads the diff under review or triages findings — a fresh `local-review-cycle-manager` agent runs the whole cycle, so implementation history stays out of the orchestration. The manager commits each round locally and never pushes. Set `Confirm commits: yes` when `--confirm-commits` is passed or the printed `reviews.local.confirm_commits` setting is `true`; otherwise `no`. `yes` holds each round for the skill's approval question.

## 1. Preconditions

The implementing session must have committed everything first. Verify with `git status --porcelain` — if the tree is dirty, tell the user to commit or resolve stray changes first and stop. Resolve BASE (the argument, else `origin/<default branch>`); if it doesn't resolve, stop and say so. Record the repo (`gh repo view`), branch, and absolute working directory.

## 2. Launch the manager

Launch `local-review-cycle-manager`. The kickoff carries only these lines:

```text
Run local-review-cycle-procedure on the current branch.
Repo: <owner>/<repo>
Branch: <branch>
BASE: <ref>
Session: <session_id fovea prompt printed>
Working directory: <absolute cwd>
Ticket: <ticket ref and one-line acceptance criteria | "none — <one-line change summary>">
Confirm commits: <yes | no>
Rounds: <N from --rounds when given, else the reviews.local.max_rounds setting fovea prompt printed>
Design context: <1–3 lines: the implementer's reasoning behind the diff's shape | omit the line entirely>
```

Add nothing else: no opinions about the diff, no suggested reviewers, no prior verdicts. This session may already hold opinions about the change, and the manager's value is not inheriting them. The agent reads CLAUDE.md, so standing user preferences reach it anyway.

If the agent runs in the background, wait for its completion notice. Don't act on partial output.

## 3. Report

Print the manager's report **unaltered, at top level** (session rules: tables) — then say the next step is `/open-pr`. The PR body's Review line comes from the manager's `review-report.json`, not from this text. Do not re-review or second-guess the manager's triage.
