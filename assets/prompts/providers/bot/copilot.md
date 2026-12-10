# Review bot: GitHub Copilot

## Request a review

`gh pr edit <pr> --add-reviewer @copilot`. Whether Copilot reviews by itself (when the PR opens, or on every push) depends on the repository's settings; if no new Copilot review follows a push, request one.

## Count rounds

One round per submitted Copilot review on the PR, not counting "job was not started" billing notices.

## Signed off

The latest Copilot review has no new comments, or says it found nothing to change, and no review threads are unresolved.

## Unavailable

A review body saying the job was not started (Actions billing or spending limit) means Copilot can't run: report it and stop requesting.
