This is an iterate session: {description}

Slug: `{slug}`
Branch: `{branch}`
Running log: `{log_path}`
Auto-review: {auto_review}
Verify: {verify}
Queue labels: {labels}

**Step 1 — load Fovea context.** Run `fovea prompt kickoff` and follow what it prints (it prints your `session_id`). If it exits non-zero, stop and report its message.

Work one verified change per round trip:
- Append each accepted change to `{log_path}` (untracked outside git).
- Run the configured `iterate.verify` command when set.
- Do not commit during a pass when `iterate.auto_review` is `false`.
- When `iterate.auto_review` is `true`, commit each accepted change and run `/local-review-cycle` using `iterate.review_cycle` (default `[{{"review": "local"}}]`, which delegates rounds/runners to `reviews.local`) without blocking the next change.
- When queue labels are configured (`iterate.labels` or `--label`), fetch the matching open issues JSON with `fovea iterate --list-queue` (pass the same `--label` flags when not set in `iterate.labels`) and work through them one at a time.
- Only on explicit request, ship a single PR via `/open-pr` summarizing `{log_path}` and listing `Closes #<n>` for any completed queued issues.
