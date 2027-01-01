# Dismissed architecture findings

The brief changed, but the replay did not show the change works: the third acceptance criterion of the ticket is **not met**.

## Why findings were dismissed

224 of 530 logged architecture findings were dismissed. All verdicts and class labels are model judgements, not human ones.

| Class | Meaning | Dismissed | Share |
|---|---|---|---|
| deliberate | chosen by ticket, plan, ADR or convention | 53 | 24% |
| no-present-failure | speculative or future-only | 46 | 21% |
| guarded | already handled, tested or factually wrong | 34 | 15% |
| cost | fix costs more than the impact | 27 | 12% |
| style | style, naming or placement | 21 | 9% |
| duplication | small, little drift risk | 20 | 9% |
| out-of-scope | deferred, outside the ticket or pre-existing | 20 | 9% |
| other | none of the above | 3 | 1% |

## Replay of a stricter brief

The first revision told the lens to drop a finding in any of five cases. Twelve PRs had a saved first-round report to serve as the old arm; a Sonnet triager judged both arms without being told which was which.

| Brief | Raised | Dismissed | Share | Fixed findings found |
|---|---|---|---|---|
| saved reports | 37 | 19 | 51% | 13 |
| strict | 15 | 1 | 7% | 2 |

The old brief was then rerun under the same Sonnet setup as a control. Seven of 12 runs returned no structured output (cause not investigated). On the other five:

| Brief | Raised | Dismissed share | Saved fixed findings re-found |
|---|---|---|---|
| old, rerun | 16 | 0% | 0 of 3 |
| strict | 8 | 0% | 0 of 3 |

## What shipped

The committed brief is softer than the replayed one: only "deliberate or out of scope" and "already handled" still drop a finding outright; the other cases are weighed. **It has not been replayed.**

## Limits

- The saved reports came from other models and setups, so the first table mixes the brief's effect with the model's.
- The control found none of the saved fixed findings either, so one run per side cannot separate a lost finding from sampling noise.
- The Sonnet triager dismissed none of the control's findings, so it may be unable to show a falling dismissed share.
- The judges were not blind: saved lines used `Critical|High|Medium|Low` severities and new ones `critical|major|minor`, which shows the arm.
- The fixed findings were logged from the same first-round reviews as the saved reports, so the saved arm's count is not a measure of recall.
- The fixed findings can include round 1 of a later review cycle on the same branch, whose code the replayed commit may not hold.
- "Fixed" means the reviewing session changed code, not that the finding was right.
- Only 12 of 54 replayable PRs had a first-round report. Only PRs with a dismissed architecture finding were eligible, which likely raises the saved arm's dismissed share.

## Reproduce

`classify.py` rebuilds `classes.csv`; `replay.py` writes `replay.csv`; `calibrate.py` checks a triager against logged verdicts. All need the private recall data, which is not committed.

`replay.csv` came from the brief at commit `dc5b21d`; pass that file with `--brief`. Lens output is cached by `--tag`, not by brief content, so any other brief needs a new `--tag`.
