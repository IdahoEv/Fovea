---
name: project-review-apply
description: Run /project-review, then act on its report per project-review.md § Actions (file tickets, queue closures, deliver the report)
argument-hint: "[--force] [--window N]"
---

# Project Review Apply

```text
/project-review-apply               # review, then act per § Actions and § Delivery
/project-review-apply --force       # bypass the activity gate
```

**Step 1 — load Fovea context.** Run `fovea prompt project-review-apply` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the session rules, provider modules, and settings it prints; settings it prints override numbers written below.

The scheduled-run entry point: a scheduler's stored prompt is this command alone. All logic lives in `project-review-apply-procedure`; this session is the launcher.

Every ticket filed includes a `Fovea Workstream Slug: <slug>` line in its body, following the workstream naming default printed in step 1 (2–5 lowercase words, no ticket key, no filler).

Load the `project-review-apply-procedure` skill and follow it with the arguments given. In a cloud session, run the host adapter's run protocol first (`workflow/adapters/claude-cloud.md`) so the workflow tools and the `gh` shim are on `PATH`.
