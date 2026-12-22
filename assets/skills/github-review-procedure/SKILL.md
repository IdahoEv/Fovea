---
name: github-review-procedure
description: Procedure for working through unresolved PR review comments in Automatic, Quick or Slow mode. Loaded by the /github-review-comments command; not invoked directly.
user-invocable: false
---

# Review PR Comments Procedure

Work through unresolved code review comments on the current branch's pull request. The `/github-review-comments` command chooses the mode; in Automatic Mode it also owns commit, push, posting and polling.

### Mode

- **automatically** (default): "Automatic Mode" - automatically resolves comments based on validity and confidence. This is useful for large PRs with many trivial comments. Use this mode by default if no mode is specified.
- **quickly**: "Quick Mode" - runs analysis on all comments up front, then provides recommendations all at once.
- **slowly**: "Slow Mode" - works through the comments one-by-one. This gives the user more opportunity to work through complex comments, go back and forth with Claude, etc. Best for when a PR needs to be thoroughly and carefully reviewed.

## Guardrails

**DO NOT** commit or push without first showing the proposed commit message and getting the user's approval. Automatic Mode never commits; it returns a proposed message instead.

**The approval prompt must be self-contained.** Text you write before an `AskUserQuestion` call is often not shown to the user (especially in background sessions) — only the question and its options are. So the findings, the verdict table, the description of fixes and the full proposed commit message must appear **inside the `AskUserQuestion` call** (question text and option `preview`), never only in the turn's prose. A question like "Commit these fixes with the proposed message?" with nothing in it is a bug: the user cannot see what they are approving.

**Every GitHub comment body this skill posts** (replies, disagree explanations, anything sent via `gh api .../comments`) is posted under the user's own authenticated GitHub identity, with no `[bot]` marker distinguishing it from a comment the user wrote by hand. To keep that distinction visible to anyone reading the thread, append this line to the end of every comment body this skill posts:

```
\n\n_🤖 Claude-generated comment_
```

## Instructions

### 1. Get the Current Branch and PR

First, determine the current branch and find its associated PR:

```bash
# Get the current branch name
git branch --show-current

# Get PR number for the current branch
gh pr view --json number,url,title --jq '.number'
```

If no PR exists for the current branch, inform the user and exit.

### 2. Fetch Unresolved Review Comments

Use the GitHub CLI (preferred) or MCP tool to get all review comments:

```bash
# Get all review comments with their resolution status
gh api repos/{owner}/{repo}/pulls/{pr_number}/comments --paginate
```

Or use the MCP tool:

- `mcp__github__get_pull_request_review_comments` with owner, repo, and pullNumber

Filter to only unresolved comments. A comment is unresolved if:

- It's part of a review thread that hasn't been resolved
- Check `in_reply_to_id` to identify thread structure

To check if a thread is resolved, use:

```bash
gh api graphql -f query='
  query($owner: String!, $repo: String!, $pr: Int!) {
    repository(owner: $owner, name: $repo) {
      pullRequest(number: $pr) {
        reviewThreads(first: 100) {
          nodes {
            isResolved
            comments(first: 10) {
              nodes {
                id
                databaseId
                body
                path
                line
                author { login }
              }
            }
          }
        }
      }
    }
  }
' -f owner="{owner}" -f repo="{repo}" -F pr={pr_number}
```

**IMPORTANT**: Remember to paginate. There may be many pages of review comments.

### 3. Fetch review-body findings

Review bots sometimes leave findings in the review body instead of inline threads. Fetch all reviews on the PR:

```bash
gh api repos/{owner}/{repo}/pulls/{pr_number}/reviews --paginate
```

For each review-bot provider in the kickoff's `Bots:` line (or every enabled provider module `fovea prompt` printed when no line is given), read the provider module at `${CLAUDE_PLUGIN_ROOT}/assets/prompts/providers/bot/<name>.md` and follow its `## Findings outside inline threads` section: fetch the review-body findings it describes, parse them, add them to the processing list, and note its resolution workaround. Findings that appear only in a review body have no review thread, so watching threads alone misses them.

