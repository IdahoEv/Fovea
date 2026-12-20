# Codex backend adapter (M1b)

Fovea's commands are written for Claude Code. On Codex, your wrapper skill (`${CODEX_HOME:-~/.codex}/skills/<name>/SKILL.md`, written by `fovea install`) points at the command's `SKILL.md`; read that and apply this table.

## Construct map

| Construct | Codex behavior |
| --- | --- |
| `fovea prompt <command>` | Run as written in step 1 with `--tool codex` the first time (later calls pass `--session <id>`). Stop if it exits non-zero. |
| `fovea phase` | Run as written. |
| `fovea:<agent>` | Spawn a subagent with `collaboration.spawn_agent` (it may spawn its own; several may run at once; `collaboration.list_agents` shows them) that reads `<fovea_root>/agents/<agent>.md`, its skills and this adapter. |
| `${CLAUDE_PLUGIN_ROOT}` | Replace with `<fovea_root>`. |
| `AskUserQuestion` | Ask in plain text with the full proposal, end the turn, and wait. Never assume approval. |
| `ListAgents` | Use `fovea list`, worktrees and open PRs; say sessions on other agents weren't checked. |
| `claude agents` | Use `fovea list`. |
| `Co-Authored-By` | Use the project's configured Codex attribution; otherwise follow the AI disclosure default. |

## Features

Verified in real runs: `subagent`, `nested-subagent`, `parallel-subagents`. A background command (`exec`) is collected with an explicit `wait`; Codex is not woken when it finishes, so `background-wait` stays unavailable and the fallback applies.

## Sandbox writes

Fovea writes records under `${FOVEA_STATE_DIR:-${XDG_STATE_HOME:-~/.local/state}/fovea}/`; `fovea install` allowlists that root and the git dirs of the Fovea clone and the owner's configured repos in Codex `writable_roots`. If a `fovea` command still fails with `EPERM`, `EROFS`, "Operation not permitted" or "Read-only file system", rerun that exact command with the sandbox bypass your harness offers (escalated permissions), once, and report it. Never skip the record write.
