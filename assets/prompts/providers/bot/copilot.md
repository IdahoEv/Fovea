---
name: copilot
label: Copilot
authors:
  - copilot
  - Copilot
  - copilot-pull-request-reviewer[bot]
author_pattern: "^[Cc]opilot"
signoff_patterns:
  - "approval recommended"
  - "merge recommended"
  - "no issues found"
unavailable_patterns:
  - "job was not started because"
  - "spending limit needs to be increased"
request:
  method: reviewer
  handle: "@copilot"
rounds:
  unit: review
  in_flight: request
---
# Review bot: GitHub Copilot

## Request a review

`fovea request-review` sends a reviewer request: `gh pr edit <pr> --add-reviewer @copilot`.

## Count rounds

One round per submitted Copilot review on the PR, not counting "job was not started" billing notices. A round is in flight after a review request until a review or notice answers it.

## Signed off

The latest Copilot review has no new comments, or carries an all-clear marker (`Approval recommended`, `Merge recommended`, `No issues found`), and no review threads are unresolved.

## Unavailable

A review body saying the job was not started (Actions billing or spending limit) means Copilot can't run: report it and stop requesting.

## Findings outside inline threads

Read every review body too (`gh api repos/{owner}/{repo}/pulls/{pr}/reviews --paginate`). Copilot's PR reviewer (`copilot-pull-request-reviewer[bot]`) often puts findings only in the review body, under a `<summary>Suppressed comments (N)</summary>` or `Previously missed` block, one bolded `**path:line**` bullet per finding. These create no review thread. Parse them out and add them to the processing list. There is no API to mark them resolved; after handling them, post a short PR comment summarising what changed.

## Prompt tips

Add a 👍 reaction to a Copilot comment you fixed, and a 👎 reaction to one you disagree with. Reply with the concrete code or test that shows why. Tag the bot only when it needs to act on the reply.
