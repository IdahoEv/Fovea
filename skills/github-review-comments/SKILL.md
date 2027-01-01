---
name: github-review-comments
description: Triage and repair unresolved PR review comments once, without requesting a review
argument-hint: "[automatically|quickly|slowly]"
---

# Review PR Comments

Triages and repairs unresolved PR review comments (people's and bots' included) once. Opens a PR with `/open-pr` if none exists. Never requests a review and never polls. Moves the cycle position only when this command matches a pending GitHub triage or repair step.

```text
/github-review-comments                 # default (cycle repair policy)
/github-review-comments automatically   # default (cycle repair policy)
/github-review-comments quickly         # Quick mode repair (all comments at once)
/github-review-comments slowly          # Slow mode repair (interactive one-by-one)
```

**Step 1 — load Fovea context.** Run `fovea prompt github-review-comments` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the session rules, provider modules and settings it prints.

**Step 2 — plan on the declared cycle.** Run:

```bash
fovea review-plan github-review-comments --session <id> [--mode quick|slow]
```

Map `quickly`/`--quick` to `--mode quick`, `slowly`/`--slow` to `--mode slow`, and `automatically` (or omitted) to default mode.

**Step 3 — follow the plan.** Execute the printed steps once:
- Never run `fovea request-review` and never poll for a new review.
- If `position:` matches the current step, advance the completed step(s) with `fovea next --done`.
- If `position:` is unchanged, run the printed steps without calling `fovea next --done`.
- Print reports unaltered at top level (session rules: tables). Never merge.
