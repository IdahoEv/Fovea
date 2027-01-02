---
name: start
description: Start a tracker ticket (or a comma chain) in its own worktree, workstream record and agent session. No id lists the open tickets and asks which one.
argument-hint: <ticket id | id,id chain> [more groups...]
---

# Start a Ticket

Prepares a worktree, workstream record and kickoff for a ticket, then launches a session for it. Takes a ticket id (`/start 22`). No id → list the open tickets (tracker module: "List open tickets") and ask which one.

**Step 1 — load Fovea context.** Run `fovea prompt start` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the session rules, provider modules, and settings it prints.

**Groups and chains.** Arguments are space-separated groups; a group is one id or a comma list (`/start 12,13 14`, the line `/pick` ends with). Each group gets its own worktree and session: run steps 2–4 once per group, in order, finishing one group's launch before the next. A comma group is a chain: one worktree, branch, kickoff and session for all its tickets, named from the first.

## Steps

### 2. Run the start command

Run `fovea start <group> --session <id>` from the repository (any checkout of it). It:

- fetches the tickets (tracker module: "Fetch a ticket"), names the workstream from the head ticket's `Fovea Workstream Slug` line or its title (see the naming default printed in step 1), and creates the worktree and branch beside the main checkout;
- writes `<worktree>/.workstream.json` (`stage: plan`) and the open-workstream index entry;
- marks each ticket in progress;
- renders the kickoff (step 1 of which runs `fovea prompt kickoff`) into the worktree state dir (`<state-root>/worktrees/<hash>/`);
- writes the pending-launch file, then launches the session as the workstream's lead with the launcher for your agent (`launch.launcher`; `bg` on Claude Code on macOS, `opencode` on OpenCode, `codex` on Codex, `agy` on agy, `none` elsewhere). In a herdr terminal, Claude Code's default is instead an interactive session in a herdr tab or terminal (`launcher=claude`).

Useful flags: `--slug "<2-5 words>"` to override the head ticket's slug line or when its title distills badly; `--launcher none` to prepare without launching; `--relaunch` only when the existing lead is gone. The memory guard can block a launch (exit 3): report its output and stop. Never pass `--force` yourself; only the user may override it.

It prints `worktree=`, `branch=`, `workstream=`, `kickoff=`, `launcher=`, `launched=` and, when known, `session=`.

### 3. Check the ticket state

Read each ticket back (tracker module: "Fetch a ticket"). If it is not in progress, repair it with the tracker module's "Mark in progress" action; if that fails, say so in the report.

### 4. Report

One line per group: ticket(s), worktree, branch, workstream ID, session ID or how to start it (`launched=no`: give the worktree and kickoff paths and say which agent to start there). When `launcher=none`, give the single `manual=` line (`fovea takeover --here --kickoff`) so the hand-started session links as lead and loads the kickoff in one step. When `fovea start` printed an `hc attach` command, give it, with any `not shown in the herdr app:` line, and leave out `open=`. Otherwise, when it printed `open=`, give that command: it is how the owner reaches a session that has no terminal. Do not move into the new worktree yourself; the launched session does the work.

## Failures

- A failed fetch, worktree creation or launch stops that group; report it and continue with the next group only if the failure was specific to that ticket.
- On OpenCode, `opencode` opens the TUI in the first that applies: a herdr tab when the herdr app window is open; a herdr terminal when `hc` answers (`fovea start` prints its `hc attach` command); a Terminal.app tab when the caller runs in Apple_Terminal or iTerm.app on macOS. Otherwise (including tmux and VS Code terminals) it runs headless. `opencode-terminal` forces a Terminal.app tab; `opencode-headless` forces detached `opencode run`. Fovea links its chosen session ID as soon as the target opens. Check with `fovea list`.