### 4. Process Each Unresolved Comment

In Quick and Slow Mode, start the round before processing comments, even when none remain: `fovea phase --review G next --session <id>`.

For each unresolved comment thread, do the following. In Automatic Mode, skip 4a–4c and every step in 4d that talks to the user (discuss, ask, menus, commit, return to the menu); run only 4d's code-edit and validation steps, and record each `gh api` write in 4d as a planned action instead of running it (see **Automatic Mode**). The `gh api` snippets in 4d are also the mechanics the command uses to post those actions.

#### a. Display the Comment

Show the user:

- **File**: The file path where the comment was made or refers to
- **Line**: The line number(s) the comment refers to
- **Author**: Who made the comment
- **Comment**: The full comment text
- **Thread**: Any replies in the thread (this is only relevant for inline comments)

Format example:

```text
## Comment 1 of N

**File:** file:///{absolute_file_path}:42
**Author:** @reviewer-username
**Comment:**
> This could be simplified using `let` instead of the null check.

**Thread:**
  - @author-username: I wasn't sure if that would work here because...
  - @reviewer-username: Good point, but I think it should still work.
```

Any "suggestion" blocks in the comment should be correctly color-coded as a git diff.

#### b. Give your opinion on this comment

Analyze this comment. Read the comment, the suggested fix (if any), the code context, and do any necessary research. Then form an educated opinion of the validity of this comment. Is it accurate? Is it worth fixing? Does it adhere to our code guidelines and engineering principles? Show your analysis, state your opinion, print two lines of 20 "=" symbols, and then proceed.

#### c. Present Options to User

Use the **AskUserQuestion** tool with options based on the comment author.

