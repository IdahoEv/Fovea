# ADR-0006: Layered settings, validation, and required checks

- **Status:** Accepted (2026-12-14)
- **Milestone:** M1a
- **Map items:** §1 config row, §2 naming convention row, §3 overrides/aliases rows, §6 M1a criterion 1, B7, B8
- **Sources:** [#282][i282] / PR #292 ([config][config]), amended by [#289][i289] ([effects][agents-effects]), B7, B8
- **Related:** [0002](0002-code-layout-and-boundaries.md), [0003](0003-records-and-state-ownership.md), [0007](0007-prompt-ownership.md), [0008](0008-prompt-delivery-and-composition.md), [0010](0010-telemetry-recording-subset.md)

## Decision

Fovea reads one `config.yaml` per layer in ascending order (`D < U < R < P < W`), with no `FOVEA_*` environment overrides and no runtime fallback to legacy dotfiles settings (`.start-ticket.conf`, `~/.config/local-review-only`).

| Code | Layer | Location | Allowed content |
|---|---|---|---|
| **D** | Defaults | `assets/defaults/config.yaml` | All M1 keys with default values |
| **U** | User | `${XDG_CONFIG_HOME:-~/.config}/fovea/config.yaml` | User-allowed keys; additive `agents/` |
| **R** | Repo | `<worktree>/.fovea/config.yaml` (+ base-branch copy for required checks) | Repo-allowed keys (excludes machine/private keys such as `launch.launcher`, `telemetry.pool`, `telemetry.log_path`, `ui.width.*`); additive `agents/` |
| **P** | Personal project | `${XDG_CONFIG_HOME:-~/.config}/fovea/projects/<owner>/<repo>/config.yaml` | Project-allowed keys + `warnings.dismissed_checks`; additive `agents/` |
| **W** | Workstream | `settings` object in `<worktree>/.workstream.json` | Workstream-allowed overrides (`URPW` / `UPW` keys) |

Single values take the strongest layer; maps merge by key; lists replace. Command flags outrank `W` for one run, except no flag can turn off a required check. Fovea never writes `U`, `R`, or `P` automatically while running.

### M1 key inventory adjustments, inspection, and required checks (#289, B7, B8)

| Area | Contract |
|---|---|
| **Inventory ([`workstream-config.md#inventory`][config-inv])** | **Added (B8):** `telemetry.pool` (string, default `"personal"`, layers `UP`). **Launcher default (`B1`, `B2`):** when `launch.launcher` is not explicitly set in `U`/`P`/`W` or via `--launcher`, `/start`, `/discuss`, and `fovea takeover` default to the calling session's `tool` (`claude` → `bg` on macOS, `opencode` → automatic display target, `none` otherwise; in a herdr terminal the `claude` default is an interactive session instead; explicit `opencode-terminal` and `opencode-headless` select a target; [0004](0004-session-identity-launch-and-linking.md), [0009](0009-agent-capability-contract.md)). **Dropped (#289):** `aliases` (`/talk`, `/implement` are fixed skills; [0008](0008-prompt-delivery-and-composition.md)). **Deferred (#289, B7):** `prompts.<name>.enabled` and all [`#later`][config-later] keys (`/iterate` keys, `mem_*`, `bg_permission_mode`, `hooks.<command>.*`, models, telemetry classifier/retention). |
| **Host keys (`B10`, M1b)** | `hosts.<hc machine>.{command,path,timeout}`, layer `U` only, so a repository cannot choose what runs on another machine. |
| **Review commit confirmation (Fovea #10)** | **Added:** `reviews.<name>.confirm_commits` (boolean, layers `URPW`; defaults `github: true`, `local: false`). With `false`, `/github-review-comments` commits, pushes and posts planned GitHub actions without asking; with `true` it asks first unless unattended mode is active. When several GitHub review entries are enabled, it asks unless every enabled entry sets `false`. `/local-review-cycle` reads `reviews.local.confirm_commits`; `--confirm-commits` still forces asking for one run. **Unattended mode:** already a setting, `reviews.github.unattended` (boolean, layers `URPW`, default `false`); the `~/.config/github-review-unattended` marker file is retired and never read. Unattended's automatic round loop and re-requests stay owned by `/github-review-comments` and `fovea review-unattended` — this change does not move them — and `confirm_commits` governs only the commit/push/post approval gate. |
| **`fovea config validate`** | Validates all active layers; reports file, line, and key for unknown/deferred keys, wrong types, disallowed layers, renamed/removed keys, or `required: true` with `enabled: false`. |
| **`fovea config explain [<key> \| --checks]`** | `<key>` prints effective value, winning layer, file:line, and overridden values. `--checks` prints every required check, its requiring file:line, and any waiver. |
| **Required checks, readiness & `fovea merge`** | None required by default (`reviews.local` and `reviews.github` ship `required: false`). M1 required steps are scoped strictly to `reviews.<name>.required` and `merge.conditions.<name>.required` (C3). `fovea merge` refuses while any `reviews.<name>.required: true` is not `accepted` or any `merge.conditions.{checks,approval,clean}.required: true` fails or is unknown. In M1b, read-time Ready-to-merge `[!]` evaluates `merge.conditions.{checks,approval}` against `<state-root>/cache/prs/<owner>__<repo>__<number>.json` (`read_at`, B11; [0003](0003-records-and-state-ownership.md), [0005](0005-running-check-exit-resume-and-attention.md)). |
| **Base-branch rule** | Any `reviews.<name>` or `merge.conditions.<name>` marked `required: true` in the base branch's `<repo>/.fovea/config.yaml` comes in full from the base branch even if the worktree's `R` removes or edits it. |
| **Waivers & weakened-check warning** | `P` or `W` can set `required: false` only at the user's explicit instruction; agents need approval before changing any check. When `R` weakens a check set in `U`, Fovea warns and names the file; dismissals live in `P` (`warnings.dismissed_checks: [{setting, user, repo}]`). |
| **Instruction precedence** | User's session words > Fovea settings (`W > P > R > U`) > agent instructions (`CLAUDE.md`, `AGENTS.md`) > Fovea defaults (`D`). Scripts obey only Fovea settings; prose cannot waive a required check in `fovea merge`. |

## Consequences

- **Known safety gap (#282):** `R` outranks `U`, and the weakened-check warning covers only required checks (`reviews.*`, `merge.conditions.*`), not `safety.*` or `workflow.user_merges`, which shape prompts via `fovea prompt`. Investigating repo-layer weakening of `safety.*` and reviewer prompts is deferred.
- **Surface naming DSL (E6):** `ui/names.py` carries forward the existing `workstream.py` surface forms (`kebab`, `words`, `Title`, `snake`) and token expansions (`{base}`, `{key}`, `{desc}` from `workstream.slug`, `{type}`, `{provider:brief}`, `{provider:full}`, `{chain}`) across `branch`, `worktree`, `session`, `pr`, and `commit`.

## Deferred

- `prompts.<name>.enabled`, `.append.md`, `fovea config set`, environment overrides, editor JSON Schema, command hooks, `/iterate` keys, `mem_*` keys, and repo-layer safety-weakening protection ([`workstream-config.md#later`][config-later]).

[i282]: https://github.com/IdahoEv/dotfiles/issues/282
[i289]: https://github.com/IdahoEv/dotfiles/issues/289
[config]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-config.md
[config-inv]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-config.md#inventory
[config-later]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-config.md#later
[agents-effects]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-agents.md#effects-on-other-issues
[naming-doc]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/2026-11-09-ticket-naming-convention.md
