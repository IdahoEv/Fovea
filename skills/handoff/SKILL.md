---
name: handoff
description: Pass this workstream to another agent (claude, opencode, codex or agy) with a written summary, for example when this session is running low on quota.
argument-hint: "<claude|opencode|codex|agy>"
---

# Hand the workstream to another agent

**Step 1 — load Fovea context.** Run `fovea prompt handoff` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the session rules and settings it prints. Only the lead can hand off: if the `role:`
line it prints is not `lead`, do not commit; report that and point to `fovea takeover`.

The argument names the agent that takes over. Without one, ask which and stop.

## Steps

### 1. Reach a stable state

Finish the write in progress and start nothing new. Commit the work so far if you can; this
command is the request to commit. Do not push. If the work cannot be committed, say why in
the summary.

### 2. Write the summary

Write it to a new temporary file:

- what is done, and what is left;
- where work stopped and the next step;
- test state: what was run, what fails, what was not run;
- uncommitted files, decisions made, and questions still open.

### 3. Hand off

```bash
fovea handoff <agent> --summary-file <file> --session <id>
```

It waits up to 3 minutes for the new session, so allow at least 4 minutes before the
command is cut off.

- **0** — the new session is lead. Relay what it printed, including any `hc attach` command, and do no more work here.
- **1** — relay the error. This session keeps the lead unless the error says it is not the
  lead. Do not retry or run `fovea takeover` without asking.