**For review-bot comments** (the author login matches an enabled provider module's `authors` or `author_pattern`):

```text
Question: "How would you like to handle this review-bot comment?"
Header: "Action"
Options:
  1. **Fix** - "Implement the suggestion (auto 👍 reaction)"
  2. **👎 Disagree** - "React with thumbs down, optionally explain why, and resolve"
  3. **Mark Resolved** - "Mark this comment thread as resolved"
  4. **Reply** - "Reply to this comment on GitHub"
  5. **Skip** - "Skip this comment and continue to the next one"
```

**For comments from human reviewers:**

```text
Question: "How would you like to handle this comment?"
Header: "Action"
Options:
  1. **Fix** - "Work through the comment and implement a fix"
  2. **Mark Resolved** - "Mark this comment thread as resolved"
  3. **Reply** - "Reply to this comment on GitHub"
  4. **Skip** - "Skip this comment and continue to the next one"
```

Based on your informed opinion from the previous step and the actions that have already been taken on this comment (if any), add a `(Recommended)` suffix to the most appropriate option label.

#### d. Handle Each Option

##### Option: Fix

1. Discuss the comment with the user.
2. Read the relevant file and surrounding code for context
3. Propose a fix based on the reviewer's feedback. If the reviewer left a suggestion, first ask the user if they want to accept the suggestion. Otherwise, propose your own fix.
4. Run validation and formatting tools on the changed file(s) (see **Validation & Formatting** below) and resolve anything they surface before continuing.
5. If any changes were applied, use the **AskUserQuestion** tool to ask if they want to commit this change. The prompt itself must contain the comment, the diff/description of the fix, the validation status and the proposed commit message (preceding prose may not be shown). If the user answers Yes, then use the `/commit` skill to commit the change.
6. **For review-bot comments:** follow the provider module's `## Prompt tips` (reactions, reply tagging). When it calls for a reaction, add a 👍 reaction:

   ```bash
   gh api repos/{owner}/{repo}/pulls/comments/{comment_id}/reactions \
     -X POST \
     -f content="+1"
   ```

7. **Return to the same menu** so the user can Reply, Mark Resolved, or Skip

##### Option: 👎 Disagree (review-bot comments only)

This option is for when a review-bot's suggestion is incorrect, overly pedantic, or not applicable.

1. Follow the provider module's `## Prompt tips`; when it calls for a reaction, add a 👎 reaction:

   ```bash
   gh api repos/{owner}/{repo}/pulls/comments/{comment_id}/reactions \
     -X POST \
     -f content="-1"
   ```

2. Based on your earlier analysis, draft a brief reply explaining why the comment is being dismissed. Follow the provider module's `## Prompt tips` for reply etiquette, such as tagging the bot so it receives the feedback (for example, "This is a false positive: the table name comes from a hardcoded enum switch, not user input."). Append the `🤖 Claude-generated comment` disclosure line (see Guardrails) before posting.

3. Ask the user how to handle the reply using AskUserQuestion:

   ```text
   Question: "How would you like to reply?"
   Header: "Reply"
   Options:
     1. **Use suggested reply** - "[Show the drafted reply text]"
     2. **Custom reply** - "Write your own reply (use Other)"
     3. **No reply** - "Just resolve without replying"
   ```

4. If a reply is chosen, post it (see Reply option below for how)

5. Resolve the comment thread (see Mark Resolved option below for how)

6. **Continue to the next comment**

##### Option: Mark Resolved

1. Depending on the type of comment, do one of the following:

   - For inline review comments, resolve the review thread using the GraphQL API:

      ```bash
      # First get the thread ID
      gh api graphql -f query='
        query($owner: String!, $repo: String!, $pr: Int!) {
          repository(owner: $owner, name: $repo) {
            pullRequest(number: $pr) {
              reviewThreads(first: 100) {
                nodes {
                  id
                  isResolved
                  comments(first: 1) {
                    nodes {
                      databaseId
                    }
                  }
                }
              }
            }
          }
        }
      ' -f owner="{owner}" -f repo="{repo}" -F pr={pr_number}

      # Then resolve the thread
      gh api graphql -f query='
        mutation($threadId: ID!) {
          resolveReviewThread(input: {threadId: $threadId}) {
            thread {
              isResolved
            }
          }
        }
      ' -f threadId="{thread_id}"
      ```

   - For a review-body finding, follow the provider module's `## Findings outside inline threads` section for its resolution workaround (no thread to resolve).
2. Confirm the thread was resolved (or comment was updated)
3. **Continue to the next comment**

##### Option: Reply

1. Ask the user what they want to say using AskUserQuestion (free text input via "Other")
2. Post the reply to GitHub using one of these methods:

   **For review comments (in_reply_to supported):** (`{reply_text}` must already end with the `🤖 Claude-generated comment` disclosure line from Guardrails)

   ```bash
   gh api repos/{owner}/{repo}/pulls/{pr_number}/comments \
     -X POST \
     -f body="{reply_text}" \
     -F in_reply_to={parent_comment_id}
   ```

   **For top-level comments (no in_reply_to):**
   Add a new comment quoting the original (again, `{reply_text}` must end with the disclosure line):

   ```bash
   gh api repos/{owner}/{repo}/pulls/{pr_number}/comments \
     -X POST \
     -f body="Replying to @{author}'s comment:\n> {quoted_original}\n\n{reply_text}" \
     -f commit_id="{commit_sha}" \
     -f path="{file_path}" \
     -F line={line_number}
   ```

3. Confirm the reply was posted successfully
4. **Return to the same menu** so the user can Fix, Mark Resolved, or Skip

##### Option: Skip

1. Do nothing
2. **Continue to the next comment**

### 5. Summary Report

After processing all comments, show a summary using the **structured findings table format** (see below), followed by the roll-up counts:

```text
Total unresolved comments: N
- Fixed: X (👍 reactions added for review-bot comments when the provider asks)
- Disagreed: Y (👎 reactions added for review-bot comments when the provider asks)
- Replied: Z
- Resolved: W
- Skipped: V

Remaining unresolved: N - W (comments marked resolved are no longer unresolved)
```

Then record the round as described in **Bot telemetry** below.

#### Bot telemetry

Per-finding bot telemetry is deferred past M1a. The round was started at the top of §4; on sign-off run `fovea phase --review G ok --session <id>`. At the end of each round record its totals with `fovea phase --review-summary G --fixed <n> --dismissed <n> --deferred <n> --session <id>`.

#### Structured findings table format

Every findings summary — the per-round Automatic Mode summary, the Quick Mode up-front summary, and the final report at the end of a run — uses this format:

- Open with a horizontal rule (`---`) immediately before the heading, and close with another horizontal rule (`---`) immediately after the table, so the block is visually separated from surrounding narration.
- A one-line heading naming the round/batch and a source breakdown, e.g. `### Round 12 — 4 findings, all one bot` or `### Findings — 6 total (4 bot A, 2 bot B)`.
- A single Markdown table with these columns, in this order:

| # | File : Line | Finding | Verdict |
|---|---|---|---|
| 1 | `path/to/file.ts:42` | One-sentence statement of what the comment claims | ✅ **Valid** — fixed |
| 2 | `path/to/file.ts:88` | One-sentence statement of what the comment claims | ❌ **Rejected** — one-clause reason |
| 3 | `path/to/other.ts:12` | One-sentence statement of what the comment claims | ⚠️ **Partially valid** — one-clause nuance |

Verdict column rules:

- Always lead with one of these exact glyphs, bolded: `✅ **Valid**`, `❌ **Rejected**`, `⚠️ **Partially valid**`, or `⏭️ **Skipped**` (low confidence / deferred to the user).
- Follow the glyph with an em-dash and a terse clause — `— fixed`, `— disagreed, replied`, `— already handled elsewhere`, `— verified against the model, claim doesn't hold`. Keep it to a few words; the full reasoning belongs in prose above or below the table, not crammed into the cell.
- The **File : Line** column always cites the file the finding is anchored to, even when the actual fix landed in a different file (note that in the Finding cell or in surrounding prose).
- For a comment that "Affects N files" (a provider's own cross-file annotation) or where you additionally fixed a parallel/duplicate issue you noticed elsewhere, give it its own row rather than folding it into one cell — one row per file:line touched, not one row per source comment.
- Keep rows in the order the comments were processed (typically file, then line), matching the rest of this skill's ordering convention.

## Modes

### Default: "Automatic Mode"

Automatic Mode is non-interactive and edits files only. It makes **no GitHub writes**: no reactions, replies, thread resolutions, review-body edits or PR comments. It never calls `AskUserQuestion`, never commits and never returns to a menu. The command posts the planned actions only after the commit is pushed (or, when no files changed, after showing the report), so a declined commit leaves the PR untouched.

1. Go through every comment up front to perform your analysis.
2. Act on your recommendation for each comment, based on your confidence:
  - High confidence that the action is right and the user will agree (fix, mark resolved, disagree, etc.): make any code edits now, and record each GitHub write the action needs as a planned action.
  - Low confidence, or a strong reason the user might disagree: skip it, take no action and plan none.
3. Once all fixes are applied, run validation and formatting (see **Validation & Formatting** below) once across all changed files and resolve anything it surfaces. If a fix can't be made to pass validation, flag it rather than leaving it broken.
4. Write the **Bot telemetry** verdicts file for this round before returning; the controller emits.

Return this report:

1. The findings summary in the **structured findings table format** above: one row per file:line touched, verdict glyph plus terse reason. Put fuller rationale for non-obvious verdicts in a sentence or two outside the table. Put validation status (lint/typecheck/tests) on a line beneath the table, separating pre-existing failures from regressions.
2. One line per fix: `file:line` — what changed.
3. **Planned GitHub actions**, one numbered row each: kind (`react +1` / `react -1` / `reply` / `resolve-thread` / `review-body-resolve` / `pr-comment`), everything needed to post it without re-reading the PR — comment `databaseId` (react, threaded reply), thread node `id` (resolve-thread), review `id` plus file path and comment number (review-body-resolve) — and for replies and comments the exact body, with the disclosure line already appended. Reply bodies follow the provider module's `## Prompt tips` for any required tag. `pr-comment` is a PR-level comment posted with `gh pr comment`; use it for a provider's review-body summary from §3 and for replying to a comment that has no thread.
4. `Files changed: yes|no`, followed by every path you modified, including formatter edits. The command stages exactly these paths.
5. If files changed, a proposed commit message: a subject line and a short body, with no trailer — the command appends it.

### "Quick Mode"

If invoked with "quickly", perform this skill in "Quick Mode": instead of working through the comments one-by-one, go through every comment up front and then summarize each one with the comment, your analysis, and your recommendation. Present the summary to the user, and then stop and wait for the user will tell you what to do with each one.

- **DO NOT** use the `AskUserQuestion` tool to ask the user what to do - they will tell you.

### "Slow Mode"

If invoked with "slowly", perform this skill in "Slow Mode": work through the comments one-by-one, giving the user the opportunity to fully process each comment and take action before moving to the next one.

## Error Handling

- **No PR found**: "No pull request found for the current branch."
- **No unresolved comments**: "No unresolved review comments found on this PR." In Quick and Slow Mode, start the round as §4 directs if you haven't, then close it with `fovea phase --review G ok --session <id>`.
- **GitHub API errors**: Show the error message and suggest the user check their GitHub authentication (`gh auth status`)

## Tips

- The skill processes comments in the order they appear on the PR (typically by file, then by line)
- When fixing code, always read the full context around the commented line

## Repository Detection

To determine the owner and repo:

```bash
gh repo view --json owner,name --jq '"\(.owner.login)/\(.name)"'
```

Or parse from the remote URL:

```bash
git remote get-url origin
# Parse: git@github.com:owner/repo.git or https://github.com/owner/repo.git
```

## Validation & Formatting

Before presenting any applied fix for feedback — the commit-confirmation prompt in Quick/Slow mode, or the final summary in Automatic Mode — run the repo's validation and formatting tools and resolve anything they surface. This skill runs across many repositories, so detect the tooling per-repo; never assume a specific language or package manager.

### Detection

Check in this order and use the first match:

1. **Documented commands** — a `CLAUDE.md`, `AGENTS.md`, or `README` section describing lint/format/typecheck/test commands. Prefer these over guessing.
2. **Node/JS/TS** — `package.json` present:
   - Package manager from the lockfile: `yarn.lock` → `yarn`, `pnpm-lock.yaml` → `pnpm`, `package-lock.json`/none → `npm`
   - Run whichever of `lint`, `format`/`format:check`, `typecheck`, `test` scripts are defined in `package.json`
3. **Python** — `pyproject.toml`/`setup.cfg`/`requirements.txt` present:
   - Format: `ruff format` or `black .`, whichever is configured
   - Lint: `ruff check` or `flake8`
   - Types: `mypy` if configured
   - Tests: `pytest`
4. **Rust** — `Cargo.toml` present: `cargo fmt`, `cargo clippy`, `cargo test`
5. **Go** — `go.mod` present: `gofmt -l -w` / `goimports -w`, `go vet ./...`, `go test ./...`
6. **Nothing detected** — ask the user once per session (not once per comment) which commands to run, then reuse the answer for the rest of the run. In Automatic Mode, don't ask: skip validation and say so in the validation line.

### Running

- Scope to the changed file(s) where the tool supports it (e.g. `eslint path/to/file.ts`, `ruff check path/to/file.py`) rather than the whole repo, to stay fast on large PRs.
- Run formatters first and let them auto-fix, then lint/typecheck/test.
- If a check fails because of your fix, resolve it before moving on — don't hand the user a broken build.
- If a check fails for a reason unrelated to your change (a pre-existing failure), note that rather than trying to fix it.
- Surface a one-line status alongside the diff, e.g. `✅ lint/typecheck/tests pass` or `⚠️ 2 lint errors fixed, tests pass`.
