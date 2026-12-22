---
name: coderabbit
label: Coderabbit
authors:
  - coderabbitai
  - coderabbitai[bot]
author_pattern: "^coderabbitai"
signoff_patterns:
  - "merge approved"
  - "verified successful"
unavailable_patterns:
  - "rate[- ]?limited"
  - "review paused"
request:
  method: pr_comment
  body: "@coderabbitai review"
rounds:
  unit: review
  in_flight: push
---
# Review bot: CodeRabbit

## Request a review

`fovea request-review` posts a PR comment: `gh pr comment <pr> --body "@coderabbitai review"`.

## Count rounds

One round per CodeRabbit review submitted on the PR. A round is in flight while the head commit is newer than CodeRabbit's latest review.

## Signed off

The latest CodeRabbit review on the head commit has no actionable comments and no review threads are unresolved.

## Unavailable

A CodeRabbit review body reporting that the review is rate-limited or paused means no round is coming: report it and stop waiting.

## Findings outside inline threads

CodeRabbit sometimes leaves "Outside diff range comments" **embedded in the review body** (`gh api repos/{owner}/{repo}/pulls/{pr}/reviews --paginate`). These aren't inline comments, so they are missing from the comments API.

Look for reviews where `user.login` is `coderabbitai[bot]` and `body` contains "Outside diff range". The review body has nested `<details>` blocks:

```html
<details>
<summary>⚠️ <strong>Outside diff range</strong> comments (N)</summary>
<blockquote>
<details>
<summary>app/src/main/java/com/example/Foo.kt (1)</summary>
<blockquote>
`185-210`: _🧹 Nitpick_ | _🔵 Trivial_

The actual comment content here...
</blockquote>
</details>
</blockquote>
</details>
```

Parsing: take each inner `<details>` block inside the outer block as one file; its `<summary>` gives `{file_path} ({n})`, and its `<blockquote>` holds the comment(s), separated by `---` when there are several. Each comment starts with its line number(s) (`45` or `199-210`) and severity. Skip any inner block whose `<summary>` already starts with `[RESOLVED]`: only extract unresolved comments and add them to the processing list.

These comments can't be marked resolved through the API. Resolve them by editing the review body: prefix the file's `<summary>` with `[RESOLVED]` once every comment on that file is resolved, using the reviews endpoint (not the comments endpoint):

```bash
current_body=$(gh api repos/{owner}/{repo}/pulls/{pr_number}/reviews/{review_id} --jq '.body')
escaped_path=$(echo "{file_path}" | sed 's/[][\/.^$*+?|(){}]/\\&/g')
safe_path=$(printf '%s' "{file_path}" | sed 's/[\/&]/\\&/g')
updated_body=$(echo "$current_body" | sed "s/<summary>${escaped_path} ({comment_num})<\/summary>/<summary>[RESOLVED] ${safe_path} ({comment_num})<\/summary>/")
gh api repos/{owner}/{repo}/pulls/{pr_number}/reviews/{review_id} -X PUT -f body="$updated_body"
```

## Prompt tips

Always tag `@coderabbitai` in replies to CodeRabbit comments so the bot receives the feedback. Add a 👍 reaction to a comment you fixed and a 👎 reaction to one you disagree with.
