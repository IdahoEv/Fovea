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
| `fovea-footer` mod | `fovea footer --terminal` | Renders the `claude_statusline` template. Blank for stale remote data, unless `ui.herdr.footer` is `true`, and for Claude and agy unless `ui.herdr.<agent>-statusline` is `herdr-footer` or `both`. Codex and OpenCode values are read at render time. |
| Jump | `fovea jump <id>` | Re-verifies the join on the owning host. Without one verified terminal it prints a reason and the resume or attach command. |

## Why

- One view model in Python keeps the panel and the terminal list from disagreeing.
- The statusline describes the pane's own agent, so it belongs inside that pane.

## Consequences

- A pane has one header slot. With the footer in it, the pane loses its title header, and the M2 most-urgent-item header has to be a separate pane.
- `fovea install` writes the mods and leaves the herdr-app layout alone.
- To jump, the panel focuses the terminal's pane, or peeks at a terminal that has none. `agent.focus` reports success without showing a remote one.
- Codex daemon-mode and idle OpenCode terminals stay unjoined, so they get no footer and no jump.
- Nothing sets the `fovea_launch` terminal label yet, so joins rely on the captured ID or the process match.
