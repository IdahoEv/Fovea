# ADR-0017: Declarative ticket cycle and multi-model review

- **Status:** Accepted (2026-12-27)
- **Milestone:** M2
- **Sources:** Fovea#216, Fovea#215
- **Related:** [0003](0003-records-and-state-ownership.md), [0006](0006-settings-layers-and-required-checks.md), [0008](0008-prompt-delivery-and-composition.md)

## Decision

A project declares its whole ticket cycle as nested blocks, and users can replace it. Fovea tracks the current step and hands out the next one with `fovea next`. A review step can run several models, including ones from other agent CLIs.

## Cycle

This is the default:

```yaml
cycles:
  default:
    - plan
    - stop
    - build
    - loop:
        max_rounds: 3
        steps:
          - review: local
          - triage
          - repair: {auto: all, else: ask}
    - open-pr
    - loop:
        max_rounds: 3
        steps:
          - review: github
          - triage
          - repair: {auto: all, else: ask}
    - stop
```

| Element | Meaning |
|---|---|
| `plan`, `build`, `open-pr` | Built-in steps |
| `stop` | Wait for the user |
| `review: <name>` | Run the reviewers in `reviews.<name>` |
| `triage` | One session merges all findings and rates each `critical`, `major` or `minor` |
| `repair` | `auto` (`all`, `major`, `critical`, `none`) is the lowest severity fixed without asking; `else` (`ask`, `defer`) covers the rest |
| `run:`, `prompt:` | A custom shell command or prompt |
| list | Steps in order |
| `parallel` | Steps that don't edit the worktree, run together |
| `loop` | Repeats until no actionable findings remain or `max_rounds` is reached; asks if significant findings remain |
| `per_ticket` | Repeats once for each ticket in a chain; a stalled ticket ends the chain with a draft PR for the completed ones |

- To run local and GitHub review together, put both in `parallel` after `open-pr`.
- To choose what gets repaired, set `repair: {auto: none, else: ask}`.
- `cycles.default` replaces `sequence.md`; `cycles.chain` and `cycles.unattended` replace `chain.md` and `unattended.md`.
- In a `review: github` loop, `repair` also commits, pushes, replies and re-requests review.
- A disabled review is skipped. `config validate` rejects a cycle that omits a `required` local or GitHub review.
- The current position is stored in the workstream record (ADR-0003).
- Merging stays outside the cycle.

## Position

| Call | Result |
|---|---|
| `fovea next` | Prints the pending steps; the first call snapshots the cycle |
| `--done <step>` | Completes a pending step; repeating a completed one changes nothing |
| `--done <step> --clean` | Leaves the innermost loop; not accepted on a `review` step |
| `--done <step> --significant` | On the last round, asks about remaining findings before moving on, unless `repair.else` is `defer` |
| `--reset` | Snapshots the current config and starts over |

- A config change does not alter the steps of a cycle in progress. Settings the step text reads, such as `reviews.<name>.source`, are read live.
- `fovea next` does not replace `fovea phase`: `next` owns the position and sets the stage, `phase` keeps review rounds and alerts, which also work outside a cycle.
- The cycle is `unattended` when unattended review is active, else `chain` for two or more tickets, else `default`. The shipped `chain` and `unattended` apply even when a project replaces only `default`.
- An `unattended` cycle with a single ticket skips the reviews inside `per_ticket`.
- A loop of exactly `review`, `triage`, `repair` is one step that runs the review command, until the two loops are combined. The loop's `max_rounds` overrides `reviews.<name>.max_rounds`.
- `workflow.design_gate` text is attached to the `build` step until the setting is removed.

## Commands

Each command runs part of the declared cycle by hand.

| Command | Reviewers | Runs |
|---|---|---|
| `/review-cycle`, `/review-round` | All in the project's review loops | The loop to its limit, or once |
| `/local-review-cycle`, `/local-review-round` | Local only | Same |
| `/github-review-cycle`, `/github-review-round` | GitHub only; requests a review if none is waiting | Same |
| `/github-review-comments` | Unresolved PR comments, people's included | Triage and repair once; requests nothing |
| `/open-pr` | None | Opens or updates the PR; requests nothing |

| Case | Rule |
|---|---|
| Position | A command moves it only when it matches the current step |
| No PR | GitHub commands open one |
| `max_rounds` | Manual rounds count, but the limit never blocks one you ask for |
| A single round | Full review; the narrowed design-and-correctness pass must be asked for |
| Quick and Slow modes | Ways of asking under `repair`, in every command that repairs |

## Reviewers

A **lens** is what a reviewer looks for, such as architecture. A **runner** is a launcher plus a model.

