# Fovea Architecture Decision Records (M1a Batch)

Provenance: drafted from [`fovea-m1-decision-map.md`](file:///Users/evan/Documents/Development/dotfiles/main/docs/local/fovea-m1-decision-map.md), [`fovea-roadmap.md`](file:///Users/evan/Documents/Development/dotfiles/main/docs/fovea-roadmap.md), and cited `IdahoEv/dotfiles` design documents at commit `a736ee7961512c83a9877c306e8294895c90701b` (2026-11-29).

**Summary:** ADRs `0001`–`0010` specify the **M1a two-agent slice (`claude` + `opencode` on one host)**, incorporating settled blockers `B1`–`B8`. Blockers `B9`–`B15` remain open for **M1b** (4 agents, 2 hosts, Triage List, herdr panel, statuslines, merge-readiness refresh).

## ADR Index (M1a Slice Batch)

| ADR | Title | Settled Blockers | Core Sources (`dotfiles@a736ee7`) |
|---|---|---|---|
| [ADR-0001](0001-m1-scope-and-decision-sources.md) | M1 scope split and decision sources | `B7` | `fovea-roadmap.md`, `workstream-ui.md#milestones`, `#289` |
| [ADR-0002](0002-code-layout-and-boundaries.md) | Code layout and layer boundaries | `B1`, `B2`, `B3`, `B8` | `#280`/PR `#286` (`workstream-code-layout.md`), `#289` |
| [ADR-0003](0003-records-and-state-ownership.md) | Records and state ownership | `B8` | `#272`–`#275`/PR `#278` (`workstream-concept.md`, `workstream-schema.md`) |
| [ADR-0004](0004-session-identity-launch-and-linking.md) | Session identity, launch, linking, and takeover | `B1`, `B2`, `B4` | `#274`/PR `#278` (`workstream-lifecycle.md`), `#281`/PR `#287` |
| [ADR-0005](0005-running-check-exit-resume-and-attention.md) | Running check, exit, resume, and attention lifecycle | `B4`, `B8` | `#274`, `#275`, `#279`/PR `#285`, `#281`/PR `#287` |
| [ADR-0006](0006-settings-layers-and-required-checks.md) | Layered settings, validation, and required checks | `B7`, `B8` | `#282`/PR `#292` (`workstream-config.md`), `#289` |
| [ADR-0007](0007-prompt-ownership.md) | Prompt classification and artifact ownership | `B6`, `B7` | `#288`/PR `#291` (`workstream-prompts.md`), `#289`, `fovea-roadmap.md` |
| [ADR-0008](0008-prompt-delivery-and-composition.md) | Prompt delivery, runtime composition, and reviewer discovery | `B3`, `B4`, `B5`, `B6` | `#289`/PR `#293` (`workstream-agents.md`), `#280`, `#282`, `#288` |
| [ADR-0009](0009-agent-capability-contract.md) | Agent capability contract, fallbacks, and subagent question routing | `B1`–`B5`, `B7` | `#289`/PR `#293`, `workflow/adapters/opencode-local.md` |
| [ADR-0010](0010-telemetry-recording-subset.md) | M1 telemetry recording subset and record-destruction gate | `B8` | `#279`/PR `#285` (`docs/fovea/telemetry-design.md`), `#274` |

## Shared Terminology

| Term | Canonical Meaning Across ADRs |
|---|---|
| **Workstream** | One unit of agent-implemented work toward a code change landing on the base branch (`id: ws-<12 hex>`). Outlives sessions and PR merges until `/finalize` or `drop`. |
| **Session** | One agent conversation context (`id: <tool>-<native_id>`, where `tool` in M1a is `claude` or `opencode`). |
| **Linked / Unlinked** | A session with `workstream_id` set is **linked** (`role: lead` or `helper`). A session without `workstream_id` is **unlinked** (`governor` and `talk` are never linked; subagents get no record). |
| **Lead / Helper** | `lead` is the one linked session responsible for moving the workstream forward (whether working, waiting, or exited). Any other linked session is a `helper`. |
| **Purpose** | Session intent tag (`implement`, `talk`, `governor`, `project-review`, `iterate`), tracked with `purpose_source` (`user`, `launcher`, `agent`). |
| **Stage** | Workstream lifecycle stage (`plan`, `wip`, `review`), stored in `<worktree>/.workstream.json`. Display tags (`PLAN`, `WIP`, `L2✓ G2`, `DONE`, `PR`, `[!]`) are generated read-only. |
| **Code adapter vs Prompt backend adapter** | **Code adapters** (`src/fovea/adapters/<domain>/<name>.py`) implement Python runtime boundaries. **Prompt backend adapters** (`assets/prompts/backends/<agent>.md`) translate Claude-format skills at agent runtime. |

## State Ownership

`<state-root>` is `${XDG_STATE_HOME:-~/.local/state}/fovea/` and `<config-root>` is `${XDG_CONFIG_HOME:-~/.config}/fovea/`.

| State / Fact | Single Authoritative Store | Writer | Lock / Concurrency Rule |
|---|---|---|---|
| Session identity, `state` (`open`/`ended`), `end_reason`, `workstream_id`, `role`, `purpose`, `transcript_path`, `session.attention[]` | `<state-root>/sessions/<tool>-<native_id>.json` (`schema_version: 0`) | `lifecycle/session.py`, `lifecycle/lead.py`, `lifecycle/attention.py` via `record/write.py` | Per-session lock + atomic rename |
| Pending launch declaration (when `native_id` is unknown at launch, `B1`/`B2`) | `<worktree>/.git/<pending-launch-file>` (one-shot) | Created by launch command; consumed once by `SessionStart` hook or `fovea prompt` | Per-worktree lock (`with_record_lock`) |
| Workstream identity, `slug`, `title`, `summary`, `tickets[]`, `branch`, `prs[]`, `stage`, `reviews[]`, `workstream.attention[]`, `settings` (`W`) | `<worktree>/.workstream.json` (`schema_version: 0`, excluded in `.git/info/exclude`) | `lifecycle/{workstream,pr,reviews,attention}.py` via `record/write.py` | Per-worktree lock (`with_record_lock`) + atomic rename |
| Host open-workstream index | `<state-root>/open/<ws-id>.json` (`{schema_version: 0, id, path}`) | `lifecycle/workstream.py`, `record/migrate.py` via `record/write.py` | Atomic write on create, move, conversion; removed on finish/drop |
| Review cycle report & PR draft inputs | `<git-dir>/review-report.json`, `<git-dir>/pr-draft.json` | Review manager / `/open-pr`; read by `ui/documents.py` | Per-worktree |
| Project-review pending actions queue | `record/pending.py` store | `commands/project_review.py` | Atomic upsert under lock |
| Settings layers `D`, `U`, `R`, `P` | `assets/defaults/config.yaml` (`D`), `<config-root>/config.yaml` (`U`), `<worktree>/.fovea/config.yaml` + base branch (`R`), `<config-root>/projects/<owner>/<repo>/config.yaml` (`P`) | Edited by hand or by agent with approval; never written automatically by Fovea at runtime | Read-only at runtime |
| Telemetry host ID & sequence (`B8`) | `<state-root>/telemetry/host.json` (`{host_id, seq}`) | `adapters/telemetry/jsonl.py` | Exclusive telemetry writer lock |
| Telemetry event log (`B8`) | `<state-root>/telemetry/log/<YYYY-MM>.jsonl` | `adapters/telemetry/jsonl.py` (9 v0 event types in M1a) | Exclusive telemetry writer lock |

## M1b Decisions Still Open

Kept open for M1b per the decision map (§7):

| ID | Topic | Blocked M1b Area | Smallest Decision Needed from Evan |
|---|---|---|---|
| **B9** | Record-to-herdr terminal join (`D1`) & sandbox writes (`D6`) | 4-agent discovery, herdr panel, `jump` | Run M1b opener spike (`D11`, `D5`, `D1`): test `hc run --label fovea_session=<id>` or `foreground.pid`/`cwd` join and sandbox allowlisting for `~/.local/state/fovea`. |
| **B10** | Cross-host read command & timestamps (`D3`, `D5`) | Cross-host collector (`hc exec --on <host>`) | Approve `fovea snapshot --host-json` and decide whether v0 workstream and index records add `updated_at`. |
| **B11** | Triage List cache (`D13`), live statusline readings (`D10`/`T4`), & GitHub refresh (`D14`) | Triage List views, `{cost}`/`{quota_*}`, Ready-to-Merge `[!]` | Approve on-demand Triage List build over `<state-root>/cache/{hosts,prs}/` and per-session reading files `<state-root>/readings/<session-id>.json`. |
| **B12** | Project scan discovery (`D12`) for unlinked worktrees (`○`) | Unlinked worktree rows in Triage List | Define how M1b discovers project roots to scan for unlinked worktrees (`○`). |
| **B13** | Codex wrapper installation path (`~/.codex/skills/` vs `~/.agents/skills/`) | `install/codex.py` | Pick `~/.codex/skills/` or `~/.agents/skills/` for Codex wrappers. |
| **B14** | Memory guard in M1 (`opencode` attribution & hard-coded defaults) | `adapters/host/memory.py`, `{memory}` in `list_row` | Add `opencode` to default `mem_agent_names` with hard-coded M1 thresholds. |
| **B15** | Stopping a session from outside (`D15`) on `drop` and `dismiss` | `fovea drop`, `fovea dismiss` | Confirm stop cascade (`hc kill` → `claude rm` → verified-PID `SIGTERM` → manual-stop prompt). |

---

## Flags for Evan

### Requirements these drafts add

| ID | Requirement Added in ADRs | Why Added | Where |
|---|---|---|---|
| **A1** | Honor `${XDG_STATE_HOME:-~/.local/state}/fovea/` for `sessions/`, `open/`, and `telemetry/` | `telemetry-design.md#storage` and `workstream-code-layout.md` specify XDG state resolution, whereas `B8` wrote the literal shorthand `~/.local/state/fovea/{sessions,open,telemetry}/`. | [ADR-0003](0003-records-and-state-ownership.md), [ADR-0010](0010-telemetry-recording-subset.md) |
| **A2** | Per-session file lock around session record read-modify-write | `#280` specifies a per-worktree lock (`with_record_lock`), but unlinked sessions have no worktree and Claude hooks can race with step-1 `fovea prompt` updates on the same session record. | [ADR-0003](0003-records-and-state-ownership.md) |

### Conflicts between the map and its sources

| ID | Map Passage | Cited Source Passage | Resolution Used in ADRs / Question |
|---|---|---|---|
| **C1** | Map §1 (`workstream-config.md`) and `#282` say *"no runtime dotfiles fallback; you convert them once"*, while `#289` (`opencode-local.md` line 47 / `agy.md` construct table) still says *"Honor `~/.config/local-review-only` as written (`open-pr.sh` checks it automatically)."* | `workstream-config.md#migration-from-current-settings` line 225 retires `~/.config/local-review-only` into user-layer `config.yaml` (`reviews.github.request: false` or `reviews.github.enabled: false`). | [ADR-0006](0006-settings-layers-and-required-checks.md) follows `#282` (no runtime reading of `~/.config/local-review-only`). Confirm that `backends/opencode.md` drops the `~/.config/local-review-only` construct row. |
| **C2** | Map §1 (`Fovea/README.md` row) notes that `Fovea/README.md` lists `/iterate` under Interactive Session Types and Available Commands (lines 32, 48) and omits Codex from Design Principles (line 14). | `B7` excludes `/iterate` from M1; `#274`–`#289` target Claude Code, OpenCode, Codex, and agy. | [ADR-0001](0001-m1-scope-and-decision-sources.md) follows `B7` and the 4-agent target set. Update `Fovea/README.md` when convenient. |
| **C3** | Map §1 (`workstream-concept.md#steps-and-blocking`) adopts *"steps optional unless required by settings"*, while row 18 rejects planned-step tracking and `#282` defers custom steps to `#later`. | `workstream-config.md#required-checks` and `#later` provide settings and enforcement only for `reviews.<name>.required` and `merge.conditions.<name>.required` in M1. | [ADR-0003](0003-records-and-state-ownership.md) and [ADR-0006](0006-settings-layers-and-required-checks.md) scope M1 required steps strictly to `reviews.*` and `merge.conditions.*`. |

### Needs a decision

| ID | Gap | Concrete Failure Scenario if Unresolved | Smallest Decision Needed from Evan |Affects |
|---|---|---|---|---|
| **E1** | **Calling-session ID resolution in CLI commands (`fovea prompt`, `fovea phase`)** | When an OpenCode (or Claude) session runs `fovea prompt <command>` or `fovea phase --attn` via its Bash tool, there is no hook stdin payload. In a worktree with two sessions (or an unlinked `/governor` or `/discuss` session), `cwd` cannot identify which session called `fovea`. | How `fovea` CLI resolves `(tool, native_id)` inside a shell tool call: (a) capture `native_id` from `opencode run` / `opencode session list --format json` at launch or match the single active session per `(tool, cwd)`, and/or (b) pass `--session <id>` or an env var when multiple sessions share a directory. | **M1a slice** ([ADR-0004](0004-session-identity-launch-and-linking.md), [ADR-0005](0005-running-check-exit-resume-and-attention.md)) |
| **E2** | **Pending-launch file contract in `<worktree>/.git/` (`B1`, `B2`)** | If a launch crashes before the session starts, a stale pending-launch file in `<worktree>/.git/` could link a later hand-started ad-hoc session in that worktree as `lead`. | Confirm filename (`.git/fovea-pending-launch.json`), fields (`tool`, `workstream_id`, `role`, `purpose`, `created_at`), and a short TTL (e.g., 60 s) or PID check after which an unconsumed file is ignored. | **M1a slice** ([ADR-0004](0004-session-identity-launch-and-linking.md)) |
| **E3** | **`opencode session list --format json` running vs persisted distinction (`B4`)** | `opencode run` sessions persist on the shared server after finishing (`opencode-local.md` §5). If `opencode session list --format json` lists persisted exited sessions without a live-running flag, `/finalize` and lead checks will treat exited OpenCode sessions as still running. | Confirm whether `opencode session list --format json` (or OpenCode's local server API) exposes an active/busy field, or whether presence in `opencode session list` without an active turn counts as `not running` (resumable) for lead check and `/finalize`. | **M1a slice** ([ADR-0005](0005-running-check-exit-resume-and-attention.md)) |
| **E4** | **Coexistence of Fovea and dotfiles OpenCode wrappers during M1a (`#289` Open #1)** | Dotfiles already deploys `~/.config/opencode/commands/<name>.md`. Because `fovea install` never overwrites files it didn't write, installing Fovea on a dotfiles-managed machine will report a clash for all 12 existing OpenCode wrappers. | Confirm whether M1a tests OpenCode with an isolated `XDG_CONFIG_HOME`, a `--force-adopt-dotfiles` flag on `fovea install`, or by retiring dotfiles' OpenCode wrappers at M1a install time. | **M1a slice** ([ADR-0008](0008-prompt-delivery-and-composition.md)) |
| **E5** | **`fovea prompt <command>` fragment and provider filtering** | Printing all tracker modules, all bot modules, and all shared defaults on every command wastes tokens on small commands like `/merge` or `/finalize`. | Should `assets/data/commands.yaml` list which provider kinds (`tracker`, `bot`) and `defaults/` fragments each command needs, or should `fovea prompt` print all active ones unconditionally in M1a? | **M1a** ([ADR-0008](0008-prompt-delivery-and-composition.md)) |
| **E6** | **Surface naming transforms (`2026-11-09-ticket-naming-convention.md`)** | `#282` adopts `naming.<surface>.{form,template}` and `naming.base`, citing a doc marked "Partly outdated" without restating the surface transforms (`kebab`, `words`, `Title`, `snake`) or `{base}` token expansion. | Confirm that `ui/names.py` carries forward the existing `workstream.py` surface transforms (`kebab`, `words`, `Title`, `snake`) and `{base}`/`{key}`/`{desc}`/`{type}` tokens unchanged. | **M1a** ([ADR-0006](0006-settings-layers-and-required-checks.md)) |
| **E7** | **Legacy `wf-event.sh` calls in commands (`review.result`, `ticket.start`)** | `B8` restricts M1a telemetry to 9 v0 events, excluding `review.*` and `ticket.start`, while `open-pr.sh`/`pr-body.sh` today reads `review.result` from the v1 telemetry log. | Confirm that `ui/documents.py` reads review round summaries from `<worktree>/.workstream.json` (`reviews[]`) and `<git-dir>/review-report.json` rather than telemetry, and any remaining `wf-event.sh` shim calls for non-M1a events no-op. | **M1a** ([ADR-0010](0010-telemetry-recording-subset.md)) |
| **E8** | **Minimal CLI view (`fovea list` / `fovea show`) in M1a vs M1b** | Map §6 places `fovea list` and `fovea show <id>` in M1b (blocked on `B10`–`B12`), but the first M1a integration ticket prompt in `fovea-m1-migration-plan.md` (§6) asks to *"Show both in a single CLI view with agent, ticket or workstream, latest activity, and attention."* | Include a single-host, on-demand `fovea list` / `fovea show` reading local `<state-root>/{sessions,open}/` and `<worktree>/.workstream.json` in M1a (leaving cross-host cache, GitHub refresh, and unlinked worktree scan for M1b)? | **M1a slice** ([ADR-0001](0001-m1-scope-and-decision-sources.md)) |
| **E9** | **Shell PATH installation for `fovea`, `fovea-hook`, and `wm` (`#289` Open #3)** | Every command's step 1 runs `fovea prompt <command>` and stops if `fovea` is not on `PATH` (including inside Claude's Bash tool and OpenCode's shell). | Pick `uv tool install --editable <clone>` (putting `fovea`, `fovea-hook`, and `wm` in `~/.local/bin`) for M1a local development. | **M1a slice** ([ADR-0002](0002-code-layout-and-boundaries.md)) |
| **E10** | **Pre-launch `mem-guard` check during M1a** | `opencode-local.md` runs `mem-guard.sh check` before launching a session, while `#282` defers `mem_*` keys and `B14` (adding `opencode` to `mem_agent_names` in `adapters/host/memory.py`) is queued for M1b. | Should M1a `/start` and `/discuss` call `adapters/host/memory.py` with hard-coded M1 thresholds (pulling `B14` into M1a), or wait for M1b? | **M1a / M1b boundary** ([ADR-0009](0009-agent-capability-contract.md)) |
| **E11** | **Same-name custom reviewer/lens collision behavior (`B5`)** | `#289` line 91 says a repo reviewer with the same name as a Fovea default *"doesn't replace Fovea's; to change one, add it under another name."* | When discovery finds a custom reviewer/lens in `R`/`P`/`U` or `.claude/agents/` with the same name as a Fovea default, should it warn and keep Fovea's default, or fail with an error? | **M1a** ([ADR-0008](0008-prompt-delivery-and-composition.md)) |
| **E12** | **Timing of the D11/D5/D1 discovery & herdr join spike (`B9`)** | `fovea-roadmap.md` line 15 and `workstream-ui.md` line 378 state *"M1 starts by testing D11, D5 and D1"*, while the decision map splits M1 into M1a (unblocked now) and M1b (starting with `B9`). | Confirm that M1a proceeds immediately while the `B9` (`D11`/`D5`/`D1`) spike opens M1b. | **M1a / M1b sequencing** ([ADR-0001](0001-m1-scope-and-decision-sources.md)) |
