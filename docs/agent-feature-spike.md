# Codex and agy support for the ADR-0009 features

Run 2026-12-18 with `codex-cli 0.179.0` (`codex exec --subagents`) and `agy 1.6.0` (`agy -p`), each given one probe prompt with unique tokens (`ALPHA-7`, `BETA-9`, `GAMMA-1`, `DELTA-2`). Evidence is the agent's own report of the tool it called plus the returned token; no run was watched interactively. A feature with no exercising run is **unverified** and stays out of `features.yaml`.

| Feature | Codex | agy |
|---|---|---|
| `subagent` | Yes: `collaboration.spawn_agent` returned `ALPHA-7` | Yes: `invoke_subagent` returned `ALPHA-7` |
| `nested-subagent` | Yes: spawned agent spawned a child, `BETA-9` relayed up | Yes: same, `BETA-9` relayed up |
| `parallel-subagents` | Yes: two agents ran concurrently (`GAMMA-1`, `DELTA-2`; `list_agents` showed both running) | Yes: launched in one turn, replies 1 s apart |
| `background-wait` | No: `exec` + explicit `wait` only; no wake on exit | Yes: `run_command` backgrounded `sleep 2`; a `<SYSTEM_MESSAGE>` woke the turn (only a 2 s command in print mode; poll-length waits untested) |
| `ask-user` | Unverified: `request_user_input_async` is declared; not answered in non-interactive `exec` | Unverified: `ask_question` is declared; not answered in print mode |
| `session-list` | Unverified: `list_agents` lists subagents of this thread, not other sessions | No: `manage_subagents` lists only this conversation's subagents |
| `session-launch` | Unverified: needs the launcher (herdr) interactively | Unverified: same |
| `plan-gate` | Unverified: no interactive run | Unverified: `--mode plan` exists; not run |
| `session-close` | Unverified | Unverified |
| `phase-display` | Unverified: Fovea records update; no run inspected the agent UI | Unverified: same |

## Recommendation

| Command | Codex | agy | Missing |
|---|---|---|---|
| `/local-review-cycle` (`subagent`, `nested-subagent`) | Can run | Can run | Not run end to end; reviewer fan-out on each agent is untested beyond the probes |
| `/github-review-comments` (`subagent`) | Can run | Can run | Same |

`/project-review`, `/project-review-apply` and `/prompt-audit` stay Claude-only (M2). Codex needs `multi_agent` on (the default in 0.179.0).
