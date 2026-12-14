```
░▒▓████████▓▒░    ░░▒▒▒▒▒░░    ░▒▓█▓▒░░▒▓█▓▒░▒▓████████▓▒░░▒▓██████▓▒░
░▒▓█▓▒░         ░▒▒▒▒▒▒▒▒▒▒▒░  ░▒▓█▓▒░░▒▓█▓▒░▒▓█▓▒░      ░▒▓█▓▒░░▒▓█▓▒░
░▒▓█▓▒░        ░▒▒▒▒█████▒▒▒▒░  ░▒▓█▓▒▒▓█▓▒░░▒▓█▓▒░      ░▒▓█▓▒░░▒▓█▓▒░
░▒▓██████▓▒░   ░▒▒▒███████▒▒▒░  ░▒▓█▓▒▒▓█▓▒░░▒▓██████▓▒░ ░▒▓████████▓▒░
░▒▓█▓▒░        ░▒▒▒▒█████▒▒▒▒░   ░▒▓█▓▓█▓▒░ ░▒▓█▓▒░      ░▒▓█▓▒░░▒▓█▓▒░
░▒▓█▓▒░         ░▒▒▒▒▒▒▒▒▒▒▒░    ░▒▓█▓▓█▓▒░ ░▒▓█▓▒░      ░▒▓█▓▒░░▒▓█▓▒░
░▒▓█▓▒░           ░░▒▒▒▒▒░░       ░▒▓██▓▒░  ░▒▓████████▓▒░▒▓█▓▒░░▒▓█▓▒░
```

# Fovea: Stay Focused

## Human Attention Is Your Bottleneck

Fovea is an an agentic development workflow for maximizing your most limited resource:  human attention. When coding with a fleet, keeping your agents unblocked and applying your judgment efficiently is your bottleneck.

## Core Design Principles

- Maximize efficient use of the developer's attention
- Minimize token budget and agent response time
- Generate high-quality, test-backed and reviewed code
- Maintain agent toolset neutrality: work equally well in OpenCode, Claude Code, Codex, and Antigravity
- Optimize parallelism: keep many agents unblocked

## Features

- A predefined ticket -> review -> pr workflow, with worktrees and one agent session leading each ticket
- Commands for every common action, minimizing prompt-authoring time
- Easy-to-read summaries always visible in all session lists
- Tooling to bring the most urgent session to your attention
- Tooling to help you initiate parallel work without generating time-consuming conflicts
- Switch between agents (planned). Out of claude tokens? Continue sessions in Opencode, Codex, or Antigravity with an uninterrupted process

## Glossary

- **Workstream**: a unit of work, usually backed by one or more tickets, intended to result in changes to code, being developed primarily by an AI agent.
- **Session**: an agent session with a context window, for example in Claude Code or OpenCode
- **Worktree**: A Git worktree (branch with a matching local directory). Fovea performs nearly all work in Git worktrees, and every workstream has one

## Install

```sh
uv tool install --editable <clone>   # fovea and fovea-hook into ~/.local/bin, on their own Python 3.13
fovea install                        # OpenCode, Codex and Antigravity wrappers, config, the wm shim
fovea install --check                # rerun the shim check alone
```

Keep `~/.local/bin` ahead of pyenv, asdf and mise `shims` directories on `PATH`; `fovea install` warns when `fovea`, `fovea-hook` or its interpreter resolves through one. On macOS every nested `#!` exec leaks about 1 KB of wired kernel memory until reboot ([pyenv/pyenv#3674](https://github.com/pyenv/pyenv/issues/3674)). A pyenv shim runs 14–16 scripts per call, so each statusline refresh or hook event leaks 15–21 KB and adds about 120 ms.

Budget gate for the installed hot path: `FOVEA_BENCH=1 uv run pytest tests/test_hot_path_budget.py`.

### Other hosts

`fovea list` reads each configured host over `hc exec`. Name hosts as `hc machine ls` does, in `~/.config/fovea/config.yaml`:

```yaml
hosts:
  tower:
    command: /home/me/.local/bin/fovea              # default: fovea
    path: /home/me/.local/bin:/home/me/.opencode/bin:/usr/bin:/bin  # fovea, hc and the agents
    timeout: 8                                       # seconds
```

Each host needs at least one of these keys to be read. A host that can't be read shows its last data as stale. Its herdr core ID and Fovea host ID are bound on first read in `<state-root>/host-bindings.json`; after reinstalling a host, remove its entry there.

### Available Commands

| Command | Purpose |
| --- | --- |
| `/governor` | Create a governor session |
| `/discuss`, `/talk` | Create a discussion/planning session |
| `/pick` | Select a set of parallel-safe tickets |
| `/groom` | Identify unready tickets and groom them interactively |
| `/start <ticket list>`, `/implement` | Launch one or more workstreams, in parallel |
| `/open-pr` | Open a pull request |
| `/finalize` | Clean up a finished workstream |
| `/land` | Merge and finalize in one step |
| `/iterate` | Coming post-M1 |

## Session Types

Fovea defines several types of interactive and non-interactive agent sessions, with prompts and commands for working with them.

### Interactive Session Types

- **Governor** (command /governor): For writing and selecting tickets and launching other workflows.
- **Implement** (command /implement or /start): For implementing one or more tickets, from plan to PR.
- **Iterate** (command /iterate, post-M1): For interactive changes to code not backed by a previous ticket. Useful when the developer wants to see changes live and make decisions resulting from those changes, as when refining a front-end UI.
- **Talk** (command /discuss or /talk): For discussion and research

### Non-interactive Session Types

- **Review manager** (command /local-review-cycle): a headless session automated code review cycles of a PR, using a farm of sub-agents.
- **Project review** (command /project-review): a usually-headless session designed to provide overall review of a project, looking at high-level architecture, documentation, and ticket grooming. This tool watches for architectural problems, accumulation of technical debt, documentation drift, and other issues usually missed by the "tunnel vision" of PR-focused reviewers.
