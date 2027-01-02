---
name: local-review-cycle
description: Run the declared cycle's local review loop to its round limit
argument-hint: "[base] [quickly|slowly] [unattended] [--rounds N] [--narrow]"
---

# Local Review Cycle

Runs the local review loop from the project's declared cycle to its round limit (committing locally, never pushing). Manual rounds count against `max_rounds`, but the limit never blocks one you ask for. Moves the cycle position only when this command matches the current step.

```text
/local-review-cycle                       # local review loop to its declared limit
/local-review-cycle quickly               # Quick mode repair (all findings at once)
/local-review-cycle slowly                # Slow mode repair (interactive one-by-one)
/local-review-cycle unattended            # ignore configured stop steps for this run
/local-review-cycle origin/main --rounds 2
/local-review-cycle <sha> --narrow        # narrowed design-and-correctness pass
```

**Step 1 — load Fovea context.** Run `fovea prompt local-review-cycle` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the session rules and settings it prints.

**Step 2 — plan on the declared cycle.** Run:

```bash
fovea review-plan local-review-cycle --session <id> [--base <ref>] [--rounds <N>] [--mode quick|slow] [--unattended] [--narrow]
```

Map `quickly`/`--quick` to `--mode quick`, `slowly`/`--slow` to `--mode slow`, `unattended`/`--unattended` to `--unattended`, and a positional ref to `--base <ref>`.

**Step 3 — follow the plan.** Execute the printed steps in order:
- Never read the diff yourself during review; fresh read-only reviewers collect findings and `fovea:review-triage-agent` triages (and repairs in default mode).
- If `position:` matches the current step, advance each completed step with its `fovea next --done` command until the local loop exits.
- If `position:` is unchanged, run the printed steps without calling `fovea next --done`.
- Print reports unaltered at top level (session rules: tables). Never push or merge.
