---
name: discuss
description: Open a non-ticket session to discuss, research, or brainstorm a topic in this project
argument-hint: <topic> [short description]
---

# Discuss

Launches a separate session in this repository's main checkout for a discussion, research or brainstorm. No worktree, branch or workstream is created; the session is tagged `talk`.

**Step 1 — load Fovea context.** Run `fovea prompt discuss` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message.

## Steps

1. Take the topic from `$ARGUMENTS` (first phrase) and an optional short description (the rest). With no topic, ask for one.
2. Run `fovea discuss "<topic>" "<description>" --session <id>`. It writes a kickoff, declares the pending launch, and launches the session with your agent's launcher. The memory guard can block a launch (exit 3): report its output and stop.
3. Report the session ID it printed, or, with `launched=no`, the directory and kickoff path to start by hand.

If the discussion later becomes work, the user runs `/start` with a ticket in that session or a new one.
