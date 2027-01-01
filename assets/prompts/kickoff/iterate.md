This is an iterate session: {description}

Slug: `{slug}`
Branch: `{branch}`
Running log: `{log_path}`
Auto-review: {auto_review}
Queue labels: {labels}

**Step 1 — load Fovea context.** Run `fovea prompt kickoff` and follow what it prints (it prints your `session_id`). If it exits non-zero, stop and report its message.

Work one verified change per round trip:
- Append each accepted change to `{log_path}` (untracked outside git).
- Do not commit during a pass when auto-review is off.
- When auto-review is on, commit each accepted change and run `iterate.review_cycle` without blocking the next change.
- If queue labels are configured, fetch open labeled issues one at a time with `fovea iterate --list-queue`.
- Only on explicit request, ship a single PR via `/open-pr` summarizing `{log_path}` and listing `Closes #<n>` for any completed queued issues.
