
## Unattended review

This machine runs review unattended; do not pause for approval until the PR is ready.

1. Local review and PR: for a chain, follow the chain steps above. Otherwise, once the acceptance criteria are met and the tests pass, commit, run `/local-review-cycle`, then run `/open-pr` yourself, without pausing.
2. Wait for the first review: run `${CLAUDE_PLUGIN_ROOT}/assets/skills/github-review-procedure/github-review-poll.sh` in the background, then act on its exit code:
   - **0** — review activity: run `/github-review-comments automatically`. It commits, pushes, posts and re-requests review each round with no prompts, up to `reviews.github.max_rounds`.
   - **3** — reviewer sign-off with no unresolved threads: start and close the round with `fovea phase --review G next --session <id>`, then `fovea phase --review G ok --session <id>`, then stop with reason "reviewer sign-off".
   - **any other exit** — stop and report: take the reason for that exit from the `github-review-comments` exit table, report the exit code and message, and launch no repair agent.
3. Every stop runs the `github-review-comments` unattended stop procedure, which resets the round counter and raises an `--attn` request naming the stop reason. Then print the single results table covering every local and GitHub round, and wait for the owner's approval of the PR. Do not merge.