```yaml
runners:
  deepseek: {launcher: opencode, model: <id>, family: deepseek}
  glm:      {launcher: opencode, model: <id>, family: zhipu}
reviews:
  local:
    runners: [deepseek, glm]
    pick: 2
    split: lens
    require: [architecture]
```

- **Lenses:** the cycle selects them, adding to those in `require`. `DESIGN: unsound` from any runner stops the cycle.
- **Split:** `lens` (default) starts one session per lens per model. `model` gives one session all the lenses.
- **Choosing runners:** prefer a family other than the implementer's, then another model, then a fresh session of the same model. Picks differ in family where the pool allows. The report names the fallback used.
- **No runners:** reviewers use the implementing session's model, so their `model: sonnet` pins go.
- **Overrides:** runners named in the session win. If a named one is unavailable, stop and ask; otherwise take the next in the pool.

## Running a reviewer

Measured in [the spike](../reviewer-runners-spike.md).

- One `fovea` command starts every runner, and a sandboxed host must run it outside its sandbox. The spike did that with `excludedCommands` in Claude Code; an allow rule plus the agent setting `BypassSandbox` in agy; and `--approve-for-me` plus an escalated command in Codex. `fovea install` records the Claude Code exclusion and the agy allow rule.
- The launcher sets the read-only controls; `runners` settings cannot change them.
- The command sets the working directory and `PWD`, puts the diff in the prompt, clears provider variables the host injected, and marks the session so Fovea's hooks skip it.
- Reviewers return [the shared finding format](../evaluations/reviewer-runners/findings.schema.json), which the command validates, rejecting an `unsound` design without a reason and alternative, and a null `design` from a session holding the architecture lens. Its reply shape and three severities replace those of `pr-reviewer-contract`. `triage` may re-rate `severity`.
- The implementer's model comes from the stored reading or transcript (Claude Code, agy) or is read from the agent (Codex, OpenCode). Family is that of a configured runner with the same model, ignoring any provider prefix, else read from the model ID's prefix; a known ID matching neither has an unknown family with no host default. If the model is unknown, assume Anthropic for Claude Code and OpenAI for Codex; for agy and OpenCode, the family is unknown. With an unknown family, pick runners that differ from each other and report it.

## Settings layers

These rules change ADR-0006:

| Setting | Rule |
|---|---|
| `runners`, `reviews.<name>.runners`, custom steps | User (U) and personal project (P) only, because they run commands and send code to model providers |
| `cycles` | U and P beat the repo (R). R applies only where neither sets one |
| `require` | Combined across layers |

ADR-0006's base-branch copy of a `required` review leaves out `runners`.

## Consequences

- Cost grows fast: 2 models × 3 lenses × 3 rounds is 18 review sessions.
- Without their own cycle, a user gets the repo's, which may have no stops.
- Stops and step order remain instructions to the agent. `fovea merge` is still the only hard gate.
- The runner command runs unsandboxed with repo content in its prompt, so the launcher's read-only controls are the only limit on the reviewer. They block writes, not all reads.
- Position tracking lets another agent resume mid-cycle. It reverses the "not approved" on step tracking in ADR-0003 and the roadmap, and custom steps and model per reviewer move into M2.
- `workflow.plan_approval` is removed. #215 drops `order` and keeps the round timeout and manager prompt.
- `cycles` replaces `reviews.<name>.{max_rounds,confirm_commits,unattended}` in settings. An unattended cycle is one with no `stop` step in its loop. `unattended` stays as an argument to `/*-review-cycle` so a caller can ignore configured `stop` steps for that run.
- An unattended chain uses `cycles.unattended` (when set) with `per_ticket` — a single cycle definition, with no automatic merging of `cycles.chain` and `cycles.unattended`.
- `workflow.design_gate` is removed; design gates are modeled as a conditional or prompt step inside a cycle.
- Runtime removal of the superseded keys (`reviews.<name>.{max_rounds,confirm_commits,unattended}`, `workflow.design_gate`, `workflow.plan_approval`) stays with the cycle runner and combined review loop.
- Local and GitHub review, now two procedures, become one loop.

## Open questions

- Whether config in the reviewed branch can loosen a runner's read-only controls or run hooks.
- Whether a Codex `rules` allow entry, which `fovea install` could record, gets the runner out of the sandbox. Unattended Codex launches are untested.
- How to tell which host variables to clear without removing the user's own credentials.

## Rejected

| Option | Why not |
|---|---|
| Flat list of steps | Can't stop between review and repair |
| DAG with `needs:` | Harder to write by hand; nested blocks cover the cases we have |
| Agent follows the cycle from prose alone | I don't trust that with an arbitrary user cycle |

## Build order

1. Runners in today's local review.
2. Declared cycles and `fovea next`.
3. The combined review loop.

Experiments (Fovea#207) and telemetry will settle the `split` default.
