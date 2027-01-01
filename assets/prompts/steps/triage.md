Triage round $round of $max_rounds. If no findings file has a finding, skip the agent. Otherwise launch a fresh `fovea:review-triage-agent` with only these lines, adding no opinion about the diff:

```text
Mode: triage
Working directory: <absolute cwd>
BASE: $base
Ticket: $ref and a one-line summary of its acceptance criteria
Sources: $sources
Findings: $dir/r$round-*.md
Ledger: $dir/ledger.md
```

It merges all findings from every source and rates each `critical`, `major` or `minor`. Print its report unaltered. If it returns `DESIGN: unsound`, change nothing: pause and ask whether to keep or rework the design.
