Triage round $round of $max_rounds. If no findings file has a finding or `DESIGN: unsound`, skip the agent. Otherwise launch a fresh `fovea:review-triage-agent` with only these lines, adding no opinion about the diff:

$kickoff

It merges all findings from every source and rates each `critical`, `major` or `minor`. Print its report unaltered. File each finding it marks `deferred` under the project's bookkeeping rule, unless already filed. If it returns `DESIGN: unsound`, change nothing: run `fovea phase --attn --cause design-gate --request "Keep or rework the design?" --session $session`, then ask whether to keep or rework the design.
