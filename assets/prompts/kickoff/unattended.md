
## Unattended review

This machine runs review unattended; do not pause for approval until the PR is ready.

1. Local review and PR: for a chain, follow the chain steps above. Otherwise, once the acceptance criteria are met and the tests pass, commit, run `/local-review-cycle`, then run `/open-pr` yourself, without pausing.
2. Wait for the first review: run `${CLAUDE_PLUGIN_ROOT}/assets/skills/github-review-procedure/github-review-poll.sh`. Act on its exit code:
   - **0** — review activity: run `/github-review-comments automatically`. It commits, pushes, posts and re-requests review each round with no prompts, up to `reviews.github.max_rounds`.
   - **3** — reviewer sign-off with no unresolved threads: run `fovea phase --review G ok --session <id>`, then stop at the final report (step 3) with reason "reviewer sign-off".
   - **any other exit** — stop and report its exit code and message. Launch no repair agent.
3. When it stops, print its single results table covering every local and GitHub round, then wait for the owner's approval of the PR. Do not merge.
