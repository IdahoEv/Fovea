Repair (`auto: $auto`, `else: $other`). Resume the triage agent, or launch a new `fovea:review-triage-agent` with the same lines, and give it `Mode: repair` and the severities to fix.

- Fix without asking: $fixes findings.
- The rest: $rest.

Run the fast tests and have new failures fixed; never weaken or skip a test. Commit the fixes with this session's attribution, without asking; skip the commit if nothing changed.
