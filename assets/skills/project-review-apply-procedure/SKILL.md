---
name: project-review-apply-procedure
description: Procedure for /project-review-apply — run the project review, then act on its report per project-review.md § Actions and § Delivery (file tickets, queue closures, doc PR, deliver the report). Loaded by the /project-review-apply command; not invoked directly.
user-invocable: false
---

# Project Review Apply Procedure

Review, then act. Filing and queueing are done by `fovea` subcommands; this procedure only wires them together. Never close or edit a ticket that existed before this run.

## 1. Resolve context

- Repo (`gh repo view --json owner,name --jq '"\(.owner.login)/\(.name)"'`), default branch (`fovea repo-facts default-branch`), working directory (`git rev-parse --show-toplevel`). Stop if any fails.
- Config file: `<working directory>/.claude/project-review.md` if present, else the overlay via `fovea project-config find project-review.md` (optional; skip silently when the overlay is absent). None found: report-only.
- Parse it: `fovea project-review-config <file> > "${TMPDIR:-/tmp}/pr-config.json"`. A non-zero exit is a config error: stop and report its message, run nothing else.

## 2. Review

Launch `project-review-manager` with the `/project-review` kickoff plus one extra line, `Findings block: yes`:

```text
Run project-review-procedure on the default branch.
Repo: <owner>/<repo>
Default branch: <branch>
Working directory: <absolute cwd>
Flags: <--force and/or --window N | (none)>
Findings block: yes
```

If the manager reports the activity gate skipped the run or aborted, deliver nothing and act on nothing: print its message and stop.

## 3. Act

Split the report: the findings block (the fenced `project-review-findings` JSON) goes to `${TMPDIR:-/tmp}/pr-findings.json`; everything before it is the report body.

- `.actions` is `null` (no § Actions): report-only. Skip to §4.
- Otherwise run `fovea project-review-apply "${TMPDIR:-/tmp}/pr-findings.json" "${TMPDIR:-/tmp}/pr-config.json"` and append its tab-separated output to the report under `## Actions taken`. A non-zero exit is reported, not retried; delivery still happens.
- Every ticket body must include a `Fovea Workstream Slug: <slug>` line following the workstream naming default printed in step 1. The command writes only the finding body and key, so for each ticket it reports as `filed`, re-read the body with `gh issue view`, append the line, write it back with `gh issue edit --body-file`, and re-read to confirm it landed; retry a failed edit once, then report any failure under `## Actions taken`. This slug-line edit is the only edit allowed to a newly filed ticket.
- `doc_pr` true and § Review state has paths: one PR from a new branch (named after the ticket branch or `<N>-slug` in a cloud session) editing only those paths (backlog/archive/pending-actions) using this run's results; never edit anything else. `fovea open-pr`; never push the default branch. A failure here is reported under `## Actions taken` and does not block delivery.

## 4. Deliver

The report body plus `## Actions taken` is the delivery body. Use `delivery.kind` from the config (`inline` when no config):

| Kind | Action |
| --- | --- |
| `email` | Send to `target` with the available mail connector (a `send_message`/`create_draft` tool of a Gmail-type MCP server). Subject `Project review: <owner>/<repo> <YYYY-MM-DD>`. No connector, or the send fails: use `delivery.fallback` and say why in the first line of the output |
| `file` | Write the body to `target` (create parent dirs; the path is relative to the working directory). Do not commit it |
| `inline` | Print the body at top level, no fence or quote |

A `file` fallback that cannot be written falls through to `inline`. Always end by printing which channel actually delivered.

## 5. Finish

Report in the final message: review result, actions taken (counts of filed / duplicate / queued), delivery channel used. Failures and skipped steps are stated plainly.
