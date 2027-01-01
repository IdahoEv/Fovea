# M2 acceptance report — four agents, two hosts

- **Date:** 2026-12-16; live cutover 2027-01-01 · **Issues:** [#133](https://github.com/IdahoEv/Fovea/issues/133), [#241](https://github.com/IdahoEv/Fovea/issues/241)

Both hosts are cut over and `fovea list` collects them live. One live check fails: **Fovea cannot
launch Codex or agy on tower**, which has no herdr-app window. Tower's session records and `jump`
were verified on sessions started by hand with `hc run --on tower`.

**#99 landed (2026-12-17):** branch merged `origin/main` including
[#99](https://github.com/IdahoEv/Fovea/issues/99) (sandbox allowlisting and state-root relocation).
Re-run: isolated install/uninstall allowlisting passes on Mac and tower (existing user Codex/agy
entries and comments preserved, second install byte-identical, uninstall restores them); an isolated
Codex turn ran hooks, wrote session records under the state root, left the scratch `.git` mtimes
unchanged and hit no `EPERM`/`EROFS` retry. Remaining #99-era gap: `fovea prompt <command> --tool
codex` / `--tool agy` still refuses every M1b command as "not available on <tool> in this
milestone (agents: claude, opencode)" (`prompt.py` checks `agents`, not `agents_m1b`;
`features.yaml` also names only Claude/OpenCode), so wrappers install but command step 1 cannot run.
This gap is closed: `prompt.py` has checked `agents_m1b` since 2026-12-18 (`c1bb0d8`). On 2027-01-01
`fovea prompt kickoff` ran in live Codex and agy sessions on both hosts; no other command was run live.
Also fixed a smoke isolation leak found on re-run: `scripts/smoke` did not set `HERDR_APP_HOME`, so
`fovea install` wrote to the owner's real `~/.config/herdr-app` or clashed there.

## Live cutover (2027-01-01)

| #241 check | Primary (Mac) | Tower |
|---|---|---|
| Clone, `uv tool install -e`, `hosts.tower` | Pass: `hosts.tower` added, `fovea refresh` reports `tower: read`, tower sessions listed | Pass: clone and install at `ff72eeb` |
| Old mods and wrappers gone, `fovea install` clean | Pass: wrappers already removed while dogfooding; a second install left the manifest unchanged | Pass: old files moved to `~/fovea-cutover-backup/`; second install left the manifest unchanged |
| 19 ADR-0011 helpers absent; `config validate`, `snapshot`, `list` work without `~/.local/bin` | Pass | Pass |
| Fovea-launched Codex session: record and `jump` | Pass: `fovea discuss --launcher codex-herdr`, panel click attached | **Fail**: `no Herdr window at ~/.config/herdr-app/herdr-app.sock`, from `hc exec` and from a tower terminal shown on the Mac |
| Fovea-launched agy session: record and `jump` | Pass | **Fail**, same cause |
| Hand-started Codex and agy: record and `jump` from the Mac | — | Pass: `hc attach tower/t16` and `tower/t17`, panel click showed each |

- `fovea install` has no per-agent option; one run covers all four agents.
- Without `--yes`, install left agy's command grants and the Codex statusline provider unapplied.
- Tower's chezmoi source is now on `Is310-trim-dotfiles-fovea-overlap` and applied, as on the Mac.
- Tower needed Codex's Fovea hooks approved with `/hooks`, and a folder-trust prompt per agent.
- The Mac's `fovea-header` mod was moved to `~/.config/herdr-app/fovea-header.bak` and reinstalled.

## Defects found in the live cutover (not fixed)

| Defect | Effect |
|---|---|
| One pending-launch file per checkout | Codex and agy launched seconds apart from one checkout: the Codex record got no purpose or launch ID. Launched alone, it got both |
| Codex and agy launch only into a local herdr-app window (or macOS Terminal) | A headless host cannot launch them |
| Panel rows are named for the folder (`main`, `talk main`), not the discussion topic | The owner could not recognize the new sessions in the Fovea panel |
| `fovea jump <id>` needs `--host <ID prefix>` for another host's session | Without it: `no session <id>`; the ID is listed on both |

## Tool versions

| Tool | Mac (Darwin arm64) | Tower (Linux WSL2 x86_64) |
|---|---|---|
| Claude Code | 2.1.358 | 2.1.348 |
| OpenCode | v2.3.2 | v2.4.2 |
| Codex | 0.180.0 | 0.172.0 |
| agy | 1.6.7 | 1.5.32 |
| hc (herdr core) | 0.1.23 | 0.1.22 |
| uv | 0.13.6 | 0.13.1 |
| fovea | 0.1.0, editable, `ff72eeb` | 0.1.0, editable, `ff72eeb` |

Tower commands ran through `hc exec --on tower`.

## Baseline checks (2026-12-16 checkout)

| Check | Result |
|---|---|
| `uv run ruff check` | pass |
| `uv run mypy --strict src` | pass, 126 files |
| `uv run lint-imports` | 13 contracts kept |
| `uv run pytest` | 1684 passed, 2 skipped |
| `uv run pytest -m live` | 9 passed |

## #133 acceptance criteria (evidence of 2026-12-16)

The live rows above supersede the two-host, cutover and Codex/agy session gaps recorded here. The
`fovea prompt` refusal was fixed separately (see the #99 note).

| AC | Verdict | Evidence |
|---|---|---|
| 1. Discover all four agents, both hosts, outside herdr; one Triage List, needs-you order, readiness refresh, verified jump/native resume | **Partial** | Mac: `fovea snapshot --host-json` identical inside herdr and via `hc exec` (374 sessions, same `host_id`); `fovea list` row 1 is the `[!]` needs-you entry; `fovea refresh` ok (`rate_limited: false`); panel returns the same rows. Tower: agent binaries present and hc terminals live (codex, agy), but `fovea snapshot` fails `spawn_failed: cannot start fovea` — a temp-clone snapshot works and its `herdr_core_id` (`df95e5c5…`) matches hc's tower identity. Jump: fallback native-resume commands print correctly with the second-copy warning; verified attach is not demonstrable — no live terminal carries a `fovea_session` label (`joins: []`), and Codex/agy sessions here were hand-launched, so they have no Fovea records (`fovea session discover` → `no codex threads found`). |
| 2. Same-directory concurrency; ambiguous/reused terminals; disconnect/recovery; safe local actions; remote mutations disabled | **Partial** | Same-directory concurrency and safe local actions were not exercised live on both hosts; suite-backed only: `test_record_write.py` (concurrent session/workstream writers), `test_telemetry.py` (no duplicate seq), plus a parallel xdist run on this checkout. Ambiguous/reused-terminal rejection covered by `test_join.py` / `test_terminals.py`. Recovery demonstrated: tower unreachable by ssh, reachable and collecting-capable via herdr core. Remote mutations: `fovea jump --host tower` → `no host tower has reported`; `jump.resolve` prints `on <machine>: …` and never executes remotely; the collector's only remote operation is the read-only snapshot with core-ID identity check (`collect.py`). No herdr server restart was performed (would disrupt live terminals). |
| 3. Claude/OpenCode parity; Codex/agy M1 scope in isolated profiles; unattended OpenCode review; `/land` cleanup; clean first-review | **Partial** | Parity and isolated scope pass: `-m live` suite green against real binaries. Smoke harness, isolated root `~/fovea-smoke` + scratch repo `/Users/Shared/Scratch`: `reset` installs from this checkout for all four agents (now including `herdr-app/` under the smoke root); latest `check`: OpenCode clean, Claude probe blocked by the owner account's 5-hour usage limit (earlier run all clean). #99 re-run: isolated Codex turn ran hooks, wrote state records under the smoke state root, no `.git` writes and no `EPERM`/`EROFS` retry; Codex/agy allowlist entries verified on both hosts. Gap: `fovea prompt` refuses all Codex/agy commands at step 1 (see #99 note), so wrapper command scope is not executable end to end. Unattended OpenCode review, `/land` record cleanup (`fovea finish`), and clean first-review are not evidenced at this commit — they happen in and after this PR's review/land steps (see Open items). |
| 4. Install/rollback per agent; cutover workflows with dotfiles helpers off PATH; allowlist empty; owner approval before each cutover | **Isolated pass; real cutover pending** | Isolated install+uninstall proven on both hosts: Mac wrote 46 files (codex 13, agy 12, opencode 16, herdr mods 4, `wm` 1), tower temp clone the same 46; on both, uninstall removed everything except `opencode.json` reduced to its `$schema` stub. #99 allowlisting re-verified on both hosts: Codex `writable_roots` and agy `permissions.allow` / `globalPermissionGrants.allow` gain the state root and repo `.git`, preserve pre-existing user entries/comments and `network_access`, second install is byte-identical, and uninstall removes only the added entries. Off-PATH (`PATH` without `~/.local/bin`): `fovea config validate`, `snapshot`, and `list` all work. Allowlist empty at `tests/test_prompt_assets.py:62`, enforced by the suite. Real-config `fovea install` on Mac currently refuses: `~/.config/herdr-app/mods/fovea{,-footer}/{mod.json,main.js}` exist without Fovea's marker (byte-identical to `assets/herdr/`) — install writes nothing until they are removed or adopted. |

## Defect found and fixed

| Defect | Effect | Fix |
|---|---|---|
| Smoke probe ran `opencode run` without `--standalone` (`scripts/smoke.py` probe argv) | Probe attached to the already-running shared OpenCode server, which was started without smoke env; verdict `LOADS ~/.claude/CLAUDE.md` | `opencode run --standalone …`, regression assertion in `test_check_probes_each_agent_in_the_scratch_repo` |
| Probe subprocess env carried the caller's `PWD` (the Fovea checkout) while cwd was the scratch repo | OpenCode discovers project skills under `$PWD`: verdict `LOADS ~/.agents/skills/review-lens-contract` | Probe env sets `PWD` to the scratch workdir; asserted in the same test |
| Smoke env did not set `HERDR_APP_HOME` | `fovea install` in `scripts/smoke reset` read the owner's `~/.config/herdr-app` and failed on non-Fovea mods (or wrote there when absent) | Isolated `HERDR_APP_HOME` under the smoke root; env and reset docs updated; test assertion added |

## Open items

| Item | State |
|---|---|
| Fovea-launched Codex and agy on tower | Fails (see defects) |
| Same-directory concurrency, live | Only Codex and agy in one checkout (see defects) |
| Disconnect/recovery, live on both hosts | Not exercised |
| Safe local actions, live on both hosts | Not checked in #241 beyond `jump` |
| Unattended OpenCode review, `/land` cleanup, clean first-review (#133 AC3) | Not checked in #241 |
