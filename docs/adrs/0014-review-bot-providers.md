# ADR-0014: Review-bot providers

- **Status:** Accepted (2026-12-20)
- **Milestone:** M1b
- **Related:** [0006](0006-settings-layers-and-required-checks.md), [0007](0007-prompt-ownership.md), [0009](0009-agent-capability-contract.md)
- **Sources:** Fovea #8

## Decision

Review-bot knowledge lives in one provider module per bot: `assets/prompts/providers/bot/<name>.md`. A module is YAML frontmatter (the data scripts and code read) plus Markdown prose (what `fovea prompt` prints and agents follow). Adding a bot means adding this file and configuring `reviews.<name>.reviewer`; no code changes. Copilot (`copilot`) and CodeRabbit (`coderabbit`) are the shipped providers.

| Selection | Contract |
|---|---|
| Provider name | `reviews.<name>.reviewer`; layers `URPW`; D sets `reviews.github.reviewer: copilot` |
| Enabled | review entry has `source: github` and `enabled` not `false`; duplicate reviewer names print once |
| Prompt | `fovea prompt` prints the prose (frontmatter stripped) of each enabled provider only |
| Scripts | `fovea review-bots` prints the enabled providers' data as a JSON array; scripts call it and exit 5 with a diagnostic when it fails or prints a non-array |
| Trigger | `reviews.<name>.trigger`, values `open` (bot reviews when the PR opens), `push` (on every push), or `request` (only on request); layers `URPW`; D sets `request` for `github`. This is per-review settings, not provider data. |

### Frontmatter fields

| Field | Meaning |
|---|---|
| `name` | Provider id; matches the file stem and `reviews.<name>.reviewer` |
| `label` | Short name shown in the review-rounds status line |
| `authors` | Bot login strings as GitHub reports them |
| `author_pattern` | Regular expression matched against a review or comment author login |
| `signoff_patterns` | Regular expressions for whole-line all-clear markers in a review body |
| `unavailable_patterns` | Case-insensitive regular expressions for a review body meaning the bot could not run |
| `request.method` | `reviewer` (with `handle`), `pr_comment` (with `body`), or `none` |
| `rounds.unit` | `review` — one round per submitted review |
| `rounds.in_flight` | `request` (in flight after a request until a review or notice answers it), `push` (head commit newer than the last review), or `none` |

The Markdown body carries the same `##` sections in every module: Request a review, Count rounds, Signed off, Unavailable, Findings outside inline threads (body parsing and its resolution workaround), and Prompt tips (reactions, reply tagging).

### How code and prompts use it

- `commands/prompt.py` prints enabled provider prose for commands that declare `providers: [bot]`.
- `commands/open_pr.py` requests the first review when the review entry's `reviews.<name>.request` is not false and its `reviews.<name>.trigger` is `request`, or when `--review <provider>` names an enabled provider; `--review none` suppresses.
- `commands/request_review.py` dispatches each enabled provider by `request.method` through the forge primitives `request_reviewer` and `post_pr_comment`.
- `/github-review-comments` passes the enabled provider names to the repair agent in its `Bots:` kickoff line. The procedure reads each named module for review-body findings and reply tips.
- `github-review-poll.sh` reads `author_pattern`, `signoff_patterns`, and `unavailable_patterns`; `fovea review-state` reads `author_pattern`, `unavailable_patterns`, `label`, and `rounds.in_flight`.
- Triggers are read by `/open-pr`, `fovea request-review`, `/github-review-comments` step 7, and the `fovea next` GitHub review step.

## Consequences

- Outside provider modules and tests, no bot name or login is hardcoded; adding a bot changes a module and settings only.
- `reviews.<name>.trigger` replaces the assumption that a bot always reviews on push or only on request.
