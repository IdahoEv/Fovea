---
name: land
description: The normal end of a workstream. Sequences two commands and adds no logic of its own. Run from the PR's worktree.
---

# Land the PR: merge, then finalize

The normal end of a workstream. Sequences two commands and adds no logic of its own. Run
from the PR's worktree.

**Step 1 — load Fovea context.** Run `fovea prompt land` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the session rules, provider modules, and settings it prints; settings it prints override numbers written below.

1. Follow `${CLAUDE_PLUGIN_ROOT}/skills/merge/SKILL.md` in full (`merge-run.sh` and its
   exit-code handling), except its exit-0 "Stop": here a merge continues to step 2.
2. **Merged** (exit 0): follow `${CLAUDE_PLUGIN_ROOT}/skills/finalize/SKILL.md` in full. It
   removes this worktree and ends the session, so relay the `merge-run.sh` line first, then
   run it.
3. **Not merged** (any other exit): relay the stop reason as the merge skill directs and
   stop. Do not run `/finalize`.
