---
name: github-review-procedure
description: Mechanics for GitHub review steps — fetching unresolved threads and review-body findings, posting reactions/replies/resolutions, findings table format, and validation detection. Referenced by review steps and commands; not invoked directly.
user-invocable: false
---

# GitHub Review Mechanics

Reference mechanics for GitHub review steps and commands (`review: github`, `/github-review-cycle`, `/github-review-round`, `/github-review-comments`, `/review-cycle`, `/review-round`).

**Disclosure line.** Every GitHub comment body posted via `gh` runs under the user's authenticated identity. Append this line to the end of every reply or comment body:

```text
\n\n_🤖 Claude-generated comment_
```

## 1. Fetch unresolved review threads and review-body findings

Identify `{owner}/{repo}` (`gh repo view --json owner,name`) and `{pr_number}` (`gh pr view --json number`).

Fetch unresolved inline threads (paginate both `reviewThreads` and each thread's `comments` when `pageInfo.hasNextPage` is true):

```bash
gh api graphql -f query='
  query($owner: String!, $repo: String!, $pr: Int!, $after: String) {
    repository(owner: $owner, name: $repo) {
      pullRequest(number: $pr) {
        reviewThreads(first: 100, after: $after) {
          pageInfo { hasNextPage endCursor }
          nodes {
            id
            isResolved
            comments(first: 20) {
              pageInfo { hasNextPage endCursor }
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

For any thread whose `comments.pageInfo.hasNextPage` is true, query `node(id: $threadId) { ... on PullRequestReviewThread { comments(first: 100, after: $commentAfter) { pageInfo { hasNextPage endCursor } nodes { id databaseId body path line author { login } } } } }` until `hasNextPage` is false.

Fetch review-body findings (bots sometimes leave findings only in a review body with no inline thread):

```bash
gh api repos/{owner}/{repo}/pulls/{pr_number}/reviews --paginate
```

For each enabled bot provider module at `${CLAUDE_PLUGIN_ROOT}/assets/prompts/providers/bot/<name>.md`, follow its `## Findings outside inline threads` section to parse review-body findings and note its resolution workaround.

## 2. Post GitHub actions

Post only after any fix commit has been pushed.

- **React (+1 / -1)** (review-bot comments when the provider's `## Prompt tips` calls for it):

  ```bash
  gh api repos/{owner}/{repo}/pulls/comments/{comment_id}/reactions -X POST -f content="+1"  # or "-1"
  ```

- **Reply in thread** (`{reply_text}` must end with the disclosure line):

  ```bash
  gh api repos/{owner}/{repo}/pulls/{pr_number}/comments -X POST -f body="{reply_text}" -F in_reply_to={parent_comment_id}
  ```

- **PR-level comment** (review-body summary or comment without a thread):

  ```bash
  gh pr comment {pr_number} --body "{body_with_disclosure}"
  ```

- **Resolve inline thread** (bot threads only — never resolve a human reviewer's thread):

  ```bash
  gh api graphql -f query='
    mutation($threadId: ID!) {
      resolveReviewThread(input: {threadId: $threadId}) { thread { isResolved } }
    }
  ' -f threadId="{thread_id}"
  ```

- **Review-body resolution**: follow the provider module's `## Findings outside inline threads` workaround.

## 3. Structured findings table format

Open and close with `---` horizontal rules, a one-line heading naming the round and sources, and one table:

| # | File : Line | Finding | Verdict |
|---|---|---|---|
| 1 | `path/to/file.ts:42` | One-sentence statement of the finding | ✅ **Valid** — fixed |
| 2 | `path/to/file.ts:88` | One-sentence statement of the finding | ❌ **Rejected** — one-clause reason |
| 3 | `path/to/other.ts:12` | One-sentence statement of the finding | ⚠️ **Partially valid** — one-clause nuance |

Lead Verdict with `✅ **Valid**`, `❌ **Rejected**`, `⚠️ **Partially valid**`, or `⏭️ **Skipped**` followed by an em-dash and a terse clause. Use one row per `file:line` touched, in file then line order.

## 4. Validation and formatting detection

Check in order and use the first match:

1. **Documented commands** in `CLAUDE.md`, `AGENTS.md`, or `README`.
2. **Node/JS/TS** (`package.json`): package manager from lockfile (`yarn.lock` / `pnpm-lock.yaml` / `npm`), run defined `format`, `lint`, `typecheck`, `test` scripts.
3. **Python** (`pyproject.toml` / `setup.cfg`): `ruff format` or `black`, `ruff check` or `flake8`, `mypy`, `pytest`.
4. **Rust** (`Cargo.toml`): `cargo fmt`, `cargo clippy`, `cargo test`.
5. **Go** (`go.mod`): `gofmt -l -w`, `go vet ./...`, `go test ./...`.
6. **Nothing detected**: ask once in interactive mode; skip and note it in non-interactive mode.

Scope to changed files where supported; run formatters first, then lint, typecheck and tests. Report pre-existing failures separately from regressions.
