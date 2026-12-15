## Workstream naming

A workstream's slug names its branch, worktree, session and PR, so it must be recognizable at a glance.

- 2–5 lowercase words that say what changes, distilled from the ticket title or the session's goal: `add widget export`, not `implement the feature requested in ticket 7`. Each word is at most 30 characters.
- No ticket numbers, dates, or filler (`the`, `a`, `update`, `misc`); the key (`Is7`, `sc-88`) is added by the naming templates.
- The title can be a full sentence; the slug stays short. Never rename a branch or worktree to follow a later slug change.

## Suggested workstream slug on tickets

- A drafted ticket body includes `Fovea Workstream Slug: <slug>` in plain text, following the rules above.
- `fovea start` takes the slug, branch, worktree, session label and PR name from the head ticket's line; an explicit `--slug` overrides it.
- In a chain, later tickets may carry their own lines, but the chain uses the head ticket's line.
- The first such line outside a code block decides; a missing, empty or malformed line falls back to distilling the head ticket's title.
