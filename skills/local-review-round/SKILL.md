---
name: local-review-round
description: Run one full local review round on the current branch
argument-hint: "[base] [quickly|slowly] [--narrow]"
---

# Local Review Round

Runs one full local review, triage and repair round (committing locally, never pushing). Runs a full review by default; pass `--narrow` for a design-and-correctness-only pass. Manual rounds count against `max_rounds`, but the limit never blocks a round you ask for. Moves the cycle position only when this command matches the current step.

```text
/local-review-round                       # one full local review round
/local-review-round quickly               # Quick mode repair
/local-review-round slowly                # Slow mode repair
/local-review-round <sha> --narrow        # narrowed design-and-correctness pass
```

**Step 1 — load Fovea context.** Run `fovea prompt local-review-round` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the session rules and settings it prints.

**Step 2 — plan on the declared cycle.** Run:

```bash
fovea review-plan local-review-round --session <id> [--base <ref>] [--mode quick|slow] [--narrow]
```

Map `quickly`/`--quick` to `--mode quick`, `slowly`/`--slow` to `--mode slow`, and a positional ref to `--base <ref>`.

**Step 3 — follow the plan.** Execute the printed steps for this single round:
- Never read the diff yourself during review; fresh read-only reviewers collect findings and `fovea:review-triage-agent` triages (and repairs in default mode).
- If `position:` matches the current step, advance this round's steps with `fovea next --done` and stop before starting another round.
- If `position:` is unchanged, run the printed steps without calling `fovea next --done`.
- Print reports unaltered at top level (session rules: tables). Never push or merge.
