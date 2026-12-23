# ADR-0012: herdr panel, footer and jump

- **Status:** Accepted (2026-12-16)
- **Milestone:** M1b
- **Sources:** B9, B14
- **Related:** [0001](0001-m1-scope-and-decision-sources.md), [0003](0003-records-and-state-ownership.md)

## Decision

Fovea ships two herdr-app mods that only draw what `fovea` returns. A non-Claude agent's statusline goes in **its pane's header slot, placed at the bottom**, so it reads like Claude Code's own statusline. The Triage List is a mod pane in its own tab.

| Surface | Command behind it | Behavior |
|---|---|---|
| `fovea` mod (palette: "Fovea Triage") | `fovea panel`, `fovea refresh`, `fovea show`, `fovea jump` | Same rows, urgency, freshness and helpers as `fovea list`. Changes no records. |
| `fovea-footer` mod | `fovea footer --terminal` | Renders the `claude_statusline` template. Blank for Claude, stale remote data, or unless `ui.herdr.footer` is `true`. |
| Jump | `fovea jump <id>` | Re-verifies the join on the owning host. Without one verified terminal it prints a reason and the resume or attach command; the panel instead opens a tab for a local Claude background job or OpenCode session. |

## Why

- One view model in Python keeps the panel and the terminal list from disagreeing.
- The statusline describes the pane's own agent, so it belongs inside that pane.

## Consequences

- A pane has one header slot. With the footer in it, the pane loses its title header, and the M2 most-urgent-item header has to be a separate pane.
- `fovea install` writes the mods and leaves the herdr-app layout alone.
- To jump, the panel focuses the terminal's pane, or peeks at a terminal that has none. A session with no terminal gets a tab only where that shows the running session (`claude attach`, `opencode --session`); resuming could start a second copy. The tab goes in the space named `Fovea <project>`, created if missing; open terminals are never moved. `agent.focus` reports success without showing a remote one.
- List mode drives the panel from the keyboard: arrows or `j`/`k`, Enter, `→`/`←` for detail, Esc. It opens on a `fovea.list` key command, which the person binds in herdr's `keys.json` (for example `cmd-j`); install does not edit that file.
- Codex daemon-mode and idle OpenCode terminals stay unjoined, so they get no footer and no jump. An OpenCode session in such a terminal opens a second view in a new tab.
- Nothing sets the `fovea_launch` terminal label yet, so joins rely on the captured ID or the process match.
