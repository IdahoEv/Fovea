Repair (**Quick mode**): run interactively in this session; do not delegate the discussion to a subagent.

1. Read `$dir/r$round-*.md` and `$dir/ledger.md` (if present). Present every open finding at once in the structured findings table (`${CLAUDE_PLUGIN_ROOT}/assets/skills/github-review-procedure/SKILL.md`), with your analysis and recommendation for each.
2. Stop and wait for the user to say what to do with each finding. Do **not** use `AskUserQuestion` — the user will reply in free text.
3. Apply the chosen fixes, update `$dir/ledger.md` (`fixed`, `dismissed`, `deferred`), and file each deferred finding under the project's bookkeeping rule.
4. Run the project's formatter, linter, type checker and fast tests (`${CLAUDE_PLUGIN_ROOT}/assets/skills/github-review-procedure/SKILL.md`); never skip or weaken a test.
5. If files changed, commit with this session's attribution after showing the proposed commit message and getting approval (unless already authorized by the cycle).