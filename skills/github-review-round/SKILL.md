---
name: github-review-round
description: Run one GitHub review round on the current branch's PR
argument-hint: "[quickly|slowly]"
---

# GitHub Review Round

Runs one GitHub review, triage and repair round. Opens a PR with `/open-pr` if none exists, requests a review if none is waiting, polls, triages, repairs, pushes and replies, then stops without requesting another round. Manual rounds count against `max_rounds`, but the limit never blocks one you ask for. Moves the cycle position only when this command matches the current step.

```text
/github-review-round                # one GitHub review round
/github-review-round quickly        # Quick mode repair
/github-review-round slowly         # Slow mode repair
```

**Step 1 — load Fovea context.** Run `fovea prompt github-review-round` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the session rules, provider modules and settings it prints.

**Step 2 — plan on the declared cycle.** Run:

```bash
fovea review-plan github-review-round --session <id> [--mode quick|slow]
```

Map `quickly`/`--quick` to `--mode quick` and `slowly`/`--slow` to `--mode slow`.

**Step 3 — follow the plan.** Execute the printed steps for this single round:
- If `position:` matches the current step, advance this round's steps with `fovea next --done` and stop before starting another round.
- If `position:` is unchanged, run the printed steps without calling `fovea next --done`.
- Print reports unaltered at top level (session rules: tables). Never merge.
