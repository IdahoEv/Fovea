Then answer the `$review` review:

1. Push. Post nothing if the push fails.
2. Post the agent's planned GitHub actions in order, bodies exactly as planned, using the snippets under "Handle Each Option" in `${CLAUDE_PLUGIN_ROOT}/assets/skills/github-review-procedure/SKILL.md` and each provider module's resolution workaround. Confirm each resolution and report every failure.
3. Record the round: `fovea phase --review-summary G --fixed <n> --dismissed <n> --deferred <n> --session $session`.
4. If you pushed and another round remains, run `fovea request-review`, unless `reviews.$review.request` is false or `reviews.$review.trigger` is `push` or `open`.

No new review comes if you pushed nothing, the trigger is `open`, or `request` is false with the `request` trigger: then add `--clean`.
