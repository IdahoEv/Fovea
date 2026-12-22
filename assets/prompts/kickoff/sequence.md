
## Sequence

1. Present your plan, then wait (`fovea phase --attn --cause plan-approval --request "Approve the plan for <ticket>?"`). Plan approval authorizes everything below; no further approval is needed for commits or pushes.
2. After approval run `fovea phase WIP`, then do not pause for approval (a chain follows the Chain workflow block above instead): implement until the acceptance criteria are met; commit; run `/local-review-cycle`; push and run `/open-pr`; then the remote review cycle (`/open-pr` requests the first review when the review entry's `reviews.<name>.request` is not false and `reviews.<name>.trigger` is `request`; `/github-review-comments` re-requests after each round unless that trigger is `push` or `open` or `request` is false; with a `push` trigger the bot reviews every push on its own, with an `open` trigger it reviews only when the PR opens, and with `request: false` fovea sends no requests: wait for the bot's own reviews only when the trigger is `push` or `open`, and otherwise report that no review will come).
3. Stop before merge. The owner evaluates and merges (`/land`).
4. If any step fails or a decision is needed, pause (`fovea phase --attn --cause question --request "<what failed or needs deciding>"`), say what failed, and ask. No improvised workaround.
