---
name: finalize
description: "Post-merge housekeeping for a feature branch: verify the PR merged, close the ticket, sync the base branch, remove the worktree + branch. Run from the worktree of the branch you just merged. Makes **no code changes**."
---

# Finalize & Clean Up a Merged Branch

Post-merge housekeeping for a feature branch: verify the PR merged, close the ticket,
sync the base branch, remove the worktree + branch. Run from the worktree of the branch
you just merged. Makes **no code changes**.

**Step 1 — load Fovea context.** Run `fovea prompt finalize` (add `--session <id>` when a `session_id:` line is already in this conversation). If it exits non-zero, stop and report its message. Follow the session rules, provider modules, and settings it prints; settings it prints override numbers written below.

## Steps

### 1. Run

```bash
fovea finish
```

Add `--session <id>` when a `session_id:` line is already in this conversation. It does the whole
clean path without a model turn: merge proof against the PR and `origin/<base>`, GitHub ticket
close, base pull, release of this workstream's sessions and its record, worktree + branch removal,
and shutdown of this session. Nothing changes until the merge is proven and the worktree is clean.
Act on the exit code:

- **0** — done. Relay the printed lines (including any `not shut down:` line and closing notice) and
  stop. Write no report.
- **2** — `stopped=<verdict>` with `reason=`: nothing was touched. Relay why (`no-pr`/`not-merged`:
  nothing to finalize yet; `local-commits`: work the PR never contained, named in `reason=`;
  `not-on-base`: the base was rewritten or the merge reverted; `pipeline_failed`: a post-merge
  check on the base branch failed, named with its URL in `reason=`; `pipeline_pending`: post-merge
  checks were still pending after waiting). Delete nothing.
- **3** — `handoff=<reason>` with `detail=` and `done=` (steps already complete — don't redo
  them). Resolve just that reason (step 2), then re-run `fovea finish` (add `--ticket-closed`
  after a Shortcut close). Relay any closing notice printed after `done=`.
- **4** — `blocked: <reason>`: uncommitted or untracked files, or git cannot read the status.
  The record stays, the row shows `[!]` naming the blocker. List what is dirty and **stop**; don't
  discard work. If the repo has `.claude/finalize-notes.md`, read it first — it may name
  regenerable files safe to discard. A later `fovea finish` on a clean worktree clears the alert.
- **1** — usage or precondition error: relay stderr and stop. Delete nothing.

### 2. Handoff reasons

- **`shortcut`** — close `sc-<ticket_id>` with the **MCP tools**, never the CLI (`short
  story update --state` prints `Error fetching story NaN` and still exits 0). Read with
  `mcp__shortcut__stories-get-by-id`; if not done-type, `mcp__shortcut__workflows-get-default`
  lists states with a `type`. Several may be done-type ("Merged to Development", "On Release
  Candidate (Staging)", "Completed"); merging to the base usually means the **first**. If
  more than one is plausible and the repo config doesn't say, **ask** — overshooting
  misreports release status. Apply with `mcp__shortcut__stories-update`
  (`workflow_state_id`), read it back, then `fovea finish --ticket-closed`. Without the
  MCP tools, say so and name the state to set by hand.
- **`squash-merged`** / **`unknown`** — the merge isn't proven: the PR says merged but the
  merge commit or base ref couldn't be checked, or gh/the base couldn't be read. Say which
  signal was missing and check the host by branch name if you can. Report and stop, deleting
  nothing; the user decides.
- **`unclaimed-ticket`** — an open ticket the PR never closed (a draft PR from a stopped
  chain). Leave it open and report it as unfinished; finish the rest by hand.
- **`needs-pull`** — `git pull --ff-only` failed in the base worktree, so the base is
  behind the merge. Report `detail=`; once the user has brought the base up to date, re-run
  `fovea finish`.
- **`ticket-unreadable`** — `gh` failed on the issue or PR. Report the error.
- **`checks-unreadable`** — `gh` failed to read post-merge checks on the merge commit. Report the
  error and stop, deleting nothing.
- **`locked`** — a background agent-view session holds the worktree and no calling session
  was identified, or it could not be shut down (see `detail=`). Don't force with `-f -f`. The user stops that session (`Ctrl+X` on its row
  in `claude agents`, or `claude stop <id>`), runs `git worktree unlock <worktree>`, then
  re-run `fovea finish`.
- **`sessions-running`** — relay `detail=`; the user stops the named sessions and runs `fovea
  dismiss <id>` for any still named after that (a stopped OpenCode session stays named), then
  re-run `fovea finish`. Don't remove the worktree by hand.
- **`no-base-worktree`** — report `detail=` and `done=`; the user finishes by hand.
- **`remove-failed`** — the record stays `cleanup-pending` (`[CLEANUP]` in `fovea list`). Report
  `detail=`; once its cause is fixed, `fovea finish` from the worktree, or `fovea finish
  --branch <branch>` from the base checkout if the worktree is gone, does only the removal.
- **`branch-moved`** — a pending cleanup's checkout changed branch or gained commits. Report
  `detail=` and delete nothing. If `detail=` says `fovea finish` proves the merge again, the
  workstream is active again; run that only with the recorded branch checked out.
- **`no-record`** — a topic-branch worktree with no workstream record. Report it; `fovea worktree
  prune --yes` removes it once landed.

To sweep merge-proven worktrees and branches, run `fovea worktree prune` (dry run), then
`fovea worktree prune --yes` for unrecorded leftovers. Recorded workstreams stay for
`fovea finish`; `fovea worktree prune --cleanup --yes` runs merge-proven recorded workstreams
through `fovea finish`, closes stale records, and stops sessions on unrecorded ones. It leaves
dirty, locked, pending, or finish-handoff candidates listed.

### 3. Report (handoff or failure only)

```
Not finalized <ticket-ref>: <handoff reason or stop>
- Done: <done= steps>
- Outstanding: <what remains and who does it>
- Ticket state: <closed | just set to "<state>" | was already "<state>">
```

`<ticket-ref>` uses the scheme's dialect (`#42`, `sc-74085`). Report the ticket state you
**read back** after writing. Leave the phase at `MERGED`.
