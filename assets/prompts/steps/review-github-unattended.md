Wait for the first review: run `${CLAUDE_PLUGIN_ROOT}/assets/skills/github-review-procedure/github-review-poll.sh` in the background, then act on its exit code:

- **0** — review activity: run `/github-review-comments automatically` with `--max-rounds $rounds`. It commits, pushes, posts and re-requests review each round with no prompts.
- **3** — reviewer sign-off with no unresolved threads: stop with reason "reviewer sign-off"; the unattended stop procedure records the round accepted.
- **any other exit** — stop and report: take the reason for that exit from the `github-review-comments` exit table, report the exit code and message, and launch no repair agent.

Every stop runs the `github-review-comments` unattended stop procedure, naming the stop reason. After an acceptance stop ("reviewer sign-off" or "no valid fixes"), run this step's `fovea next --done` command before the procedure raises its `--attn` request, which `--done` would otherwise clear.
