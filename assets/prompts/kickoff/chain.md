
## Chain workflow

Tickets {chain} are one chain: one worktree, one branch, one PR.

1. Plan the whole chain once and propose that single plan; one approval covers every ticket.
2. Work the tickets in order. After each: meet its acceptance criteria, run the tests, commit. Then run `/local-review-cycle <base> --rounds 1` (design/architecture and obvious correctness bugs only), where `<base>` is the previous ticket's commit SHA, or `origin/<default branch>` for the first. Note each ticket's commit SHA.
3. After the last ticket: run the full `/local-review-cycle` against `origin/<default branch>`, covering the whole chain.
4. Then run `/open-pr` yourself, without pausing. One PR closes every ticket.
5. If a ticket fails its acceptance criteria or stalls after `workflow.attempt_limit` focused attempts, stop the chain. Run `/open-pr --draft` with the completed tickets (pass only their ids as `--issue <a,b>`) and a note on what remains (if none completed, open no PR and report the stall).
