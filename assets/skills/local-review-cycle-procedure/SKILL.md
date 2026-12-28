---
name: local-review-cycle-procedure
description: Procedure for running the bounded local review-and-fix cycle before /open-pr. Preloaded by the local-review-cycle-manager agent, which the /local-review-cycle command launches; not invoked directly.
user-invocable: false
---

# Local Review Cycle Procedure

Run a bounded review-and-fix cycle on the current worktree before `/open-pr`. The implementer never reviews their own work: launch fresh, read-only reviewer agents. You commit fixes locally each round by default; never push — human review happens on the PR.

Usage context: BASE comes from the kickoff and defaults to `origin/<default branch>`; a different ref targets a long-lived branch or, in a chain, the previous link's commit. A `Rounds: N` kickoff line sets the round cap; with `Rounds: 1` reviewers focus on design/architecture and obvious correctness bugs only.

Use the project's documented test commands. `FAST` is the quick suite; `FULL` is the complete suite. If neither is documented, ask once before starting.

## 1. Preflight

- Set `BASE` from the kickoff. Fetch origin and use remote refs directly.
- Stop and report if the branch is the base/default branch or the tree is dirty (the implementing session must commit or resolve stray changes first). Do not rewrite history or force-update branches. If behind BASE, merge BASE into the branch and resolve conflicts before review.
- Record the changed-file set from `git diff --name-only BASE...HEAD`. Stop if empty.
- Run `FAST` as a baseline. Record pre-existing failures and compare later runs against them.
- `<id>` in every `fovea phase` call is the kickoff's `Session:` value. Always run `fovea phase --plan-reviews --session <id>` then `fovea phase --review L 1 --session <id>`, before lens selection. At the start of each later round k, run `fovea phase --review L <k> --session <id>`. A `no workstream record` failure from any `fovea phase` call is expected outside a workstream: note it in the report and continue.

## 2. Discover and select lenses

Selection is driven by the lenses' own `use_when:` frontmatter keys, not by rules here (the `pr-lens-contract` skill holds the convention). The agent catalog shows only `description`, so read the keys from the files, every tier at once. The output gives each file's `name`, its `use_when:`, and any legacy `description:` carrying a `Use when:` clause; take the tier from the path prefix:

```bash
CFG="${XDG_CONFIG_HOME:-$HOME/.config}/fovea"
rg -H --no-messages '^(name|use_when):|^description:.*Use when:' "${CLAUDE_PLUGIN_ROOT}/agents" .fovea/agents "$CFG/projects/<owner>/<repo>/agents" "$CFG/agents" .claude/agents docs/local/reviewers
```

