---
name: local-review-cycle-procedure
description: Mechanics for local review steps — lens discovery, launching read-only reviewers or external runners, and drafting pr-draft.json. Referenced by review steps and commands; not invoked directly.
user-invocable: false
---

# Local Review Mechanics

Reference mechanics for local review steps in the declared cycle (`review: local`, `/local-review-cycle`, `/local-review-round`, `/review-cycle`, `/review-round`).

## 1. Discover and select lenses

Selection is driven by each lens's `use_when:` frontmatter key (`pr-lens-contract` holds the convention). Read the keys from every tier at once:

```bash
CFG="${XDG_CONFIG_HOME:-$HOME/.config}/fovea"
rg -H --no-messages '^(name|use_when):|^description:.*Use when:' "${CLAUDE_PLUGIN_ROOT}/agents" .fovea/agents "$CFG/projects/<owner>/<repo>/agents" "$CFG/agents" .claude/agents docs/local/reviewers
```

- Read the project's `CLAUDE.md` or `AGENTS.md` and any referenced review documentation first.
- Discovery is additive, in this order: Fovea's defaults (`${CLAUDE_PLUGIN_ROOT}/agents/`, launched as `fovea:<name>`), `.fovea/agents/`, `~/.config/fovea/projects/<owner>/<repo>/agents/`, `~/.config/fovea/agents/`, `.claude/agents/`, and `docs/local/reviewers/`. Subdirectories are scanned recursively.
- **Names must be distinct.** A custom lens never replaces an earlier-discovered one: on a `name` collision, keep the earlier file, skip the later one, and warn in the report naming the skipped path.
- Candidates outside `${CLAUDE_PLUGIN_ROOT}/agents/` and `.claude/agents/` are not registered agent types: read the file, honor its `model` frontmatter if set, and run it as a `general-purpose` subagent whose brief is the file body prefixed with `BASE`, exact diff scope, ticket criteria, already-triaged findings, and `pr-lens-contract`.
- Match each candidate's `use_when:` against `git diff --name-only BASE...HEAD` and the diff's risk signals. A file with no `use_when:` whose single-line `description` ends in a `Use when:` clause is still selected (note its path for migration in the report).
- Read `reviews.<name>.runners`, `reviews.<name>.pick`, `reviews.<name>.split` (default `lens`), and `reviews.<name>.require` (combined across layers) from `fovea config explain`. Always include lenses listed in `reviews.<name>.require`.
- Choose the smallest set whose `use_when:` conditions cover the diff's risks. Do not send code lenses a prompt-only diff, do not add a syntax lens, and do not invent or register new lenses during a review.

## 2. Launch fresh read-only reviewers

- Every round's diff scope is `BASE...HEAD`.
- Launch according to `reviews.<name>.split`:
  - `lens` (default): one reviewer session per lens per picked runner.
  - `model`: one reviewer session per picked runner holding all selected lenses.
- When `reviews.<name>.runners` is configured, launch through `fovea run-reviewer` (outside the host sandbox when required) with `--review <name>`, `--base <BASE>`, `--lenses`, `--criteria`, `--triaged`, and `--session <id>` (plus any `--runner` override named in the session; stop and ask if a named override is unavailable). Record any `fallback_notes` for the report.
- When no runners are configured, launch fresh same-model subagents in parallel when they inspect the same committed diff. Pass `BASE`, exact diff scope, ticket acceptance criteria, and `$dir/ledger.md` (if present) as already-triaged findings. Never pre-read the implementation on a reviewer's behalf or pass implementer reasoning.
- If **any** runner returns `DESIGN: unsound` (`design.verdict == "unsound"`) with a concrete, materially better alternative, record it verbatim so triage stops for the design gate before any code changes.

## 3. Draft `pr-draft.json`

Have a fresh subagent read `git diff <BASE>...HEAD` only and write `pr-draft.json` in `$(fovea state-dir)` (create the dir first):

```json
{"base": "<BASE>", "head": "<sha>", "summary": ["<at most 3 one-line bullets>"], "judgment": ["<at most 3 one-line items, or none>"]}
```

State `git rev-parse HEAD` literally as `<sha>`. If later fix commits move HEAD, relaunch the draft subagent at the final HEAD before `/open-pr`.
