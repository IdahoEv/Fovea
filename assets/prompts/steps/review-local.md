Local review `$review`, round $round of $max_rounds: collect findings and fix nothing. $scope

1. Fetch origin. The tree must be clean; if the branch is behind BASE `$base`, merge it in first.
2. In round 1, run the fast test suite as a baseline and `fovea phase --plan-reviews --session $session`. Every round, run `fovea phase --review local $round --session $session`.
3. Select lenses and launch fresh read-only reviewers as in "Discover and select lenses" and step 2 of "Review and triage" in `${CLAUDE_PLUGIN_ROOT}/assets/skills/local-review-cycle-procedure/SKILL.md`, with BASE `$base`, the `reviews.$review.*` settings (`--review $review` for `fovea run-reviewer`), and `$dir/ledger.md`, if it exists, as the already-triaged findings. Do not read the diff yourself.
4. Save every reviewer's findings, verbatim and labelled by reviewer, to `$dir/r$round-$review.md`; say so there if no lens matched or nothing was found. A reviewer that failed or timed out found nothing to save: retry it once, then run `fovea phase --attn --cause question --request "<reviewer> failed" --session $session`, ask, and do not run `--done`.
