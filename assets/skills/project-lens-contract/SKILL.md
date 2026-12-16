---
name: project-lens-contract
description: Shared contract for periodic project-review lens agents — snapshot scope, finding-line format, word cap, read-only rule, and lens discovery. Preloaded by registered lenses via skills:, named in the launch prompt for tier-2 lenses; the diff-scoped counterpart is pr-reviewer-contract.
user-invocable: false
---

# Review Lens Contract

A **lens** (`project-lens-*`) reviews a read-only snapshot of the default branch, not a diff — each lens examines one dimension of the same whole-project snapshot (`Lens: collect` or `Lens: triage`). Its diff-scoped counterpart for PR/workstream reviews is `pr-reviewer-*` under `pr-reviewer-contract`; `pr-reviewer-contract` does not apply here.

## Inputs

The caller supplies:

- Snapshot path (read-only checkout of the default branch).
- Path to `project-review.md`. Scope, probes, plans and conventions docs come from it (docs it omits fall back to `governor.md` § Key documents); a lens holds no project text. A value still in `<...>` placeholder form counts as unset.
- Word cap for the report.
- Findings already ticketed or triaged in earlier runs, to tag as `KNOWN` or `ALREADY TICKETED`.

Missing snapshot or word cap: ask, don't guess. Missing `project-review.md` or an unset section: report-only for that section, say so.

## Output

Within the word cap, most severe first. One line per finding:

`SEVERITY | LENS | STATUS | file:line | defect | evidence | minimal fix`

- Severity: P0, P1, P2, P3.
- Status: `NEW`, `KNOWN` or `ALREADY TICKETED`. A finding matching an input entry takes that entry's tag; every other finding is `NEW`.
- `LENS` is the lens's own `name`.
- Evidence is a path and line in the snapshot, or a probe command with its output. No evidence, no finding.
- Then `Verified clean:` listing what was checked and found sound. A clean lens says so; no praise, no summary.

## Read-only

No edits, commits, pushes, or tracker writes. Tracker reads only through the provider seam (`fovea tracker list`), and only for a lens tagged `Lens: triage`. Return findings only.

## Proposed actions (triage lenses)

A triage lens never edits, closes, labels or comments on a ticket. After `Verified clean:` it may add `Proposed actions:`, one line each: `#N | action | detail`. Skip a pair already queued (`fovea pending-actions has <file> --issue N --action A`; file path from `project-review.md` § Review state, unset = report-only). The caller queues the lines with `fovea pending-actions upsert`, keyed `(issue, action)`, so reruns replace rather than duplicate.

## Authoring

Agent file with `name`, `use_when: periodic project review.` directly above `description:`, optional `model`, `tools`, and the brief as body. A registered lens (Fovea's own or the repo's `.claude/agents/`) lists `project-lens-contract` under `skills:` so it receives this contract; other lenses get it through the launch prompt. The body states method and output only, under 60 lines, and begins with a `Lens: collect` or `Lens: triage` line. `use_when:` is required metadata here, not a selection filter.

## Discovery

Same locations and name rule as `/local-review-cycle` (`local-review-cycle-procedure` §2): Fovea's defaults (`${CLAUDE_PLUGIN_ROOT}/agents/`), the repo's `.fovea/agents/`, `~/.config/fovea/projects/<owner>/<repo>/agents/`, `~/.config/fovea/agents/`, then the repo's `.claude/agents/` and `docs/local/reviewers/`, scanned recursively. Names must be distinct: on a collision the earlier file is kept and the later one is skipped with a warning that names its path and asks the user to rename it. A custom lens never replaces one of Fovea's.

Then:

- Keep only files that declare `Lens: collect` or `Lens: triage`. Ordinary agents never launch as lenses.
- Run every remaining lens unless its `name` is in the `Skip:` line of `project-review.md` § Lenses (`fovea project-config find project-review.md`).
- No `use_when:` matching: there is no diff to match against.
- Tier 2 files are not registered agent types. Launch one as a `general-purpose` agent whose prompt is the file body, honoring its `model` frontmatter, prefixed with the inputs above and an instruction to follow this contract. `tools` frontmatter is not enforced there; the read-only rule is the guard.
