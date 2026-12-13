# ADR-0007: Prompt classification and artifact ownership

- **Status:** Proposed (draft, 2026-11-29)
- **Milestone:** M1a
- **Map items:** §1 prompts row, §3 reconciliation, B6, B7
- **Sources:** [#288][i288] / PR #291 ([prompts][prompts]), reconciled with [#289][i289] / PR #293 ([agents §Effects][agents-effects], [roadmap §Prompts and agents][roadmap-pa]), B6, B7
- **Related:** [0001](0001-m1-scope-and-decision-sources.md), [0006](0006-settings-layers-and-required-checks.md), [0008](0008-prompt-delivery-and-composition.md), [0009](0009-agent-capability-contract.md), [0011](0011-dotfiles-helper-script-dispositions.md)

## Decision

Fovea classifies every dotfiles prompt file or mixed-file section by `#288`'s first-match test (`T1` Personal → `T2` Core → `T3` Default → `T4` Personal), moves tracker- and bot-specific prose into provider modules, and leaves personal artifacts in dotfiles. Where `#289` and `fovea-roadmap.md` amend `#288` or `#280`, `#289` and `B6`–`B7` govern.

### What ships in Fovea in M1a

| Category | Artifacts | Notes & Precedence Resolutions |
|---|---|---|
| **M1 basic commands (15 skills)** | `governor`, `pick`, `groom`, `start`, `implement`, `discuss`, `talk`, `local-review-cycle`, `open-pr`, `github-review-comments`, `sync`, `merge`, `finalize`, `land`, `remind` | `/remind` ships in Fovea (`#288`/`#289` override `#280`). `/talk` and `/implement` are fixed skills calling `fovea:discuss` and `fovea:start` (`#289`). `/iterate` is excluded from M1 (B7). |
| **Claude-only M1 commands (3 skills)** | `project-review`, `project-review-apply`, `prompt-audit` | Shipped in the Fovea plugin for Claude per the parity rule; no OpenCode wrappers in M1 (`#289`, B6). |
| **Agents (14)** | `local-review-cycle-manager`, `github-review-repair-agent`, `project-review-manager`; `pr-reviewer-{architecture,correctness,prompt,robustness,security-code,security-config}`; `project-lens-{architecture,docs,plan,quality,ticket-triage}` | Core managers/repair (`T2`); default reviewers and lenses (`T3`). |
| **Procedure & rubric skills (9)** | `github-review-procedure`, `local-review-cycle-procedure`, `project-review-procedure`, `project-review-apply-procedure`, `pr-reviewer-contract`, `project-lens-contract`, `security-review-rubric`, `prompt-review`, `terse-docs` (general subset) | Mixed skills strip bot-specific text to provider modules, numerical caps to `#282` settings, and personal budgets/Notion rules from `terse-docs` to dotfiles (`#288`). |
| **Session rules & shared defaults (B6)** | `assets/prompts/session-rules.md`; `assets/prompts/defaults/` including the **workstream naming prompt**, **style section** (reply style, self-contained asks, TDD/code/comment style, lean handoffs, commit pause, stop-when-stuck, never-weaken-tests), and **agent-neutral AI disclosure** | B6 assigns the naming prompt, style section, and agent-neutral AI disclosure to M1a. Under `#289`, only default text shared by ≥2 prompts sits in `defaults/`; single-command default text stays inline until `.append.md` lands. |
| **Provider modules (B6)** | `assets/prompts/providers/tracker/{github,shortcut,github-mcp}.md`; `assets/prompts/providers/bot/{copilot,coderabbit}.md` | B6 assigns `copilot` and `coderabbit` bot provider modules to M1a alongside the tracker modules. |
| **Kickoffs, templates & adapters** | `session-kickoff.md`, `start` kickoff blocks (`chain`, `sequence`, `unattended`, `personal_assets`), blank `governor.md` and `project-review.md` project templates, `assets/prompts/backends/{opencode,codex,agy}.md` | Mixed kickoff blocks strip provider/personal text and numerical caps per `#288`. |

### What stays personal in dotfiles

- **`/tighten` and `executable_no-cd-write.py`:** `#289` and `fovea-roadmap.md` override `#288`'s initial inventory table — `/tighten` stays in dotfiles and the `cd`-plus-write Bash guard hook stays outside Fovea.
- **Owner-only commands, agents, and voice:** `/research_codebase` (#290), `codebase-introducer`, `productivity-coach`, `test-generator`, `user_writing_voice.md`, `workflow/delivery.md`, and the personal derivative of `/workflow`.
- **Personal `CLAUDE.md` / `AGENTS.md` and `terse-docs` rules:** bio, load greeting, explainer-subagent rule, doc/env notes, personal word budgets, Notion formatting rules, terminal tab hooks, permissions, and dotfiles' own repo reviewers/lenses (`dotfiles-safety`). Fovea ships no global or project instruction files and never edits or hides a user's `CLAUDE.md` or `AGENTS.md`.

### What retires

- `generate_prd.md`, `literal_create_plan.md`, and the old 360-line `implement.md` (replaced by `/start`'s plan gate and the fixed `/implement` skill).
- `codebase-analyzer`, `codebase-locator`, `codebase-pattern-finder`, `web-search-researcher`.
- `workflow-session.sh`, the 3–4-word short label rule (replaced by the M1a workstream naming prompt), the search-year rule, git-tools-on-PATH note, and `standing_ticket` line.

## Consequences

- Shared prompts contain zero personal references, zero hardcoded tracker or review-bot instructions, and zero host translations.
- Numerical thresholds (max chains, review round caps, attempt limits, groom sibling threshold, PR risk globs) come from `#282` settings via `fovea prompt <command>` rather than prose literals.

## Deferred

- `/iterate` prompt and settings (B7).
- Optional prompt-writing skill (from `/workflow`), settings conflict warning script, and `/prompt-audit` on non-Claude agents (B6).
- Before/after command hooks such as `chezmoi` deploy after `/finalize` (`#282`, `#289`).

[i288]: https://github.com/IdahoEv/dotfiles/issues/288
[i289]: https://github.com/IdahoEv/dotfiles/issues/289
[prompts]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-prompts.md
[agents-effects]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-agents.md#effects-on-other-issues
[roadmap-pa]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/fovea-roadmap.md#prompts-and-agents
