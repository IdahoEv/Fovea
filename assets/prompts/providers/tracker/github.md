# Tracker: GitHub issues

## Ticket references

Issue numbers (`22`). The key prefix is the `naming.provider.github.brief` setting (default `Is`: `Is22`); chains render per `naming.chain.mode` (default `count`: `Is12+(1)`; `all`: `Is12+13`) joined by `naming.key.ticket_separator` (default `+`); branch and worktree names default to `all` (no shell quoting) and follow `naming.chain.mode` only when you set it yourself; `naming.branch.chain.mode` and `naming.worktree.chain.mode` override per surface. `fovea config explain <key>` shows a value the prompt didn't print.

## Fetch a ticket

`gh issue view <n> --json number,title,body,state,labels,url,milestone`

## List open tickets

`gh issue list --state open --limit 100 --json number,title,labels,milestone`

## Mark in progress

`fovea start` comments on the issue and adds the `in progress` label when it exists. Verify with `gh issue view <n> --json labels`. When the repo has no `in progress` label, the start comment is enough: never create the label (`gh label create`).

## Comment

`gh issue comment <n> --body-file <file>`

## Close

A PR body line `Closes #<n>` closes the issue on merge. To close by hand: `gh issue close <n> --comment "<reason>"`.
