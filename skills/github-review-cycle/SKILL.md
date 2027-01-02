---
name: github-review-cycle
description: Run the declared cycle's GitHub review loop to its round limit
argument-hint: "[quickly|slowly] [unattended] [--rounds N]"
---

# GitHub Review Cycle

Runs the GitHub review loop from the project's declared cycle to its round limit. Opens a PR with `/open-pr` if none exists, requests a review if none is waiting, polls, triages, repairs, pushes and replies. Manual rounds count against `max_rounds`, but the limit never blocks one you ask for. Moves the cycle position only when this command matches the current step.

```text
/github-review-cycle                # GitHub review loop to its declared limit
/github-review-cycle quickly        # Quick mode repair (all findings at once)
/github-review-cycle slowly         # Slow mode repair (interactive one-by-one)
/github-review-cycle unattended     # ignore configured stop steps for this run
/github-review-cycle --rounds 2     # explicit round cap
```

**Step 1 — load Fovea context.** Run `fovea prompt github-review-cycle` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the session rules, provider modules and settings it prints.

**Step 2 — plan on the declared cycle.** Run:

```bash
fovea review-plan github-review-cycle --session <id> [--rounds <N>] [--mode quick|slow] [--unattended]
```

Map `quickly`/`--quick` to `--mode quick`, `slowly`/`--slow` to `--mode slow`, and `unattended`/`--unattended` to `--unattended`.

**Step 3 — follow the plan.** Execute the printed steps in order:
- If `position:` matches the current step, advance each completed step with its `fovea next --done` command until the GitHub loop exits.
- If `position:` is unchanged, run the printed steps without calling `fovea next --done`.
- Print reports unaltered at top level (session rules: tables). Never merge.
