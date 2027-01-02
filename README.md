# Fovea: An Agentic Dev Workflow

<p align="center">
  <img src="img/logo.png" alt="Fovea logo">
</p>

<p align="center">
  <a href="https://github.com/IdahoEv/Fovea/actions/workflows/ci.yml"><img src="https://github.com/IdahoEv/Fovea/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/IdahoEv/Fovea" alt="License"></a>
  <img src="https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2FIdahoEv%2FFovea%2Fmain%2Fpyproject.toml" alt="Python">
  <a href="https://github.com/IdahoEv/Fovea/releases"><img src="https://img.shields.io/github/v/release/IdahoEv/Fovea" alt="Release"></a>
</p>

## Human Attention Is Your Bottleneck

Fovea is an an agentic development workflow for maximizing your most limited resource:  human attention. When coding with a fleet, keeping your agents unblocked and applying your judgment efficiently is your bottleneck.

## FOVEA IS PRE-RELEASE

Fovea is not ready for others to use yet. Feel free to poke around the code for ideas, or see the older version of these concepts in my [dotfiles](https://github.com/IdahoEv/dotfiles/).

### Latest news

- 2026-12-27: I'm cutting Fovea 0.1.0, and have signed off on all the M1 Fovea features. Dogfooding has filed off the worst of the rough edges and I feel I can now use Fovea full time on my own development.

- 2026-12-18: As of this morning, I have just begun dogfooding Fovea on its own development. Basic functionality and workstream orchestration work in Claude Code and OpenCode, but the UI layer is still extremely rough. Codex and Antigravity now run the same commands (except the project-review and prompt-audit commands), though the UI layer is still rough there. And after that, cross-host communication to manage fleets running on multiple hosts. Around that point I may consider a first release. See docs/fovea-roadmap.md for more detials.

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
uv tool install <clone>              # fovea and fovea-hook into ~/.local/bin, on their own Python 3.13 (--editable for Fovea development only)
fovea install                        # OpenCode, Codex and Antigravity wrappers, config, hooks, the wm shim, herdr mods
fovea install --check                # rerun the shim check alone
```

Codex skips new hooks until you trust them: after installing, open Codex and approve them with `/hooks`.

A non-editable install serves prompts and skills from a copy inside the tool environment. After `uv tool upgrade` or a reinstall, rerun `fovea install` so wrapper pointers follow it.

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

### herdr panel and footer

With herdr-app installed, `fovea install` also writes three mods. Open the Triage List from the command palette ("Fovea Triage"). To drive the list from the keyboard, add `"cmd-j": "fovea.list"` to the `global` section of herdr's `keys.json`. Clicking a row jumps to its terminal; `fovea jump <id>` does the same check from a shell.

To keep the list in the sidebar, add this block to the `sidebar-lists` node of a cloned layout:

```json
{ "id": "fovea-side", "type": "block", "content": { "mod": "fovea", "props": { "bare": true } }, "size": { "weight": 1 }, "min": 90 }
```

Each row has a gray × (red on hover) to the right of ⓘ that opens a confirmation with the row's actions, decided by `fovea remove <id> --plan`:

| Row | Default | Also offered |
| --- | --- | --- |
| Standalone or helper session | Dismiss | Hide |
| Workstream, PR merged | Finish | Hide |
| Workstream, PR merged with a Shortcut ticket | Finish (ticket closed) | Finish, Hide |
| Workstream, unfinished | Hide | Drop |
| Workstream on the main checkout | Forget (record and index entry only) | Hide |
| Worktree with no record | Hide | Drop |
| Another host's row | Hide (on this machine) | The command to run on that host |

- **Hide** deletes nothing; the row leaves the panel and `fovea list` and returns on new activity, including a new `[!]`. The `show hidden` toolbar toggle lists hidden rows and lets you unhide them.
- **Dismiss** says in the confirmation whether the session is or may still be running.
- **Drop** shows the full `fovea drop` summary and its confirmation digest, so it refuses if facts changed after the summary was shown.
- **Finish** runs `fovea finish` on the merged workstream. **Finish (ticket closed)** is the default when the workstream has a Shortcut ticket: close that ticket by hand first; plain **Finish** and **Hide** are also offered.
- **Forget** and remote rows behave as the table says; remote rows are never mutated from this machine, only shown the command to run there. **Forget** deletes the workstream record and index entry only: linked session records are kept but unlinked, and files and branches are untouched.

To show the most urgent `[!]` item across hosts, add this block to the `work` column of a cloned layout, above or below its tab bar:

```json
{ "id": "fovea-header", "type": "block", "size": { "px": 44 }, "content": { "mod": "fovea-header" } }
```

The header is off until a layout has the block, and blank while nothing needs attention. It shows the item's ticket and summary (its name when it has none), cause and waiting time, in the order `fovea list` uses; an alert from a stale host is dimmed and says when the host was read. Click it to jump, or to see the command to run when no terminal can safely be focused.

A Codex session in shared daemon mode is matched to its pane by the `thread-id` item in its terminal title. `fovea install` adds it to `tui.terminal_title` in `$CODEX_HOME/config.toml`, after asking (or with `--yes`), keeping your other items; restart Codex afterwards.
A `claude agents` view gets one when its title names exactly one background session.

To show statuslines under panes, clone your herdr-app layout and give its terminal panes this header:

```json
"header": { "content": { "mod": "fovea-footer" }, "height": 44, "position": "bottom", "reveal": "always" },
"lone": true
```

It replaces the pane's title header. The statusline scales with herdr's font size, so raise `height` if you use one above 14. Then turn the footer on in `~/.config/fovea/config.yaml`:

```yaml
ui:
  herdr:
    footer: true
```

OpenCode always uses the footer. Claude Code, Antigravity and Codex draw their own statusline; choose where it shows inside herdr (user or personal project config):

```yaml
ui:
  herdr:
    claude-statusline: native   # native | herdr-footer | both
    agy-statusline: native
    codex-statusline: native    # native | both
```

`native` (default) leaves the footer blank; `herdr-footer` makes the agent's own statusline print nothing (unless `ui.herdr.footer` is off, when it still draws); `both` shows both. With `herdr-footer`, a layout without the header above shows no statusline, as can a `claude --bg` session that inherited another terminal's ID. Codex has no `herdr-footer`: it can't tell it is in herdr. On a Codex older than 0.171.0, or without Fovea's provider selected, set `codex-statusline: both`. For remote panes set the key on both hosts. Rerun `fovea install` to update the mod.

See [ADR-0012](docs/adrs/0012-herdr-surfaces.md).

### Statusline values

On Codex 0.171.0 or later, `fovea install` draws the statusline in the TUI footer: it adds the `fovea` MCP server and `tui.status_line_provider` to `$CODEX_HOME/config.toml`, after asking (or with `--yes`). A provider you already chose is kept. To go back, open `/statusline` and choose the default. If that removes the setting, a later approved `fovea install` selects Fovea again.

`fovea statusline` draws Claude Code's line. For Antigravity, set this in `~/.gemini/antigravity-cli/settings.json`; it replaces any statusline script of yours:

```json
"statusLine": { "type": "command", "command": "fovea statusline --tool agy", "enabled": true }
```

A value an agent does not expose shows as `NA` or is left out. The footer also shows quota more than five minutes old as `NA`:

| Agent | Gaps |
| --- | --- |
| Codex | Cost only in the TUI footer, from Codex's own snapshot. A quota window that reset since the last turn is `NA`. The state database and rollout files are internal to Codex and may change. |
| OpenCode | No cost on the Go plan; quota only on the Go plan. No effort on the default variant. If `opencode api` does not answer in time: no context percent or quota, and the model shows as its ID. The database and limits endpoint are internal to OpenCode and may change. |
| Antigravity | Nothing without the setting above. No effort when neither the payload nor the model name gives one. |
| Claude Code | `last` and `turn` are left out until the transcript records them. |

### Parking a workstream

`fovea park <id> [--reason <text>] [--until '#N']` sets a workstream aside; `fovea unpark <id>` brings it back. In the panel, press `p` in list mode or use the row's button.

- Parked workstreams sit in a `Parked (N)` group at the bottom; `fovea list --parked` expands it.
- Sessions keep running, and their alerts and ready-to-merge are muted.
- A failed `finish` or a cleanup still owed shows the row as usual.
- Your prompt in a linked session unparks it. Agent activity doesn't. OpenCode has no prompt hook, so a prompt there leaves it parked.
- `--until` takes a GitHub issue or pull request number in the `origin` repository. When it closes or merges, the next refresh unparks the workstream and raises `blocker-closed`. Only the host that owns the workstream checks, when `fovea list`, `panel` or `refresh` runs there.

### Reading `fovea list`

Each row is a workstream (`≋`), a standalone session with no workstream (`◇`), a helper session under its workstream (`↳`), an unrecorded worktree (`○`), or an unreachable host (`?`). The default `list_row` columns are `id`, `ticket`, `tags`, `status`, `memory`, `goal`, and last output; customize them with `ui.templates.list_row` in your config. `fovea list --header` prints a column header row aligned with the rows; the header's kind-glyph column is blank.

The first column is the identifier to pass to `fovea show`; `fovea jump` takes only session and workstream IDs, as the table shows:

| Row | `id` column | `fovea show <id>` | `fovea jump <id>` |
| --- | --- | --- | --- |
| Workstream | `ws-<12 hex>` workstream ID | yes | yes (its lead session) |
| Standalone or helper session | `<tool>-<native_id>` session ID | yes | yes |
| Unrecorded worktree | worktree path | yes | no |

`fovea show <id>` also accepts a ticket ID/key, a worktree branch or path, or no `<id>` for the current directory. `fovea jump <id>` prints `hc attach <terminal>` for a joined terminal, otherwise the resume command. `fovea list --json` carries both `workstream_id` and `session_id` per entry; the plain list's `id` column shows the workstream ID for workstream rows, the session ID for standalone and helper rows, and the path for worktree rows.

### Available Commands

| Command | Purpose |
| --- | --- |
| `/governor` | Create a governor session |
| `/discuss`, `/talk` | Create a discussion/planning session |
| `/pick` | Select a set of parallel-safe tickets |
| `/groom` | Identify unready tickets and groom them interactively |
| `/start <ticket list>`, `/implement` | Launch one or more workstreams, in parallel |
| `/walkthrough` | Explain a PR, ticket or document one step at a time |
| `/handoff <agent>` | Pass the workstream to another agent with a written summary |
| `/review-cycle`, `/review-round` | Run all declared review loops to their limit, or one full round |
| `/local-review-cycle`, `/local-review-round` | Run local review to its limit, or one full round |
| `/github-review-cycle`, `/github-review-round` | Run GitHub review to its limit, or one full round (requests if none waiting) |
| `/github-review-comments` | Triage and repair unresolved PR comments once (requests nothing) |
| `/open-pr` | Open or update a pull request (requests nothing) |
| `/finalize` | Clean up a finished workstream |
| `/land` | Merge and finalize in one step |
| `/iterate` | Coming post-M1 |

See [Review commands](docs/review-commands.md) and [Reviewer runners](docs/review-runners.md).

## Session Types

Fovea defines several types of interactive and non-interactive agent sessions, with prompts and commands for working with them.

### Interactive Session Types

- **Governor** (command /governor): For writing and selecting tickets and launching other workflows.
- **Implement** (command /implement or /start): For implementing one or more tickets, from plan to PR.
- **Iterate** (command /iterate, post-M1): For interactive changes to code not backed by a previous ticket. Useful when the developer wants to see changes live and make decisions resulting from those changes, as when refining a front-end UI.
- **Talk** (command /discuss or /talk): For discussion and research

### Non-interactive Session Types

- **Review triage & repair** (commands `/review-cycle`, `/local-review-cycle`, `/github-review-cycle`, and their `*-round` / `/github-review-comments` variants): runs fresh read-only reviewers and `review-triage-agent` on the project's declared review loops.
- **Project review** (command /project-review): a usually-headless session designed to provide overall review of a project, looking at high-level architecture, documentation, and ticket grooming. This tool watches for architectural problems, accumulation of technical debt, documentation drift, and other issues usually missed by the "tunnel vision" of PR-focused reviewers. See [Scheduling the project review](docs/project-review-scheduling.md).
