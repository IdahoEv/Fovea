---
name: github-review-comments
description: Work through unresolved review comments on the current branch's PR (automatic, quick, or slow)
argument-hint: "[automatically|quickly|slowly] [--max-rounds N]"
---

# Review PR Comments

```text
/github-review-comments                 # Automatic Mode (default)
/github-review-comments automatically
/github-review-comments quickly
/github-review-comments slowly
```

**Step 1 — load Fovea context.** Run `fovea prompt github-review-comments` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the session rules, provider modules, and settings it prints; settings it prints override numbers written below.

**Quick or Slow:** load the `github-review-procedure` skill and run it in that mode in this session. The interactive discussion is the point, so don't delegate it. Nothing below applies.

**Automatic:** this session is the controller. It never reads the code under review or the comments. A fresh `github-review-repair-agent` does the review and the edits, so implementation reasoning stays out of the review.

## 0. Mode

Run `fovea review-unattended active`. Exit 0 means **unattended mode**: the `reviews.github.unattended` setting is `true` and the `reviews.github.enabled` and `reviews.github.request` settings printed by `fovea prompt` are not `false`. Then run `fovea review-unattended next-round`, with `--max <N>`: the user's `--max-rounds <N>` when given, else the `reviews.github.max_rounds` setting printed by `fovea prompt`. It prints `round=<n>`, with `last=1` on the final round; remember whether this round is the last. If it prints `cap=reached`, skip to the stop procedure below with reason "round cap". Any other `next-round` result (an error exit) stops with the error, via the stop procedure. If `active` exits non-zero, behavior is interactive and every step below applies as written.

