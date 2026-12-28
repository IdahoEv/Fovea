# Scheduling the project review

Run `/project-review-apply` on a schedule from a machine you control. Anthropic-hosted cloud scheduled tasks can't run it: their GitHub proxy [rejects the GraphQL calls](https://code.claude.com/docs/en/cloud-environments#github-proxy) behind `gh issue list` and `gh repo view`, and a cloud session doesn't have your `fovea` CLI, user-level plugin or personal overlay.

## Machine requirements

Everything here is per machine. Set it up again on each host that runs the schedule.

| Requirement | Check |
| --- | --- |
| Claude Code, logged in (the review runs only on Claude Code) | `claude --version`, then `/status` in a session |
| Fovea [installed](../README.md#install), and its plugin loaded in Claude Code | `claude plugin list` shows `fovea` |
| `gh` logged in with read access to issues, plus write access if the run files tickets | `gh auth status` |
| `fovea`, `claude`, `gh` and `git` on the scheduler's `PATH` | schedulers don't read your shell profile |
| A clone of the project that can `git fetch origin` without prompting | `git fetch origin` |
| The overlay, unless the repo commits its own settings file | `fovea project-config find project-review.md` |
| The machine is on and awake at run time | |

Give the schedule its own clone, or one you rarely touch. The review reads `origin/<default>`, but settings and `file:` output come from the checkout it starts in. The run doesn't update that checkout: if the repo commits its settings or review-state docs, `git pull --ff-only` before runs, or they go stale. Queued ticket closures are written to the `pending-actions` file in this clone and left uncommitted; if upstream changes that file, the pull can fail until you clear it.

## Stored prompt

Store exactly this, and nothing else:

```text
/project-review-apply
```

The procedure ships with Fovea and the project's settings live in `project-review.md`, so the schedule never needs editing when either changes.

## Seed the settings

From the clone:

```sh
fovea project-config init
```

This creates `project-review.md` under `~/.config/fovea/projects/<owner>/<repo>/` without overwriting an existing one. A `.claude/project-review.md` committed to the repo replaces it, and travels with the clone.

Fill in what you want reviewed. Values left in `<...>` form count as unset.

| Section | Controls |
| --- | --- |
| Plans, Scope, Invariants | What the lenses check against |
| Cadence | The activity gate |
| Actions | Ticket filing, closure queue, doc PR; all off means report-only |
| Review state | The only paths a run may edit |
| Delivery | Where the report goes |

Start report-only, and turn actions on after reading a few reports. Leave `doc-pr` off for scheduled runs: it opens the PR with `fovea open-pr`, which fails in a clone with no Fovea workstream record.

## Delivery

| `## Delivery` | Report goes to | Needs |
| --- | --- | --- |
| `inline` (default) | The run's own session or stdout | Somewhere to read it: Desktop keeps the session, cron and launchd need a log file |
| `file:<path>` | That file, relative to the clone, uncommitted | Put a date-free path under a gitignored directory; each run overwrites it |
| `email:<address>` | Mail | A Gmail-type MCP connector available to scheduled runs; a connector that can only draft leaves a draft |

`fallback:` (`inline` or `file:<path>`) applies when there is no mail connector or the send fails. The run ends by naming the channel it used.

## Choose a cadence

Pick an interval per project, by how fast it changes:

| Project | Interval | `Window:` |
| --- | --- | --- |
| Daily commits | Weekly | `7` |
| A few commits a week | Every two weeks | `14` |
| Maintenance only | Monthly | `31` |

- Keep `Window:` at least as long as the interval. With a shorter window, commits made early in the interval don't open the gate.
- A run with no commits in the window stops at the gate and delivers nothing.
- `Activity globs:` lists the paths that trigger a run. Changes elsewhere, such as to generated files, don't open the gate.
- When earlier sweeps are on record (review-state docs or history), a finding left unticketed for three of them escalates one severity level, so a shorter interval escalates sooner.

## Schedule it

### Claude Desktop

Create a [local scheduled task](https://code.claude.com/docs/en/desktop-scheduled-tasks) (**Only on this computer**) with the clone as its folder and the stored prompt as its instructions. Then:

1. Choose a permission mode that won't stop to ask, such as auto mode.
2. Click **Run now**, and approve anything it still asks about.

Runs happen only while the app is open and the computer awake.

### cron or launchd

```sh
cd /path/to/clone && claude -p "/project-review-apply" --permission-mode auto >> ~/project-review.log 2>&1
```

A `-p` run can't answer a permission prompt, so anything the mode doesn't allow is denied. Read the log after the first scheduled run.

- Set `PATH` in the job itself. cron and launchd start with a minimal one.
- On macOS, prefer a LaunchAgent to cron: it runs inside your login session, where Claude Code and `gh` keep their credentials in the keychain.

## First run

Run `claude -p "/project-review-apply --force" --permission-mode auto` from the clone, with the same `PATH` the scheduler will use. `--force` skips the activity gate. Check that the report arrives on your delivery channel and that nothing was denied.
