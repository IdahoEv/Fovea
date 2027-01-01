Fetch unresolved PR review comments (people's and bots' included): do not request a review and do not poll.

1. Open a PR with `/open-pr` if there is none.
2. Run `fovea phase --review G next --session $session`.
3. Use `${CLAUDE_PLUGIN_ROOT}/assets/skills/github-review-procedure/SKILL.md` to fetch all unresolved review threads and review-body findings. Save them verbatim, with comment `databaseId`, thread `id` and review `id`, to `$dir/r$round-comments.md`. If none remain, run `fovea phase --review G ok --session $session`, report no unresolved comments, and stop.