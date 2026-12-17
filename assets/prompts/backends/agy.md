# agy backend adapter (M1b)

Fovea's commands are written for Claude Code. On agy, your wrapper skill (`skills/<name>/SKILL.md` under agy's config directory, written by `fovea install`) points at the command's `SKILL.md`; read that and apply this table.

## Construct map

| Construct | agy behavior |
| --- | --- |
| `fovea prompt <command>` | Run as written in step 1 with `--tool agy` the first time (later calls pass `--session <id>`). Stop if it exits non-zero. |
| `fovea phase` | Run as written. |
| `fovea:<agent>` | Start a subagent that reads `<fovea_root>/agents/<agent>.md`, its skills and this adapter. |
| `${CLAUDE_PLUGIN_ROOT}` | Replace with `<fovea_root>`. |
| `AskUserQuestion` | Ask in plain text with the full proposal, end the turn, and wait. Never assume approval. |
| `ListAgents` | Use `fovea list`, worktrees and open PRs; say sessions on other agents weren't checked. |
| `claude agents` | Use `fovea list`. |
| `Co-Authored-By` | Use the project's configured agy attribution; otherwise follow the AI disclosure default. |

## Sandbox writes

Fovea writes records under `${FOVEA_STATE_DIR:-${XDG_STATE_HOME:-~/.local/state}/fovea}/` and still writes each repo's git dir (`info/exclude`); `fovea install` records permission grants for that root and the git dirs of the Fovea clone and the owner's configured repos, and agy launches need `--add-dir` for those paths (terminal sandbox). If a `fovea` command still fails with `EPERM`, `EROFS`, `ENOENT`, `FileNotFoundError`, "Operation not permitted", "Read-only file system" or "No such file or directory" for a path under `${FOVEA_STATE_DIR:-${XDG_STATE_HOME:-~/.local/state}/fovea}/` or inside a repo git dir (a `.git` directory — a repo the owner added after the last `fovea install` is not allowlisted yet), rerun that exact command with the sandbox bypass your harness offers, once, and report it. Never skip the record write.