- Read the project's `CLAUDE.md` or `AGENTS.md` and any referenced review/workflow documentation first.
- Discovery is additive, in this order: Fovea's defaults (`${CLAUDE_PLUGIN_ROOT}/agents/`, launched as `fovea:<name>`), the repo's `.fovea/agents/`, the personal project folder `~/.config/fovea/projects/<owner>/<repo>/agents/`, the user folder `~/.config/fovea/agents/`, then the repo's `.claude/agents/` and `docs/local/reviewers/`. `rg` scans subdirectories, so agents may live in subfolders such as `pr-lenses/`.
- **Names must be distinct.** A custom lens never replaces one of Fovea's or an earlier-discovered one: on a `name` collision, keep the earlier file, skip the later one, and warn in the report naming the skipped path and asking the user to rename it.
- Candidates outside `${CLAUDE_PLUGIN_ROOT}/agents/` and `.claude/agents/` are not registered agent types. To launch a selected one, read its file, honor its `model` frontmatter when launching, and run it as a `general-purpose` agent whose prompt is the file's body as its brief, prefixed with the same context given to registered lenses: `BASE`, exact diff scope, ticket criteria, already-triaged findings, and an instruction to follow the `pr-lens-contract` skill. `tools` frontmatter is not enforced on these launches — the contract's read-only rule is the guard. Its `use_when:` participates in selection exactly like a registered agent's.
- Match each candidate's `use_when:` against the changed-file set (`git diff --name-only BASE...HEAD`) and the diff's risk signals — concurrency, persistence, external services, API or data-flow changes, prompt files, multiple modules touched. A lens is selected when its `use_when:` matches; a lens without the key is not auto-selected — its project docs must state the trigger. Legacy exception: a file with no `use_when:` whose single-line `description` ends in a `Use when:` clause is selected from that clause, and its path is recorded for the report (see Report).
- Read `reviews.local.runners`, `reviews.local.pick`, `reviews.local.split` (default `lens`), and `reviews.local.require` (combined across layers) from `fovea config explain`. Always add lenses named in `reviews.local.require` to the selected lens set.
- If no candidate's `use_when:` matches and `reviews.local.require` is empty, select none and skip §3: round 1 stands as recorded, so go straight to §4 with zero findings. No PR draft is launched; `/open-pr` writes it. The report says "No lens matched the diff", and `review-report.json` has `"rounds": 1, "reviewers": []`.
- Choose the smallest set whose `use_when:` conditions cover the actual risks. Risk, coupling, and behavior matter more than raw line count. Do not run every available lens by default.
- Do not send code lenses a prompt-only diff: their failing-input bar finds nothing in prose. Code files in the same diff still go to the code lenses.
- Do not add a syntax lens. Use the project's formatter, compiler/type checker, linter, and tests for deterministic issues.
- If adding a new project-specific lens is part of the task, follow the `pr-lens-contract` authoring convention, and reference the lens from the project's `CLAUDE.md` or review instructions. Do not invent or register new lenses during an ordinary review cycle.
- Run selected reviewers in parallel only when they can independently inspect the same committed diff. Give each the same diff scope and relevant ticket/acceptance criteria.
- Never pass the kickoff's design context to reviewers. It is your triage context only — use it to judge intent when triaging, not to frame or filter what reviewers see.

## 3. Review and triage (at most the kickoff's `Rounds: N`)

Each round:

1. Every round's scope is `BASE...HEAD`: the whole branch, earlier rounds' fixes included.
2. Launch fresh reviewers for each selected lens according to `reviews.local.split`:
   - `lens` (default): one reviewer session per lens per picked runner.
   - `model`: one reviewer session per picked runner holding all selected lenses.
   When `reviews.local.runners` is configured, launch through `fovea run-reviewer` (outside the host sandbox when required) passing `--base BASE`, `--lenses`, `--criteria`, `--triaged`, and `--session <id>` (plus any `--runner` override named in the session; if a named override is unavailable, stop and ask). Record any `fallback_notes` (including an unknown implementer family) for the report. When no runners are configured, launch fresh same-model subagents directly. State `BASE`, exact diff scope, ticket criteria, and the working table of already-triaged findings with verdicts and dismissal reasons. Do not pre-read the implementation on the reviewer's behalf.
3. Deduplicate overlapping findings. Keep findings only when they concern changed code and have evidence plus a credible failure path, meaningful test gap, or material design cost. Discard stylistic preferences, hypothetical risks, extremely unlikely edge cases, and fixes whose complexity/cost exceeds the plausible impact. Require stronger evidence for defensive hardening than for a direct correctness bug. Never resurrect a dismissed finding without new evidence. When two reviewers raise the same finding, it is one triaged finding but two `review.finding` events sharing one `finding_id`. Both events carry the triaged finding's single `verdict` and `validity` (`severity` stays each reviewer's own), with `reason` noting the duplicate, so verdict totals count each outcome once per reviewer instance rather than inventing a dismissal.
4. Keep a working table of triaged findings: id `r<k>-<n>` (duplicates across reviewers share one id; a finding that reappears keeps its id), reviewer(s), severity, verdict (`fixed`, `dismissed`, `deferred`), validity (`valid`, `rejected`, `partial`), and a short reason for every dismissal or deferral. The report and the cycle summary are built from it.
5. Fix only actionable findings. Write a failing test first for behavior bugs when practical. Make the smallest adequate fix; do not expand scope. A real but out-of-scope finding is deferred: file an issue for it under the project's bookkeeping rule (tracker, epic, milestone) instead of growing the branch. Record dismissed/deferred findings and brief reasons so later rounds do not repeat them. Never silently dismiss a judgment call on scope or design intent: disclose it in the round summary of your report, and put it in the round's approval question when `Confirm commits: yes`.
6. Run `FAST`; fix new failures and never disable, skip, or quarantine tests to get green. Commit round fixes locally using the project's commit convention and attribution trailer. Skip the commit if nothing changed. Never push.

   When the kickoff says `Confirm commits: yes`, ask before committing with one self-contained `AskUserQuestion` holding the reviewers' findings (one line each), the verdict table, what was fixed, `FAST` status, and the full commit message. Table, between `---` rules:

   | # | Location | Finding | Verdict |
   |---|---|---|---|
   | 1 | `path:line` | terse description | ✅ fixed / ❌ dismissed — reason / ⏭ deferred — issue ref |

   Options: "Commit and run another round" (only when another round is worth it), "Commit and finish" (Recommended when the fixes were small), "Don't commit yet"; the `preview` on each commit option is the full commit message. With no file changes, ask only whether to run another round or finish. "Don't commit yet" pauses the cycle: act on the user's instructions, then ask again. The next round starts only after this round's commit.
