# M2 acceptance report — four agents, two hosts

- **Date:** 2026-12-16 · **Branch:** `Is133-agent-two-host-acceptance-cutover` · **Issue:** [#133](https://github.com/IdahoEv/Fovea/issues/133)

Code-side acceptance passes. Live two-host collection and real-config cutover do not: tower has no
installed `fovea` (its clone is two stale commits), no `hosts.tower` config exists on either host,
and dotfiles wrappers/helpers are still the live copies on both machines. One defect found and
fixed: the smoke isolation probe attached to the shared OpenCode server and inherited a stale
`PWD`, so its clean/leak verdicts were wrong. Cutover needs the owner approvals listed below.

**#99 landed (2026-12-17):** branch merged `origin/main` including
[#99](https://github.com/IdahoEv/Fovea/issues/99) (sandbox allowlisting and state-root relocation).
Re-run: isolated install/uninstall allowlisting passes on Mac and tower (existing user Codex/agy
entries and comments preserved, second install byte-identical, uninstall restores them); an isolated
Codex turn ran hooks, wrote session records under the state root, left the scratch `.git` mtimes
unchanged and hit no `EPERM`/`EROFS` retry. Remaining #99-era gap: `fovea prompt <command> --tool
codex` / `--tool agy` still refuses every M1b command as "not available on <tool> in this
milestone (agents: claude, opencode)" (`prompt.py` checks `agents`, not `agents_m1b`;
`features.yaml` also names only Claude/OpenCode), so wrappers install but command step 1 cannot run.
Also fixed a smoke isolation leak found on re-run: `scripts/smoke` did not set `HERDR_APP_HOME`, so
`fovea install` wrote to the owner's real `~/.config/herdr-app` or clashed there.

## Tool versions

| Tool | Mac (`Mac.localdomain`, Darwin arm64) | Tower (`MSI-Tower-01`, Linux WSL2 x86_64) |
|---|---|---|
| Claude Code | 2.1.349 | 2.1.348 |
| OpenCode | v2.3.2 (`/opt/homebrew/bin`) | v2.4.2 (`~/.opencode/bin`) |
| Codex | 0.177.4 | 0.172.0 |
| agy | 1.5.29 | 1.5.32 |
| hc (herdr core) | 0.1.22 | 0.1.22 |
| uv | 0.13.6 | 0.13.1 |
| fovea | 0.1.0 installed (`uv tool`) | **not installed** |

Tower `ssh` is blocked by a Tailscale check; all tower evidence below came through `hc exec --on tower`
(machine state `connected`).

## Baseline checks (this checkout)

| Check | Result |
|---|---|
| `uv run ruff check` | pass |
| `uv run mypy --strict src` | pass, 126 files |
| `uv run lint-imports` | 13 contracts kept |
| `uv run pytest` | 1684 passed, 2 skipped |
| `uv run pytest -m live` | 9 passed |

## Acceptance criteria

| AC | Verdict | Evidence |
|---|---|---|
| 1. Discover all four agents, both hosts, outside herdr; one Triage List, needs-you order, readiness refresh, verified jump/native resume | **Partial** | Mac: `fovea snapshot --host-json` identical inside herdr and via `hc exec` (374 sessions, same `host_id`); `fovea list` row 1 is the `[!]` needs-you entry; `fovea refresh` ok (`rate_limited: false`); panel returns the same rows. Tower: agent binaries present and hc terminals live (codex, agy), but `fovea snapshot` fails `spawn_failed: cannot start fovea` — a temp-clone snapshot works and its `herdr_core_id` (`df95e5c5…`) matches hc's tower identity. Jump: fallback native-resume commands print correctly with the second-copy warning; verified attach is not demonstrable — no live terminal carries a `fovea_session` label (`joins: []`), and Codex/agy sessions here were hand-launched, so they have no Fovea records (`fovea session discover` → `no codex threads found`). |
| 2. Same-directory concurrency; ambiguous/reused terminals; disconnect/recovery; safe local actions; remote mutations disabled | **Partial** | Same-directory concurrency and safe local actions were not exercised live on both hosts; suite-backed only: `test_record_write.py` (concurrent session/workstream writers), `test_telemetry.py` (no duplicate seq), plus a parallel xdist run on this checkout. Ambiguous/reused-terminal rejection covered by `test_join.py` / `test_terminals.py`. Recovery demonstrated: tower unreachable by ssh, reachable and collecting-capable via herdr core. Remote mutations: `fovea jump --host tower` → `no host tower has reported`; `jump.resolve` prints `on <machine>: …` and never executes remotely; the collector's only remote operation is the read-only snapshot with core-ID identity check (`collect.py`). No herdr server restart was performed (would disrupt live terminals). |
| 3. Claude/OpenCode parity; Codex/agy M1 scope in isolated profiles; unattended OpenCode review; `/land` cleanup; clean first-review | **Partial** | Parity and isolated scope pass: `-m live` suite green against real binaries. Smoke harness, isolated root `~/fovea-smoke` + scratch repo `/Users/Shared/Scratch`: `reset` installs from this checkout for all four agents (now including `herdr-app/` under the smoke root); latest `check`: OpenCode clean, Claude probe blocked by the owner account's 5-hour usage limit (earlier run all clean). #99 re-run: isolated Codex turn ran hooks, wrote state records under the smoke state root, no `.git` writes and no `EPERM`/`EROFS` retry; Codex/agy allowlist entries verified on both hosts. Gap: `fovea prompt` refuses all Codex/agy commands at step 1 (see #99 note), so wrapper command scope is not executable end to end. Unattended OpenCode review, `/land` record cleanup (`fovea finish`), and clean first-review are not evidenced at this commit — they happen in and after this PR's review/land steps (exception 5). |
| 4. Install/rollback per agent; cutover workflows with dotfiles helpers off PATH; allowlist empty; owner approval before each cutover | **Isolated pass; real cutover pending** | Isolated install+uninstall proven on both hosts: Mac wrote 46 files (codex 13, agy 12, opencode 16, herdr mods 4, `wm` 1), tower temp clone the same 46; on both, uninstall removed everything except `opencode.json` reduced to its `$schema` stub. #99 allowlisting re-verified on both hosts: Codex `writable_roots` and agy `permissions.allow` / `globalPermissionGrants.allow` gain the state root and repo `.git`, preserve pre-existing user entries/comments and `network_access`, second install is byte-identical, and uninstall removes only the added entries. Off-PATH (`PATH` without `~/.local/bin`): `fovea config validate`, `snapshot`, and `list` all work. Allowlist empty at `tests/test_prompt_assets.py:62`, enforced by the suite. Real-config `fovea install` on Mac currently refuses: `~/.config/herdr-app/mods/fovea{,-footer}/{mod.json,main.js}` exist without Fovea's marker (byte-identical to `assets/herdr/`) — install writes nothing until they are removed or adopted. |

## Defect found and fixed

| Defect | Effect | Fix |
|---|---|---|
| Smoke probe ran `opencode run` without `--standalone` (`scripts/smoke.py` probe argv) | Probe attached to the already-running shared OpenCode server, which was started without smoke env; verdict `LOADS ~/.claude/CLAUDE.md` | `opencode run --standalone …`, regression assertion in `test_check_probes_each_agent_in_the_scratch_repo` |
| Probe subprocess env carried the caller's `PWD` (the Fovea checkout) while cwd was the scratch repo | OpenCode discovers project skills under `$PWD`: verdict `LOADS ~/.agents/skills/review-lens-contract` | Probe env sets `PWD` to the scratch workdir; asserted in the same test |
| Smoke env did not set `HERDR_APP_HOME` | `fovea install` in `scripts/smoke reset` read the owner's `~/.config/herdr-app` and failed on non-Fovea mods (or wrote there when absent) | Isolated `HERDR_APP_HOME` under the smoke root; env and reset docs updated; test assertion added |

## Exceptions and dependencies — owner approval needed before cutover

| # | Action | Why |
|---|---|---|
| 1 | Update tower's Fovea clone (currently 2 commits at `~/Documents/Development/Fovea/main`), `uv tool install` current code, add `hosts.tower` config (path) on Mac | Tower collection cannot run or be collected until then; AC1/AC4 live rows stay partial |
| 2 | On Mac, remove or adopt the 4 herdr mod files above, then delete dotfiles wrappers per agent (Mac: `~/.claude/commands` 21, `~/.config/opencode/commands` 12, `~/.codex/skills` 12, `~/.gemini/config/skills` 11; tower: 20/12/12/11) and run `fovea install` per agent | Real-config install refuses clashes by design (E4); each agent's cutover is a separate approval |
| 3 | Remove the 19 ADR-0011 helpers from `~/.local/bin` on both hosts (all 19 still present on both) | Code no longer calls them (off-PATH proof above); removal is the final cutover step, not yet done |
| 4 | Launch one Fovea-launched Codex and one agy session per host | Only way to prove live Codex/agy records and verified jump; existing terminals predate labeling |
| 5 | Run this PR's unattended OpenCode review and `/land` cleanup, and confirm clean first-review, before closing AC3 | These are PR-workflow steps after this report's commit; the `-m live` suite covers none of them |
| 6 | Decide whether M1b enables Codex/agy `fovea prompt` gating and feature map now or records wrappers-install-only as accepted scope | Wrappers are installed but `fovea prompt` rejects every Codex/agy command; #99 allowlist/state proof passes on both hosts |

No real config on either host was modified during this acceptance run; all installs used isolated
directories (smoke root, temp dirs, a deletable temp clone on tower).
