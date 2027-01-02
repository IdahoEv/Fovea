# ADR-0012: herdr panel, footer and jump

- **Status:** Accepted (2026-12-16)
- **Milestone:** M1b
- **Sources:** B9, B14
- **Related:** [0001](0001-m1-scope-and-decision-sources.md), [0003](0003-records-and-state-ownership.md)

## Decision

Fovea ships three herdr-app mods that only draw what `fovea` returns. A non-Claude agent's statusline goes in **its pane's header slot, placed at the bottom**, so it reads like Claude Code's own statusline. The Triage List is a mod pane in its own tab, and the most urgent `[!]` item is a layout block across the top.

| Surface | Command behind it | Behavior |
|---|---|---|
| `fovea` mod (palette: "Fovea Triage") | `fovea panel`, `fovea refresh`, `fovea show`, `fovea jump`, `fovea remove` | Same rows, urgency, freshness and helpers as `fovea list`. Changes local state only through `fovea remove`, `fovea park` and `fovea unpark`. |
| `fovea-footer` mod | `fovea footer --terminal` | Renders the `claude_statusline` template. Blank for stale remote data, unless `ui.herdr.footer` is `true`, and for Claude, agy and Codex unless `ui.herdr.<agent>-statusline` is `herdr-footer` or `both` (Codex: `both` only). Codex and OpenCode values are read at render time. |
| `fovea-header` mod | `fovea header`, `fovea refresh`, `fovea jump` | The first `[!]` row or helper in the list's order, hidden rows excluded, stale ones dimmed; jumps to the session that raised the alert. Blank when nothing needs attention. |
| Jump | `fovea jump <id>` | Re-verifies the join on the owning host. Without one verified terminal it prints a reason and the resume or attach command; the panel instead opens a tab for a Claude background job or OpenCode session, on this computer or, when another host's report is fresh and unambiguous, in that machine's space. |
| Resume | `fovea resume <id>` | Opens a live terminal, `claude attach` or `opencode --session` where one shows the session; otherwise resumes it in its folder, in this terminal. The panel runs it in a new tab (`r`, or the notice's button). A running session is refused; an unchecked one needs a person's yes. Another host's session is resumed by that host's `fovea resume` in a terminal there (`hc run`), which this one attaches to. |
| Row actions | `fovea remove <id> --plan` | Returns the row's choices and warnings as JSON; `fovea remove <id> --action <action>` runs one. |

## Parking

A parked workstream's row sits in a closed `Parked (N)` section, with no alerts. `p` in list mode and the wide view's row button run `fovea park` or `fovea unpark`; the panel takes no reason or blocker. Another host's row prints the command to run there.

## Row actions

In the wide view every row gets a gray × (red on hover) to the right of ⓘ; the sidebar has neither and uses list mode's `x` and `i`. It opens a confirmation drawn from `fovea remove <id> --plan`; the panel only draws what the command returns.

| Row | Default | Also offered |
|---|---|---|
| Standalone or helper session | Dismiss (stops it if needed, then deletes Fovea's record) | Hide |
| Workstream, PR merged | Finish | Hide |
| Workstream, PR merged with a Shortcut ticket | Finish (ticket closed) | Finish, Hide |
| Workstream, unfinished | Hide | Drop |
| Workstream on the main checkout | Forget (deletes the record and index entry only) | Hide |
| Worktree with no record | Hide | Drop |
| Another host's row | Hide (on this machine only) | The command to run on that host |

- **Hide** deletes nothing. Hidden rows are recorded in `<state-root>/hidden.json` on this machine and absent from the panel and `fovea list`. A hidden row returns on new activity, including a new `[!]`; going stale does not bring it back. The toolbar's `show hidden` toggle lists hidden rows (`fovea panel --show-hidden`) and unhides them.
- **Dismiss** warns in the confirmation when the session is or may still be running.
- **Drop** shows the full `fovea drop` summary (worktree, branches, PR, uncommitted and unpushed work) and sends its `--confirm <digest>`, so it refuses if the facts changed after the panel showed them; the panel then shows the fresh summary.
- **Finish** runs `fovea finish` on the merged workstream. **Finish (ticket closed)** is the default when the workstream has a Shortcut ticket; close that ticket by hand first. **Finish** and **Hide** are also offered.
- **Forget** is refused anywhere but the main checkout and leaves files, branches and PRs untouched; linked session records are kept but unlinked from the deleted workstream.
- **Another host's row** offers no mutation: the panel hides the row locally and prints the owning-host command, never runs it. Remote mutations stay off.

## Why

- One view model in Python keeps the panel and the terminal list from disagreeing.
- The command decides which actions a row may take and carries the warnings, so the panel cannot offer a mutation the CLI refuses.
- The statusline describes the pane's own agent, so it belongs inside that pane.

## Consequences

- A pane has one header slot. With the footer in it, the pane loses its title header, so the most-urgent-item header is a separate layout block.
- `fovea install` writes the mods and leaves the herdr-app layout alone.
- To jump, the panel focuses the terminal's pane, or peeks at a terminal that has none. A session with no terminal gets a tab only where that shows the running session (`claude attach`, `opencode --session`); resuming could start a second copy. The tab goes in the space named `Fovea <project>`, created if missing; open terminals are never moved. Another host's session gets one only from a fresh, unambiguous report, in the space of that name on its machine. `agent.focus` reports success without showing a remote one.
- List mode drives the panel from the keyboard: arrows or `j`/`k`, Enter, `→`/`←` for detail, `i` for the full detail, `r` to resume, `x` for the remove dialog, Esc. It opens on a `fovea.list` key command, which the person binds in herdr's `keys.json` (for example `cmd-j`); install does not edit that file.
- Hidden rows and their activity baselines live in per-machine state, so hiding on one host never changes another host's list or records.
- Codex daemon-mode terminals are joined only while their title shows `thread-id` ([0009](0009-agent-capability-contract.md)). Idle OpenCode terminals stay unjoined, so they get no footer and no jump. An OpenCode session in such a terminal opens a second view in a new tab.
- Nothing sets the `fovea_launch` terminal label yet, so joins rely on the captured ID or the process match.
