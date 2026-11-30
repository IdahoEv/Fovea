# ADR-0008: Prompt delivery, runtime composition, and reviewer discovery

- **Status:** Proposed (draft, 2026-11-29)
- **Milestone:** M1a
- **Map items:** §1 agents and prompts rows, §2 adapters row, §3 reconciliation, §6 M1a criterion 3, B3, B4, B5, B6
- **Sources:** [#289][i289] / PR #293 ([agents][agents]), reconciling [#280][i280], [#282][i282], [#288][i288]; B3, B4, B5, B6
- **Related:** [0002](0002-code-layout-and-boundaries.md), [0005](0005-running-check-exit-resume-and-attention.md), [0006](0006-settings-layers-and-required-checks.md), [0007](0007-prompt-ownership.md), [0009](0009-agent-capability-contract.md)

## Decision

Prompts are authored once in Claude-format Markdown with YAML frontmatter. Nothing is copied into an agent's config directory: Claude Code loads the Fovea clone directly as a plugin, and other agents receive thin pointer wrappers and runtime adapter tables.

### Plugin layout, runtime composition, and discovery (#289, B3–B6)

| Mechanism | Contract |
|---|---|
| **Plugin layout & authoring (B3)** | Commands are skills (`<name>/SKILL.md`) so Claude rewrites bare `/name` to `/fovea:name`. `.claude-plugin/plugin.json` defines the `fovea` plugin using top-level `skills/` and flat `agents/` (or symlinks to `assets/`) so agents resolve as flat `fovea:<name>` (e.g., `fovea:pr-reviewer-correctness`). Prompts reach files via `${CLAUDE_PLUGIN_ROOT}` on Claude or wrapper paths elsewhere, and never rely on plugin-agent `permissionMode`, `hooks`, or `mcpServers`. |
| **Delivery & non-destructive `fovea install` (E4)** | **Claude Code:** loads the clone via `CLAUDE_CODE_PLUGIN_DIRS` in `~/.claude/settings.json` `env` (or `--plugin-dir=<clone>`); `fovea claude-shims` writes marked `~/.claude/skills/<name>/SKILL.md` shims if bare names ever stop resolving. **OpenCode:** `fovea install` adds a `skills` pointer in OpenCode's config, writes one wrapper per M1 basic command in `${XDG_CONFIG_HOME:-~/.config}/opencode/commands/<name>.md` pointing to the clone's skill and `assets/prompts/backends/opencode.md`, and configures `experimental.subagent_depth >= 2` + `workflow-manager` (after displaying the change and receiving user approval). Never copies prompt bodies, never overwrites unowned files (reports clashes instead), and records all writes for exact `fovea uninstall` reversal. Pre-cutover M1a testing uses an isolated `XDG_CONFIG_HOME`; dotfiles' OpenCode wrappers delete at cutover (E4). |
| **Step-1 `fovea prompt <command>` (`commands/prompt.py`, B4, B6, E1, E5)** | Step 1 of every command runs `fovea prompt <command>`, which: (1) resolves the calling session via the [0004](0004-session-identity-launch-and-linking.md) cascade and reconciles its record (consumes any pending-launch file, reopens `state: ended`, clears stale `session.attention[]`; [0005](0005-running-check-exit-resume-and-attention.md)); and (2) prints `session_id: <tool>-<native_id>` (so subsequent CLI calls pass `--session <id>`), `assets/prompts/session-rules.md`, and the active provider modules (`tracker`, `bot`), shared `defaults/*.md` fragments (naming prompt, style section, agent-neutral AI disclosure), and effective `#282` settings declared for `<command>` in `assets/data/commands.yaml` (E5), plus the Fovea clone commit SHA/dirty state and the session's `role` (`lead`/`helper`, warning if demoted). |
| **No same-name replacement (#289)** | Cross-layer same-name prompt replacement is dropped; `.append.md` and `prompts.<name>.enabled` are deferred. Users customize via settings, a command under a new name, or a fork. |
| **Additive reviewer & lens discovery (B5, E11)** | Scans Fovea defaults plus `.fovea/agents/` (`R`), `~/.config/fovea/projects/<owner>/<repo>/agents/` (`P`), and `~/.config/fovea/agents/` (`U`), **and** falls back to `<repo>/.claude/agents/` and `<repo>/docs/local/reviewers/`. Custom reviewers/lenses must use distinct names; on a name collision, discovery warns, skips the colliding custom file (keeping Fovea's default or earlier-discovered file), names the skipped path, and tells the user to rename it (E11). |
| **CI static & manual checks (#289, B3, C1)** | CI checks `commands.yaml` source/wrapper parity, `claude plugin validate`, transitive agent/skill existence, bidirectional construct-map rows in `assets/prompts/backends/<agent>.md` (including `fovea prompt <command>`, `fovea:<agent>`, `${CLAUDE_PLUGIN_ROOT}`, and dropping legacy `~/.config/local-review-only`), matching provider headings, frontmatter schema, and non-failing line-limit warnings. Every M1 prompt change is also manually tested on Claude Code and OpenCode. | |

## Consequences

- Loading `session-rules.md` and defaults through `fovea prompt <command>` costs one CLI call per command and requires `fovea` on `PATH`, but keeps Fovea rules out of non-Fovea sessions without needing per-session instruction flags from any agent.
- Runtime adapter translation costs ~2.3× Claude's tokens on OpenCode during `/local-review-cycle`; accepted for M1 pending `fovea build`.

## Deferred

- `fovea build` (ahead-of-time prompt and hook compilation; file its Fovea ticket alongside M1 tickets, [roadmap §Prompts and agents][roadmap-pa]).
- Amending default fragments with `.append.md` and disabling prompts/reviewers with `prompts.<name>.enabled`.
- Codex (`~/.codex/skills/` vs `~/.agents/skills/`, B13) and agy wrapper installation (M1b).

[i280]: https://github.com/IdahoEv/dotfiles/issues/280
[i282]: https://github.com/IdahoEv/dotfiles/issues/282
[i288]: https://github.com/IdahoEv/dotfiles/issues/288
[i289]: https://github.com/IdahoEv/dotfiles/issues/289
[agents]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-agents.md
[roadmap-pa]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/fovea-roadmap.md#prompts-and-agents
