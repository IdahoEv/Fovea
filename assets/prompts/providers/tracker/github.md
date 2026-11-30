# Tracker: GitHub issues

## Ticket references

Issue numbers (`22`); the key prefix is `Is` (`Is22`). Chains join numbers with `+` (`Is12+13`).

## Fetch a ticket

`gh issue view <n> --json number,title,body,state,labels,url,milestone`

## List open tickets

`gh issue list --state open --limit 100 --json number,title,labels,milestone`

## Mark in progress

`fovea start` comments on the issue and adds the `in progress` label when it exists. Verify with `gh issue view <n> --json labels`.

## Comment

`gh issue comment <n> --body-file <file>`

## Close

A PR body line `Closes #<n>` closes the issue on merge. To close by hand: `gh issue close <n> --comment "<reason>"`.
