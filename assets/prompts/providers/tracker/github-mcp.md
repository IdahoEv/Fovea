# Tracker: GitHub issues through the GitHub MCP server

## Ticket references

Issue numbers (`22`). The key prefix is the `naming.provider.github.brief` setting (default `Is`: `Is22`); chains render per `naming.chain.mode` (default `count`: `Is12+(1)`; `all`: `Is12+13`) joined by `naming.key.ticket_separator` (default `+`); branch and worktree names keep `all` so they need no shell quoting. `fovea config explain <key>` shows a value the prompt didn't print.

## Fetch a ticket

MCP `get_issue` with the repo's owner, name and the issue number.

## List open tickets

MCP `list_issues` with `state: open`.

## Mark in progress

MCP `add_issue_comment` noting the branch, and `update_issue` adding the `in progress` label when the repo has one.

## Comment

MCP `add_issue_comment`.

## Close

A PR body line `Closes #<n>` closes the issue on merge; otherwise MCP `update_issue` with `state: closed`.
