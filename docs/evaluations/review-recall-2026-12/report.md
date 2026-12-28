# Local review recall and precision, 2026-10-30 to 2026-12-27

**Local review matched 50 of 362 valid Copilot findings (14%), against 22 of 145 (15%) in the 2026-11-17 baseline. Triage dismissed 525 of 1,651 local findings (32%). GitHub findings were not logged for every PR.**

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

93 PRs had both sources. Of the 362 valid findings, 326 were valid by logged outcome, 27 by a later commit to the file, and 9 from the claim text alone.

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

248 of 312 misses (79%) were in code the reviewers had seen.

## Precision

| Reviewer | Dismissed / raised |
| --- | --- |
| correctness | 257 / 954 (27%) |
| architecture | 191 / 474 (40%) |
| prompt | 59 / 171 (35%) |
| robustness | 27 / 159 (17%) |
| dotfiles-safety | 24 / 109 (22%) |
| repo-specific (game code) | 38 / 69 (55%) |
| supply-chain, test-fixture-cost, security, security-code, design, manager | 26 / 57, each under 20 |

A finding raised by two reviewers counts for both. Follow-up: #248.

By theme, from a random sample of 400 local findings:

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

| Period (changes now in effect) | Recall | Dismissed | Misses outside reviewed code |
| --- | --- | --- | --- |
| to 11-18 (none) | 23 / 162 (14%) | 362 / 852 (42%) | 20 / 139 |
| 11-18 to 11-23 (prompt fixes) | 6 / 37 (16%) | 44 / 119 (37%) | 6 / 31 |
| 11-23 to 12-10 (retrieval, final-HEAD review) | 4 / 41 (10%) | 18 / 216 (8%) | 7 / 37 |
| from 12-10 (full diff every round) | 17 / 122 (14%) | 101 / 464 (22%) | 31 / 105 |

## Limits

- The two middle periods are too small to compare recall.
- Period is confounded with repo: the last one is all Fovea.
- Claim text survives for 48% of logged local findings before 11-18, 81–90% from 11-18 to 12-10, and 62% after. 21 PRs with none are excluded. On the 87 PRs with complete logged text, recall is 46 / 333 (14%).
- From 11-23, candidate matches include raw reviewer output recovered from transcripts, which favors later recall.
- 26 PRs with Copilot findings had no local review recorded and are excluded.
- One model judged themes and matches from truncated claims, matching within one file. A recheck of 10 matches and 10 misses disputed one of each.
- 62 unreadable log lines were skipped.

## Rerun

Raw inputs and judgments stay local because they quote a private repo. With them in `$DATA`:

```bash
python3 fetch.py --repo OWNER/NAME --since 2026-10-30 --until 2026-12-28 --out $DATA/github --dotfiles-lib $LIB
python3 worklist.py --data $DATA --dotfiles-lib $LIB   # then judge into judgments.txt and local_themes.txt
python3 report.py --data $DATA --dotfiles-lib $LIB --out . --repos $CHECKOUTS
```