7. Stop when there are no actionable findings or remaining feedback is only repeats, speculative hardening, or low-value nits.

Run `fovea phase --attn --cause <question|design-gate> --request "<the question>" --session <id>` before every question to the user: the round approval, the design gate and the round-cap stop. An `AskUserQuestion` answer is not a prompt, so run `fovea phase --ok --session <id>` once it is answered.

If **any** runner returns `DESIGN: unsound` (`design.verdict == "unsound"`), stop before changing code and ask the user whether to keep or rework the design. Include the concrete alternative and trade-offs. This gate applies only when the reviewer demonstrates a materially better alternative—not for style preferences.

Once the first architecture review returns `DESIGN: sound` (or, when no architecture lens was selected, once round 1 starts), launch one background subagent to draft the PR body's two model sections: Summary (at most 3 one-line `- ` bullets) and Needs your judgment (at most 3 one-line items, or `none`), from the `BASE...HEAD` diff only. State `git rev-parse HEAD` to it literally as `<sha>` and tell it to diff against that sha; it writes `pr-draft.json` into the worktree state dir (print it with `fovea state-dir`; create the dir first) as `{"base": "<BASE>", "head": "<sha>", "summary": ["..."], "judgment": ["..."]}`. Don't wait for it. Fix commits make the draft stale; in Finish, if HEAD moved, launch the same subagent once more at the final HEAD.

If significant, well-supported findings remain after the `Rounds: N` cap, stop and ask the user. Summarize what remains and the likely structural cause; do not silently extend the cycle.

## 4. Finish

- Run `fovea phase --review L ok --session <id>`.
- If an early draft was launched and `git rev-parse HEAD` differs from the sha it was written against, relaunch the draft subagent (§3) at the final HEAD once the last fix is committed.
- Run `FULL` once after final review fixes. Re-run only failing checks as needed and compare against the baseline.
- Record the cycle totals with `fovea phase --review-summary L --fixed <n> --dismissed <n> --deferred <n> --findings <n> --session <id>`; counts are triaged findings, so a finding raised by two reviewers counts once. A failure surfaced by `FULL` and fixed here still counts.
- Report lenses selected and why, runners used (including any fallback or unknown-family note), rounds, findings fixed/dismissed/deferred (with validity), overlap count (findings raised by ≥2 reviewers), test status (including baseline failures), and commits added. Keep output terse: one line per round (`R<k>: N fixed / M dismissed or deferred`).
- List dismissed findings with the reason for each, and deferred findings with the issue filed for each; do not implement them. Dismissed-with-reasons is mandatory — no report or PR note without it.
- Write `review-report.json` in the same worktree state dir as `pr-draft.json` (§3) as `{"rounds": <n>, "fixed": <n>, "dismissed": <n>, "deferred": <n>, "reviewers": ["<agent>", ...]}`; `/open-pr` renders it as the PR body's Review line.
- End by stating `/open-pr` is the next step. The report stays in this session; the PR body carries only the one-line Review summary written above.

## Guardrails

- No push, history rewriting, or edits outside the current worktree. Do not make workflow success depend on speculative hardening.
- Ask only for missing test commands, per-round commit approval when `Confirm commits: yes`, the unsound-design decision, or when the cycle reaches its stop limit / needs human judgment.
