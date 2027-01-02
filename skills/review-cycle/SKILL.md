---
name: review-cycle
description: Run all review loops in the project's declared cycle to their round limits
argument-hint: "[base] [quickly|slowly] [unattended] [--rounds N] [--narrow]"
---

# Review Cycle

Runs every review loop in the project's declared cycle (local, GitHub, and any custom reviews) to its round limit. Moves the cycle position only when this command matches the current step.

```text
/review-cycle                       # all declared review loops to their limits
/review-cycle quickly               # Quick mode repair (all findings presented at once)
/review-cycle slowly                # Slow mode repair (interactive one-by-one)
/review-cycle unattended            # ignore configured stop steps for this run
/review-cycle --rounds 2            # explicit round cap
/review-cycle origin/main --narrow  # narrowed design-and-correctness local pass
```

**Step 1 — load Fovea context.** Run `fovea prompt review-cycle` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the session rules, provider modules and settings it prints.

**Step 2 — plan on the declared cycle.** Run:

```bash
fovea review-plan review-cycle --session <id> [--base <ref>] [--rounds <N>] [--mode quick|slow] [--unattended] [--narrow]
```

Map `quickly`/`--quick` to `--mode quick`, `slowly`/`--slow` to `--mode slow`, `unattended`/`--unattended` to `--unattended`, and a positional ref to `--base <ref>`.

**Step 3 — follow the plan.** Execute the printed steps in order:
- If `position:` matches the current step, advance each completed step with its `fovea next --done` command until the matching review loops finish.
- If `position:` is unchanged, run the printed steps without calling `fovea next --done`.
- Print triage and final reports unaltered at top level (session rules: tables). Never merge.
