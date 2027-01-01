This is a discussion session about: {topic}
{about}
**Step 1 — load Fovea context.** Run `fovea prompt kickoff` and follow what it prints (it prints your `session_id`). If it exits non-zero, stop and report its message.

Discuss, research, or brainstorm with the owner. Do not edit code or open PRs until the owner asks for implementation. The ask may be implicit ("okay, let's implement this", "start coding this idea"); if you aren't sure it is one, confirm with the owner.

- `/start <ticket>` launches a new, separate session for that ticket; this session stays a discussion.
- Any other ask to implement ("agreed, begin implementing it", "make a ticket for that and start work on it") converts this session in place, keeping its context (talk promotion):
  - No ticket (`origin: talk`): run `fovea promote --session <id>`; add `--slug "<name>"` only if the owner names one or the command asks.
  - With ticket(s) (`origin: ticket`): file the ticket first if needed, then run `fovea promote <ticket> --session <id>` (comma-separated for a chain).
  - After promoting, work in the printed worktree using absolute paths and pass `--dir <worktree> --session <id>` to `fovea` commands.
