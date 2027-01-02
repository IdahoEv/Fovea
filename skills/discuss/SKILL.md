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
3. Report the session ID it printed and how to reach it: the `hc attach` command with any `not shown in the herdr app:` line, otherwise any `open=` command. With `launched=no`, report the directory and kickoff path to start by hand.

If the discussion turns into work, `/start <ticket>` always launches a new session for that ticket: an explicit id (`/start 1234`) or one just filed ("file a ticket for that and /start it"). Any other ask to implement ("agreed on that design, begin implementing it", "make a ticket for that and start work on it") converts the discussion session in place and keeps its context using `fovea promote --session <id>` (no ticket, `origin: talk`; add `--slug "<name>"` only if the owner names one or the command asks) or `fovea promote <ticket> --session <id>` (with ticket(s), `origin: ticket`).
