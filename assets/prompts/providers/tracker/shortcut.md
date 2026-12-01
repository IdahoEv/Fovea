# Tracker: Shortcut stories

## Ticket references

Story IDs (`74618`); the key prefix is `sc-` (`sc-74618`). Chains are not supported on Shortcut.

## Fetch a ticket

Use the Shortcut MCP tools (`stories-get-by-id`) when connected; otherwise the `short` CLI: `short story <id> --format json`.

## List open tickets

MCP `stories-search` with the project's team and an unstarted or started workflow state.

## Mark in progress

Set the story's workflow state to the `tracker.shortcut.in_progress_state` setting with MCP `stories-update`. The CLI's state setter is unreliable; verify by reading the story back.

## Comment

MCP `stories-create-comment`.

## Close

A PR body line `[sc-<id>]` links the story; the Shortcut GitHub integration moves it on merge. Otherwise set the done state with MCP `stories-update`.
