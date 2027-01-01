Repair (**Slow mode**): run interactively in this session; do not delegate the discussion to a subagent.

1. Read `$dir/r$round-*.md` and `$dir/ledger.md` (if present). Work through the open findings one by one:
   - Show the file, line, source/author, finding, code context, your analysis and recommendation.
   - Run `fovea phase --attn --cause question --request "How should we handle <file:line>?" --session $session`, then ask via `AskUserQuestion` (Fix / Dismiss or Disagree / Defer / Reply or Mark Resolved for GitHub / Skip). Run `fovea phase --ok --session $session` after each answer.
   - Apply accepted fixes, run validation on changed files, and update `$dir/ledger.md` (`fixed`, `dismissed`, `deferred`). File each deferred finding under the project's bookkeeping rule.
2. Once all findings are handled, run the fast tests; never skip or weaken a test.
3. If files changed, commit with this session's attribution after showing the proposed commit message and getting approval (unless already authorized by the cycle).