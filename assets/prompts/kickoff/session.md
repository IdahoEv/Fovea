Working on {ref} in this worktree. Branch `{branch}` is checked out.
{chain_line}
**Step 1 — load Fovea context.** Run `fovea prompt kickoff` and follow what it prints (it also links this session to the workstream and prints your `session_id`). If it exits non-zero, stop and report its message.

{tickets}

**Step 2 — follow the cycle.** If step 1 reported an unlinked role in this workstream worktree, link as lead (`fovea takeover --here --session <id>`) first. Then run `fovea next --session <id>` and do what it prints. After each step, run the `fovea next --done` command it gave, which prints the following step, until it reports `cycle complete`.

Never merge. If a step fails or a decision is needed, pause (`fovea phase --attn --cause question --request "<what failed or needs deciding>" --session <id>`), say what failed, and ask. No improvised workaround.
