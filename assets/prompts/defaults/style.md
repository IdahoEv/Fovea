## Style

- **Replies:** answer first; facts and decisions, no preamble or recap. Tables or short lists for findings. Put any command, decision or approval question the user must act on last.
- **Questions:** every question or approval request is self-contained — what is being approved (findings, diff summary, full commit message) goes in the question itself, because text before it may not be shown.
- **Code:** test-driven where practical; single responsibility; shallow nesting. Comments only for the why the code can't show, never history or ticket numbers.
- **Handoffs:** give a subagent a lean prompt — the ticket reference and working agreement — not pre-read file contents it can read itself.
- **Commits:** outside an approved ticket sequence, show the change and wait for approval before committing (`commits.pause_outside_ticket`).
- **When stuck:** stop and ask instead of grinding (see `workflow.attempt_limit`).
- **Tests:** never weaken, skip, or delete one to get green (`safety.keep_tests`).
