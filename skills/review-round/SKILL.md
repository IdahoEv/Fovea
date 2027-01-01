---
name: review-round
description: Run one full review round across all reviewers in the project's declared cycle
argument-hint: "[base] [quickly|slowly] [--narrow]"
---

# Review Round

Runs one full round of every review loop in the project's declared cycle. Manual rounds count against `max_rounds`, but the limit never blocks a round you ask for. Moves the cycle position only when this command matches the current step.

```text
/review-round                       # one full round of all declared review loops
/review-round quickly               # Quick mode repair
/review-round slowly                # Slow mode repair
/review-round origin/main --narrow  # narrowed design-and-correctness local pass
```

**Step 1 — load Fovea context.** Run `fovea prompt review-round` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the session rules, provider modules and settings it prints.

**Step 2 — plan on the declared cycle.** Run:

```bash
fovea review-plan review-round --session <id> [--base <ref>] [--mode quick|slow] [--narrow]
```

Map `quickly`/`--quick` to `--mode quick`, `slowly`/`--slow` to `--mode slow`, and a positional ref to `--base <ref>`.

**Step 3 — follow the plan.** Execute the printed steps for this single round:
- If `position:` matches the current step, advance the matching round's steps with `fovea next --done` until `fovea next` reports `review run complete`, then run any remaining printed non-matching loop(s) once without calling `fovea next --done`.
- If `position:` is unchanged, run the printed steps without calling `fovea next --done`.
- Print triage and final reports unaltered at top level (session rules: tables). Never merge.
