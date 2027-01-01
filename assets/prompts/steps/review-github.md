GitHub review `$review`, round $round of $max_rounds: collect findings and fix nothing.

1. Push, and open a PR with `/open-pr` if there is none. A first review is coming if `/open-pr` requested it (`reviews.$review.request` is not false and `reviews.$review.trigger` is `request`) or the trigger is `push` or `open`. If none is coming, pause and say so.
2. Run `${CLAUDE_PLUGIN_ROOT}/assets/skills/github-review-procedure/github-review-poll.sh` in the background and act on its exit:
   - **0** — review activity: run `fovea phase --review G next --session $session`, then collect as below.
   - **3** — reviewer sign-off with no unresolved threads: run `fovea phase --review G next --session $session`, then `fovea phase --review G ok --session $session`, and record the sign-off as the findings.
   - **any other exit** — `fovea phase --attn --cause question --request "<exit code and message>" --session $session`, then ask.
3. Fetch the unresolved threads and review-body findings as in "Fetch Unresolved Review Comments" and "Fetch review-body findings" of `${CLAUDE_PLUGIN_ROOT}/assets/skills/github-review-procedure/SKILL.md`. Save them verbatim, with comment `databaseId`, thread `id` and review `id`, to `$dir/r$round-$review.md`.
