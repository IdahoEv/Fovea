# Local review recall and precision, 2026-10-30 to 2026-12-27

**Local review matched 50 of 362 valid Copilot findings (14%), against 22 of 145 (15%) in the 2026-11-17 baseline. Triage dismissed 648 of 1,912 local findings (34%). GitHub findings were not logged for every PR.**

No review change shows a recall gain that these samples can separate from noise.

## Logging

| Repo | PRs with Copilot findings | Fully logged | Findings logged |
| --- | --- | --- | --- |
| Fovea | 49 | 30 | 147 / 267 |
| Kardashev | 33 | 24 | 90 / 118 |
| dotfiles | 55 | 39 | 183 / 235 |
| Scratch, KardashevTelemetry | 3 | 1 | 1 / 3 |

Follow-up: #247.

## Recall

93 PRs had both sources. Of the 362 valid findings, 326 were valid by logged outcome, 27 by a later commit to the file, and 9 by GitHub thread state.

| Miss theme | Missed / valid |
| --- | --- |
| Logic on edge input | 68 / 78 |
| State, concurrency, lifecycle | 53 / 64 |
| Incomplete propagation, no consumer | 49 / 57 |
| Invocation and environment assumptions | 32 / 35 |
| Error and failure paths | 31 / 35 |
| Docs or command contract drift | 28 / 32 |
| Doc claim not checked | 14 / 14 |
| Stale generated manifest | 11 / 11 |
| Security | 11 / 14 |
| Test gaps, prompt defect, other | 15 / 22 |

Of 257 misses with a checkable commit, 193 (75%) were in code the reviewers had seen; the other 55 of 312 are unverified. The baseline reported 108 of 123 (88%).

The baseline recorded its recurring themes without counts: error paths, invocation context, new fields with no consumer, stale manifest, docs/command contract drift and unchecked design-doc claims. All six still recur.

## Precision

| Reviewer | Dismissed / raised |
| --- | --- |
| correctness | 287 / 1,050 (27%) |
| architecture | 224 / 530 (42%) |
| prompt | 60 / 178 (34%) |
| robustness | 27 / 174 (16%) |
| dotfiles-safety | 27 / 116 (23%) |
| repo-specific (game code) | 40 / 73 (55%) |
| supply-chain, test-fixture-cost, security, security-code, design, manager | 26 / 60, each under 20 |

A finding raised by two reviewers counts for both. Follow-up: #248.

By theme, from a random sample of 400 local findings, drawn from the 808 that had claim text before review cycles were counted separately (1,069 of 1,912 have text now):

| Theme | Dismissed / sampled |
| --- | --- |
| Docs or command contract drift | 28 / 87 |
| State, concurrency, lifecycle | 20 / 57 |
| Test gaps | 11 / 42 |
| Other (mostly design and duplication) | 17 / 40 |
| Logic on edge input | 17 / 39 |
| Incomplete propagation | 9 / 28 |
| Prompt defect | 8 / 25 |
| Error paths | 7 / 24 |
| Doc claim not checked | 6 / 24 |
| Invocation, security, manifest (each under 20) | 10 / 34 |

## Before and after each change

By date of the PR's local review.

| Period (changes now in effect) | Recall | Dismissed | Misses outside reviewed code, of those checked |
| --- | --- | --- | --- |
| to 11-18 (none) | 23 / 162 (14%) | 441 / 971 (45%) | 20 / 103 |
| 11-18 to 11-23 (prompt fixes) | 6 / 37 (16%) | 44 / 126 (35%) | 6 / 18 |
| 11-23 to 12-10 (retrieval, final-HEAD review) | 4 / 41 (10%) | 37 / 282 (13%) | 10 / 33 |
| from 12-10 (full diff every round) | 17 / 122 (14%) | 126 / 533 (24%) | 28 / 103 |

## Limits

- The two middle periods are too small to compare recall.
- Period is confounded with repo: all but one valid finding in the last one is from Fovea.
- Claim text survives for 48% of logged local findings before 11-18, 81–90% from 11-18 to 12-10, and 62% after. 21 PRs with none are excluded. On the 87 PRs with complete logged text, recall is 46 / 333 (14%).
- From 11-23, candidate matches include raw reviewer output recovered from transcripts, which favors later recall.
- 26 PRs with Copilot findings had no local review in the legacy log or transcripts and are excluded; Fovea's own log shows a local review for at least 4 of them.
- 88 local findings have no triage verdict and count as not dismissed. Without the 87 of them not marked rejected, 648 of 1,825 (36%) were dismissed.
- One model judged themes and matches from truncated claims, matching within one file. A recheck of 10 matches and 10 misses disputed one of each.
- 62 unreadable log lines were skipped.

## Rerun

Raw inputs and judgments stay local because they quote a private repo. With them in `$DATA`:

```bash
python3 fetch.py --repo OWNER/NAME --since 2026-10-30 --until 2026-12-28 --out $DATA/github --dotfiles-lib $LIB
python3 worklist.py --data $DATA --dotfiles-lib $LIB   # then judge worklist.md into judgments.txt
python3 report.py --data $DATA --dotfiles-lib $LIB --out . --repos $CHECKOUTS   # with no local_themes.txt, writes local_sample.md
# code local_sample.md into local_themes.txt, one "<key> <theme code>" per line, then run again
python3 report.py --data $DATA --dotfiles-lib $LIB --out . --repos $CHECKOUTS
```
