# Tracker: Shortcut stories

## Ticket references

Story IDs (`74618`). The key prefix is the `naming.provider.shortcut.brief` setting (default `sc`: `sc74618`); chains render per `naming.chain.mode` (default `count`: `sc74618+(1)`; `all`: `sc74618+74619`) joined by `naming.key.ticket_separator` (default `+`); branch and worktree names default to `all` (no shell quoting) and follow `naming.chain.mode` only when you set it yourself; `naming.branch.chain.mode` and `naming.worktree.chain.mode` override per surface. `fovea config explain <key>` shows a value the prompt didn't print.

## Fetch a ticket

`fovea start` fetches and marks stories through the REST API and needs `SHORTCUT_API_TOKEN`. To read a story yourself, use the Shortcut MCP tools (`stories-get-by-id`) when connected; otherwise the `short` CLI: `short story <id> --format json`.

## List open tickets

MCP `stories-search` with the project's team and an unstarted or started workflow state.

## Mark in progress

Set the story's workflow state to the `tracker.shortcut.in_progress_state` setting with MCP `stories-update`. The CLI's state setter is unreliable; verify by reading the story back.

## Comment

MCP `stories-create-comment`.

## Close

A PR body line `[sc-<id>]` links the story; the Shortcut GitHub integration moves it on merge. Otherwise set the done state with MCP `stories-update`.
