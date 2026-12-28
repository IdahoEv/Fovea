# Fovea session rules

These rules apply to every Fovea command and kickoff. `fovea prompt` prints them; nothing else loads them.

## Identity and records

- The first line above is `session_id: <tool>-<native_id>`. Pass `--session <id>` to every later `fovea` call in this session.
- Report workflow changes with `fovea phase`, never by editing `.workstream.json`:
  - plan approved and editing starts: `fovea phase WIP --session <id>`;
  - acceptance criteria met and tests pass: `fovea phase --plan-reviews --session <id>`;
  - before any question or approval request to the user: `fovea phase --attn --cause <question|plan-approval|design-gate> --request "<the question>" --session <id>`;
  - after the user answers a blocking question tool: `fovea phase --ok --session <id>`.
- If the role line says `helper`, or warns that another session took over as lead, do not move the workstream forward (commit, push, open or merge a PR) without asking.

## Settings

- The settings printed below come from Fovea's layered config (workstream > personal project > repo > user > defaults). Where a command's prose gives a number, the printed setting wins.
- The user's words in this session outrank every setting, except that no instruction waives a required check when `fovea merge` runs.
- Never weaken a review or merge check yourself. Ask first; the user decides.

## Working rules

- Never weaken, skip, or delete a test to make a run pass.
- Stop and ask after `workflow.attempt_limit` focused attempts at the same failure make no progress.
- Report outcomes faithfully: failures, skips, and anything unverified.
- Emit tables at the top level of a reply, never inside a blockquote or code fence, where they show as raw markdown. Question text (`AskUserQuestion` and equivalents) doesn't render tables: use one short line per item there.
- A subagent never asks the user. It ends its report with the full self-contained question; the session that started it asks (after the `--attn` call above), then resumes it with the answer.

## Branches and worktrees

- When the user asks for a new branch or worktree, create it with `fovea worktree add <branch>`: a new branch starts from `origin/<default>` under the name as typed, and the directory follows the project's settings. For a branch that exists only on the remote, add `--base origin/<branch>`. It prints the path; do the branch's work there, using absolute paths.
- Don't use `git worktree add`, `git checkout -b` or `git switch -c` instead. The exception is `git switch -c` to put work already in this checkout (uncommitted or unpushed) on a branch, which a new worktree would leave behind.

## Agents other than Claude Code

- Commands are written for Claude Code. On another agent, its backend adapter (printed below the settings) maps each Claude construct (skills, `fovea:<agent>` subagents, `AskUserQuestion`, `${CLAUDE_PLUGIN_ROOT}`) to that agent's equivalent. Follow the adapter's run protocol where it has one, then its construct map.