**Stop procedure (unattended only).** Every stop in this command, including "No PR", a failed commit or push, and each exit below, goes through it. Only acceptance stops — reason "reviewer sign-off" or "no valid fixes" — record the GitHub round accepted first: if none is running (the unattended review step's sign-off exit before any `/github-review-comments` round), run `fovea phase --review G next --session <id>` then `fovea phase --review G ok --session <id>`; if a GitHub round is running, run `fovea phase --review G ok --session <id>`. Any other stop (round cap, failed commit or push, no PR, poll timeout, reviewer unavailable, an error) leaves the round unaccepted: never run `--review G ok` there. Then run `fovea review-unattended reset` and `fovea phase --attn --cause question --request "<stop reason>: review and approve PR #<n>" --session <id>`, print the final report: one table across every local-review-cycle round and every GitHub round (columns: Cycle = `local` or `github`, Round, Reviewer, Findings, Fixed, Dismissed, Deferred), built from this session's history, followed by the stop reason. Then stop and wait for the user to review and approve the PR. Never merge.

## 1. Identify the PR

```bash
gh repo view --json owner,name --jq '"\(.owner.login)/\(.name)"'
gh pr view --json number,url --jq '"\(.number) \(.url)"'
git branch --show-current
pwd
```

No PR → "No pull request found for the current branch." and stop (unattended: the stop procedure, reason "no PR").

## 2. Launch the agent

Start this round's review stamp first, so every later `--review G ok` closes a started round: `fovea phase --review G next --session <id>`. Use `next` in unattended mode too: step 0's `round=<n>` restarts at 1 after each stop and would move the review tag backwards.

Launch `github-review-repair-agent`. The kickoff carries only these lines:

```text
Run github-review-procedure in Automatic Mode for one round.
Repo: <owner>/<repo>
PR: #<n> <url>
Branch: <branch>
Working directory: <absolute cwd>
Bots: <enabled review-bot provider names from the printed `reviews.<name>.reviewer` settings where source is `github` and `enabled` is not `false`, comma-separated | none>
```

Add nothing else: no prior verdicts, no framing of specific comments, no priorities. This session may already hold opinions about the PR, and the agent's value is not inheriting them. The agent reads CLAUDE.md, so standing user preferences reach it anyway.

If the agent runs in the background, wait for its completion notice. Don't act on partial output.

## 3. Record bot findings

Before anything else, whatever the report says (even `Files changed: no`), record the round's totals with `fovea phase --review-summary G --fixed <n> --dismissed <n> --deferred <n> --session <id>`.

## 4. Report

Print the agent's report **unaltered, at top level** (session rules: tables). If it says `Files changed: no` and lists no planned actions, run `fovea phase --review G ok --session <id>`, say the round found nothing to do and polling has stopped, and stop. In unattended mode, use the stop procedure instead, reason "no valid fixes", which records the round accepted.

## 5. Approve the commit

**Unattended mode, or every enabled GitHub review entry prints `reviews.<name>.confirm_commits: false`:** this explicitly overrides the skill's no-commit-without-approval rule. Don't ask. Commit with the proposed message plus this session's attribution trailer and go to step 6.

Otherwise, if files changed, ask one `AskUserQuestion`. Write it as if the printed report were never shown, because background sessions often don't show it.

- `question`: the findings table (file:line, finding, verdict), one line per fix, the validation line, a count of the planned GitHub actions by kind, and the full proposed commit message. End with "Commit, push, then post the GitHub actions?"
- Option 1, "Commit and push (Recommended)": `preview` = the full commit message, plus `git diff --stat` if it's short.
- Option 2, "Commit with a different message": the user supplies it via "Other".
- Option 3, "Don't commit yet": leave the changes in the working tree.

A typed `execute` commits with the proposed message; `execute <text>` uses `<text>` as the full message instead. Append this session's commit attribution trailer unless the message already has one.

**On "Don't commit yet"**, post nothing: list the planned actions as not posted, run `fovea phase --attn --cause question --request "Commit and post this round's fixes for PR #<n>?" --session <id>`, say polling has stopped, and stop.

## 6. Commit, push, post

1. `git add` exactly the paths the agent listed, commit, and `git push`. If either fails, post nothing, report the error, and stop (unattended: the stop procedure, reason "commit or push failed").
2. **After the push succeeds**, run the planned actions in order using the `gh api` snippets in the `github-review-procedure` skill's §4d (reactions, Reply, Mark Resolved) and each provider module's `## Findings outside inline threads` section (each module's resolution workaround); `pr-comment` rows go through `gh pr comment`. Skip 4d's conversational steps — the bodies are already final. Post each body exactly as planned. Confirm each resolution through the API. Report every action that fails, and keep going.

If no files changed but there are planned actions (for example, rejections only), post them directly. There's no commit to gate them on. Then run `fovea phase --review G ok --session <id>`, say polling has stopped because nothing was pushed to trigger a new review, and stop (unattended: use the stop procedure instead, reason "no valid fixes", which records the round accepted). Skip steps 7 and 8.

In unattended mode, if this is the last round (`last=1`) and files were pushed, run the stop procedure with reason "round cap" once the actions are posted, and skip steps 7 and 8: another review would never be handled.

## 7. Re-request review

Skip this step when every enabled review entry has `reviews.<name>.request` set to `false`, or its printed `reviews.<name>.trigger` is `push` (the bot reviews every push) or `open` (a pass runs only when the PR opens, so `fovea request-review` refuses), or no enabled provider has a request action. Otherwise a later push gets no new pass until one is requested (provider module: "Request a review"). In unattended mode, don't ask: run `fovea request-review` (below) and go to step 8. Otherwise ask:

```text
Question: "Request another <provider> review round for this push?"
Header: "Re-review"
Options:
  1. **Request <provider> review** - "Fire another <provider> pass on the new commit(s)" (recommended on round 1; later rounds only if the fixes were substantial)
  2. **Skip this round** - "One pass was enough, or you're handling the rest manually" (recommended on round 2+)
```

Use the enabled provider module's name for `<provider>`. On request, run `fovea request-review`. Pass `--pr <N>` if needed, or `--level bots+claude` to add the `claude.yml` smoke-test review. A non-zero exit means the request was blocked: report its message and do not count the round as requested.

## 8. Poll

Run this in the background:

```bash
${CLAUDE_PLUGIN_ROOT}/assets/skills/github-review-procedure/github-review-poll.sh
```

It polls every 45 s for up to 2 h. Exit codes:

- **0**: new review activity. Re-invoke `/github-review-comments` immediately, without waiting for the user. Each round gets a fresh agent.
- **3**: reviewers signed off and there are no unresolved threads. Announce it, e.g. "✅ Reviewers signed off (<provider>, 14:32) — no unresolved threads. PR looks ready to merge." In interactive mode run `fovea phase --review G ok --session <id>` and stop; in unattended mode use the stop procedure, reason "reviewer sign-off".
- **1**: timeout. Say "No new bot activity after 2 hours. Polling stopped." and run `fovea phase --attn --cause question --request "No bot review after 2 hours on PR #<n>; re-request or finish?" --session <id>`.
- **2**: no PR found. Say so, run `fovea phase --attn --cause question --request "No PR found for this branch; how to proceed?" --session <id>`, and stop.
- **4**: a reviewer couldn't run (see the provider module's `## Unavailable` section). Name it, run `fovea phase --attn --cause question --request "<reviewer> couldn't run on PR #<n>; fix it or finish?" --session <id>`, and don't re-poll.
- **5**: setup error (missing `jq`, failing `fovea review-bots`, a failed baseline snapshot, or three failed snapshots in a row). Report its stderr message and stop; fix the environment or provider configuration before polling again.

In unattended mode, every exit other than 0 ends with the stop procedure, naming the reason: 3 is "reviewer sign-off", 1 "poll timeout", 2 "no PR", 4 "reviewer unavailable", 5 "setup error". Exit 0 re-invokes (repeat any `--max-rounds <N>` you were given), and `next-round` in step 0 enforces the round cap.

A review with findings only in its body (see each provider module's `## Findings outside inline threads`) doesn't match a sign-off marker, so it correctly exits 0.
