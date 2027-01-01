Then answer the $names review:

1. Push. If the push fails, post nothing, run `fovea phase --attn --cause question --request "Push failed: <error>" --session $session`, and stop without `--done`.
2. Post the agent's planned GitHub actions in order, bodies exactly as planned, using the snippets under "Handle Each Option" in `${CLAUDE_PLUGIN_ROOT}/assets/skills/github-review-procedure/SKILL.md` and each provider module's resolution workaround. Confirm each resolution and report every failure.
3. Record the round, counting only the GitHub-source findings in `$dir/r$round-*.md`: `fovea phase --review-summary G --fixed <n> --dismissed <n> --deferred <n> --session $session`.
4. $request
