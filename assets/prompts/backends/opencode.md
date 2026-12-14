# OpenCode backend adapter

Fovea's commands are written for Claude Code. On OpenCode, read the command's `SKILL.md` from the path in your wrapper (or from step 2's path when a kickoff names it), follow the run protocol below, then apply this table to every Claude construct it uses. `fovea prompt <command>` checks the features the command needs before you start.

## Run protocol

1. `<fovea_root>` is the clone named in your wrapper. Read agents from `<fovea_root>/agents/<name>.md` and procedure skills from `<fovea_root>/assets/skills/<name>/SKILL.md` (OpenCode's `skills` config already points at `assets/skills/`).
2. When a kickoff or command names a command as `/<name>` (for example `/local-review-cycle` or `/github-review-comments`), read `<fovea_root>/skills/<name>/SKILL.md` and follow it. That file is the command. Never substitute a same-named command, skill, or script from another source — a global skills directory, a plugin, or an installed skill.
3. Project `AGENTS.md`, `CLAUDE.md`, kickoff text and test instructions remain authoritative. Report every check as passed, failed, or not run with its reason.
4. Before governor, groom, or pick selection, run `opencode session list --format json` in each candidate worktree, `git worktree list`, and inspect open PRs (or run `fovea list`). Treat recorded workstreams as taken even if their sessions are absent.
5. New workstream sessions are root sessions on the shared server. `fovea start` / `fovea discuss` open either an interactive TUI (`opencode --session <id> --prompt <kickoff>`) or a headless run (`opencode run`); the launch message states which. There is no plan-mode gate.
6. Approval gates follow the launch target stated in your kickoff. If no target is stated (hand-started, or resumed via `open=`), you are interactive only in an owner-present TUI: use the `question` tool there, and the headless `[!]` path anywhere else. In an interactive session, use the `question` tool with the full proposal and wait for its answer. In a headless session, OpenCode cancels the `question` tool, so don't use it: present what needs approval, run `fovea phase --attn --cause <cause> --request "<what to approve>"` (the gate's own instruction names its cause), and end your turn without starting the work. Approval arrives as your next message: the owner opens the session (`opencode --session <id>` in the worktree) or sends `opencode run --session <id> '<approval>'`. A cancelled question is never an answer, whatever the cancellation text says. Never self-approve.

## Construct map

| Construct | OpenCode behavior |
| --- | --- |
| `fovea prompt <command>` | Run as written in step 1 with `--tool opencode` the first time (later calls pass `--session <id>`). Stop if it exits non-zero. |
| `fovea phase` | Run as written. Also set the phase prefix on the session title with `session_rename`; nothing synchronizes it automatically. |
| `fovea:<agent>` | Launch a fresh subagent that reads `<fovea_root>/agents/<agent>.md`, every skill in its `skills:` frontmatter, and this adapter. Managers that launch reviewers run as the delegation-capable `workflow-manager` agent; leaf reviewers may be `general`. |
| `${CLAUDE_PLUGIN_ROOT}` | Replace with `<fovea_root>`. |
| `AskUserQuestion` | Use the `question` tool with the full proposal in its question text, except in a launched session (run protocol step 6). Wait for an explicit answer; never assume approval. A subagent has no question tool: it ends its report with the full question; the parent asks, then resumes the subagent with the answer. |
| `ListAgents` | Use `fovea list`, plus `opencode session list --format json` per worktree and open PRs. |
| `ExitWorktree` | Use `session_move` for deliberate relocation; a governor never moves out of its primary checkout. |
| `/add-dir` | Ask the user to make the directory available and wait; never work around an unavailable path. |
| `claude agents` | Use `fovea list` and `opencode session list`; tabs are client-scoped, so say what you could not see. |
| `session-label.sh` | Name the session with `session_rename`. |
| `github-review-poll.sh` | Run in the background when available; wait for completion, then follow the command. |
| `Co-Authored-By` | Use the project's configured OpenCode attribution; otherwise follow the AI disclosure default. Never copy Claude attribution. |
| `mcp__shortcut__` | Require the actual Shortcut tools for enrichment, state repair and closure; stop those operations clearly when unavailable. |

## Independent review

Reviewer fan-out needs `experimental.subagent_depth >= 2` and the `workflow-manager` agent (`fovea install` configures both; `fovea prompt` refuses review commands without them). Spawn each selected reviewer as a fresh subagent pointed at its agent file, its skills and this adapter. Claude model aliases (`sonnet`, `auto`) are hints only: inherit the configured OpenCode model and record the model actually used. If nested launches fail, stop with independent review not performed; never open a PR claiming review passed.
