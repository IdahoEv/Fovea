# Evaluating semble for Fovea code search

- **Issue:** [#7](https://github.com/IdahoEv/Fovea/issues/7) · **Date:** 2026-12-20 · **Branch:** `Is7-evaluate-semble-code-search-fovea`
- **Verdict: adopt optionally, not a default dependency.** Measured for the `semble[mcp]==0.9.2` MCP mode only. OpenCode: median total tokens −33% (Fovea) and −35% (Kardashev), paired median wall −10% and −11%; all 48 answers graded correct. Claude Code: no reliable token gain (total tokens +4% Fovea, +26% Kardashev; uncached input+output −9% and −8%) and slower (paired median wall +16% and +17%; up to 3.7× tokens from extra MCP turns). Linux cold index exceeded 15 minutes (3.9 GB partial cache, 1.7M semantic vectors). Quality was 96/96 under lenient substring grading.

## Method

| Item | Choice |
|---|---|
| semble | `semble[mcp]==0.9.2` installed with `uv tool install`; MCP server launched with the installer's pinned `uvx --from "semble[mcp]==0.9.2" semble` |
| Agents | Claude Code `2.1.353`, OpenCode `v2.3.2`, headless, fresh session per run |
| Model | `claude-haiku-5-5` on both agents to isolate harness and search approach |
| Repos | Fovea (`4432900b`, 137 Python files in `src/`, 25k src lines); Kardashev `main/` (`7e8fc6a8`, 1,103 C# files, 131k lines, read-only); Linux clone (`5c47761b`, 97,280 files, 13 pre-existing modified files left untouched) for the CLI scale probe only |
| Queries | 12 per repo, pre-registered path and symbol ground truth, mixed natural-language and symbol queries ([queries.json](semble-2026-12/queries.json), [queries_linux.json](semble-2026-12/queries_linux.json)) |
| Arms | `semble`: installed MCP server plus the installer's verbatim instruction block appended to the prompt; `grep`: same prompt with native Read/Grep/Glob only. Both arms denied Edit/Write/Bash; Claude Code used `--strict-mcp-config --permission-mode dontAsk`, OpenCode used an isolated config denying edit/write/bash |
| Controls | 96 agent runs (2 repos × 12 queries × 2 arms × 2 agents), warm indexes, arm order shuffled per query with a fixed seed, same prompts per agent, 240 s timeout |
| Metrics | Tokens are the agent-reported total summed over turns (input + output + cache read/write; OpenCode adds reasoning). Cache reads are about 85% of the total, so the verdict uses totals and the uncached input+output medians are stated beside them; they differ in sign for Claude. Wall time is subprocess wall time including MCP/model startup. Correct = answer contains the expected path basename and a case-insensitive substring of the expected symbol |

Fovea F10 was re-graded after review (`sample_memory` → `sample_footprint`). One Claude semble run (F3) answered without calling semble. Grading is lenient string matching and no per-run hand review was recorded, so 96/96 is an upper bound on answer quality.

Recorded runs were not isolated from host user config: 13 of 96 answers begin with the persona line from the host `~/.claude/CLAUDE.md`, across both agents and both arms. `bench.py` now sets `OPENCODE_DISABLE_CLAUDE_CODE=1`, points OpenCode at an isolated `XDG_CONFIG_HOME`, and limits Claude Code to project setting sources. Recorded runs stamp the `model` column from the configured IDs rather than observed output, and Claude was invoked through the `haiku` alias; `bench.py` now passes pinned IDs and records the model each agent reports when present. The `warm indexes` control was warmed outside the committed scripts; `bench.py` now offers `--warm-indexes` (one CLI search per repo against the default cache before the matrix). The committed matrix and probe artifacts predate these fixes and have not been rerun with the committed scripts.

## Results

All 96 runs exited 0 and graded correct ([results.csv](semble-2026-12/results.csv), [results.json](semble-2026-12/results.json)).

### Fovea

Cells: tokens / wall seconds / correct.


| Query | Claude grep | Claude semble | OpenCode grep | OpenCode semble |
|---|---|---|---|---|
| F1 | 226k / 11.8s / Y | 282k / 13.4s / Y | 152k / 12.1s / Y | 100k / 11.6s / Y |
| F2 | 116k / 5.7s / Y | 191k / 7.7s / Y | 105k / 7.4s / Y | 67k / 5.3s / Y |
| F3 | 428k / 13.4s / Y | 186k / 10.9s / Y | 150k / 10.2s / Y | 44k / 7.5s / Y |
| F4 | 115k / 5.2s / Y | 199k / 8.3s / Y | 99k / 6.3s / Y | 67k / 5.3s / Y |
| F5 | 217k / 10.0s / Y | 200k / 8.8s / Y | 154k / 10.6s / Y | 80k / 7.4s / Y |
| F6 | 168k / 7.6s / Y | 194k / 7.6s / Y | 75k / 5.6s / Y | 44k / 4.6s / Y |
| F7 | 261k / 9.6s / Y | 197k / 14.5s / Y | 103k / 7.9s / Y | 95k / 8.7s / Y |
| F8 | 110k / 5.3s / Y | 191k / 10.7s / Y | 93k / 7.3s / Y | 93k / 7.4s / Y |
| F9 | 253k / 11.8s / Y | 152k / 8.3s / Y | 152k / 13.0s / Y | 127k / 12.7s / Y |
| F10 | 122k / 7.2s / Y | 247k / 10.7s / Y | 140k / 9.3s / Y | 96k / 9.1s / Y |
| F11 | 203k / 8.9s / Y | 160k / 10.6s / Y | 257k / 14.3s / Y | 72k / 8.5s / Y |
| F12 | 243k / 9.0s / Y | 155k / 7.6s / Y | 82k / 6.9s / Y | 68k / 7.2s / Y |

### Fovea summary

| Agent | Approach | n | correct | median tokens | mean tokens | median wall s | mean wall s | median turns | semble calls |
|---|---|---|---|---|---|---|---|---|---|
| claude | grep | 12 | 12/12 | 209996 | 205026 | 8.97 | 8.79 | 6.0 | 0 |
| claude | semble | 12 | 12/12 | 192581 | 196218 | 9.67 | 9.91 | 5.0 | 21 |
| opencode | grep | 12 | 12/12 | 122439 | 130155 | 8.59 | 9.23 | 4.0 | 0 |
| opencode | semble | 12 | 12/12 | 75646 | 79320 | 7.48 | 7.93 | 3.0 | 17 |

| Paired comparison | Result |
|---|---|
| claude | median token delta +3.8% (mean +14.2%); median wall delta +16.3%; token W/L/T 6/6/0; wall W/L/T 5/7/0 |
| opencode | median token delta -33.3% (mean -34.0%); median wall delta -10.2%; token W/L/T 11/1/0; wall W/L/T 9/3/0 |

### Kardashev

Cells: tokens / wall seconds / correct.


| Query | Claude grep | Claude semble | OpenCode grep | OpenCode semble |
|---|---|---|---|---|
| K1 | 164k / 7.8s / Y | 314k / 11.9s / Y | 97k / 9.3s / Y | 159k / 11.6s / Y |
| K2 | 268k / 9.4s / Y | 327k / 11.2s / Y | 381k / 16.9s / Y | 189k / 16.7s / Y |
| K3 | 151k / 7.2s / Y | 206k / 9.7s / Y | 103k / 10.1s / Y | 68k / 6.8s / Y |
| K4 | 312k / 10.3s / Y | 205k / 8.0s / Y | 142k / 10.3s / Y | 69k / 8.7s / Y |
| K5 | 156k / 7.2s / Y | 576k / 17.2s / Y | 179k / 13.7s / Y | 98k / 8.6s / Y |
| K6 | 201k / 8.6s / Y | 152k / 10.0s / Y | 68k / 9.2s / Y | 70k / 11.7s / Y |
| K7 | 260k / 10.1s / Y | 204k / 8.5s / Y | 119k / 10.0s / Y | 99k / 8.7s / Y |
| K8 | 160k / 10.7s / Y | 207k / 11.9s / Y | 157k / 10.5s / Y | 110k / 9.2s / Y |
| K9 | 200k / 8.3s / Y | 263k / 9.7s / Y | 307k / 16.9s / Y | 169k / 18.5s / Y |
| K10 | 388k / 14.1s / Y | 258k / 10.7s / Y | 264k / 16.8s / Y | 125k / 13.4s / Y |
| K11 | 240k / 8.2s / Y | 541k / 14.9s / Y | 122k / 9.7s / Y | 164k / 13.8s / Y |
| K12 | 200k / 7.6s / Y | 152k / 6.5s / Y | 108k / 8.0s / Y | 70k / 7.3s / Y |

### Kardashev summary

| Agent | Approach | n | correct | median tokens | mean tokens | median wall s | mean wall s | median turns | semble calls |
|---|---|---|---|---|---|---|---|---|---|
| claude | grep | 12 | 12/12 | 200397 | 224921 | 8.44 | 9.14 | 5.5 | 0 |
| claude | semble | 12 | 12/12 | 232774 | 283668 | 10.37 | 10.85 | 5.0 | 25 |
| opencode | grep | 12 | 12/12 | 131558 | 170722 | 10.20 | 11.78 | 4.5 | 0 |
| opencode | semble | 12 | 12/12 | 104333 | 115666 | 10.40 | 11.25 | 4.0 | 16 |

| Paired comparison | Result |
|---|---|
| claude | median token delta +25.6% (mean +39.0%); median wall delta +17.0%; token W/L/T 5/7/0; wall W/L/T 4/8/0 |
| opencode | median token delta -35.3% (mean -21.8%); median wall delta -11.0%; token W/L/T 9/3/0; wall W/L/T 8/4/0 |

## Integration surface

Sandboxes used a temporary `HOME` with pre-existing agent files.

| Agent | MCP config | Instructions | Sub-agent | Skill |
|---|---|---|---|---|
| Claude Code | `~/.claude.json` (`mcpServers.semble`) | `~/.claude/CLAUDE.md` (marked block) | `~/.claude/agents/semble-search.md` | `~/.claude/skills/semble/SKILL.md` |
| OpenCode | `${XDG_CONFIG_HOME:-~/.config}/opencode/opencode.jsonc` or `.json` (`mcp.semble`) | `<opencode config dir>/AGENTS.md` (marked block) | `<opencode config dir>/agents/semble-search.md` | `~/.agents/skills/semble/SKILL.md` (shared) |
| Codex | `~/.codex/config.toml` (`[mcp_servers.semble]`) | `~/.codex/AGENTS.md` (marked block) | `~/.codex/agents/semble-search.toml` | `~/.agents/skills/semble/SKILL.md` (shared) |
| Antigravity (`agy`) | `~/.gemini/config/mcp_config.json` (`mcpServers.semble`) | `~/.gemini/GEMINI.md` (marked block) | `~/.gemini/config/skills/semble-search/SKILL.md` | not supported |

`--type all` for four agents wrote/updated 14 files (shared skill once) and downloaded seven grammar libraries (8.2 MB). Configs pin `semble[mcp]==0.9.2` via `uvx`; upgrades require rerunning `semble install`.

| Install/uninstall test | Observed |
|---|---|
| Typical existing files (`.claude.json`, `.claude/CLAUDE.md`, `opencode.json`, `config.toml`, `GEMINI.md`) | Existing content preserved; marked blocks appended; JSON keys inserted on one line in places; still valid. |
| Uninstall of typical sandbox | `.claude.json`, `CLAUDE.md`, `config.toml`, `GEMINI.md` restored byte-identically. `opencode.json` left with an empty `"mcp": {}` key and changed formatting; new `.gemini/config/mcp_config.json` left with `{"mcpServers": {}}`; empty `.claude/agents`, `.claude/skills`, `.codex/agents`, `.config/opencode/agents`, `.gemini/config/skills/semble-search` directories and grammar cache remain. |
| Pre-existing files with semble's names | Installer reported `updated` and overwrote all five; uninstall deleted them instead of restoring originals. |
| Shared skill across OpenCode and Codex | One `~/.agents/skills/semble/SKILL.md` and pointer in each `AGENTS.md`; uninstalling Codex's skill deleted the shared file, leaving OpenCode's pointer dangling. |
| Fresh HOME, no OpenCode config | Created `${XDG_CONFIG_HOME}/opencode/opencode.jsonc` (not `.json`). Codex wrote `$HOME/.codex/config.toml` even when `CODEX_HOME` pointed elsewhere. |
| Config paths vs Fovea | Fovea honours `OPENCODE_CONFIG_DIR` and `CODEX_HOME`, prefers `opencode.json` when both exist and creates `.json` for new users; semble ignores both env vars, prefers an existing `.jsonc`, and creates `.jsonc` for new users. Both installed can split config across the two files. |
| Re-run install | Idempotent; bundle files reported `unchanged`. |

Fovea's `fovea install` plans owned actions, refuses unowned-file overwrites, records a manifest and reverses exactly (ADR-0008); semble meets none of those. Codex and Antigravity are semble targets (table); Fovea M1a targets Claude/OpenCode only, with Codex/agy in M1b (ADR-0009).

### Index location, storage, and staleness

| Probe | Fovea | Kardashev | Linux |
|---|---|---|---|
| Files in `code` index | 225 | 1,069 | incomplete (partial cache) |
| Cold index + first search | 1.40 s, 243 MB peak RSS | 1.53 s, 322 MB peak RSS | timed out at 900 s; no result |
| `code` index size | 12.0 MB | 32.3 MB | 3.9 GB partial (semantic vectors 1,704,446 × 256) |
| Warm CLI search median | 0.52 s | 0.60 s (0.58–0.71) | not run |
| hit@1 / hit@5 | 6/12 / 12/12 | 5/12 / 11/12 | not run |
| CLI output for 12 queries | 11.8k approx tokens | 12.4k approx tokens | not run |

- **Location:** macOS `~/Library/Caches/semble/`; Linux `${XDG_CACHE_HOME:-~/.cache}/semble`; Windows `%LOCALAPPDATA%\semble\Cache`. Absolute `SEMBLE_CACHE_LOCATION` overrides; grammars sit under `~/.cache/semble/grammars/<version>/<platform>/`.
- **Keying:** one directory per `sha256(resolved absolute repo path)`, with `index/` for `code` and sibling `index-<scope>` full indexes for `docs`, `config`, `all`.
- **Files:** `metadata.json` (models, content type, chunk size 750, cache version 3, per-file `mtime_ns` and chunk ranges), `chunks.json`, `semantic_index/`, `sparse_index/`. Kardashev warned `Language nginx/gdshader not found, falling back to line chunking`.
- **Refresh:** each search walks non-ignored files and compares `mtime_ns` and file set against metadata; changes rebuild incrementally, settings/model/version changes rebuild fully. Files over 1 MB skipped; `.gitignore`/`.sembleignore` apply.
- **Git worktrees:** key is resolved path, no git awareness. Temporary repo: `main` and linked `wt` each built separate 252 KB full indexes; editing `main` updated in place (0.50 s); the `wt` key was not re-checked after the edit; delete and touch/mtime worked; ignored files and Markdown stayed out of `code`; `--content docs` added sibling `index-docs/`. Renaming `wt` created a third key and left the old `wt` key stale (`semble clear orphans`); the main repo's key was unaffected.
- **Linux scale limit:** cold search hit the 15-minute cap; partial cache 3.9 GB (no `metadata.json`/`chunks.json`) with 1.7M vectors and a 2.1 GB sparse index. Warm queries and the agent matrix were not run.

## Fit with Fovea

| Principle / ADR | Effect |
|---|---|
| ADR-0007 prompt ownership | Fovea ships no global/project instruction files and never edits a user's `CLAUDE.md`/`AGENTS.md`. Semble's installer and documented path write marked blocks to global `CLAUDE.md`, `AGENTS.md`, `GEMINI.md`. Fovea cannot adopt that installer path without violating prompt ownership. |
| ADR-0008 delivery and composition | Fovea loads Claude as a plugin and thin wrappers on other agents. `fovea install` never overwrites unowned files and records all writes for exact `fovea uninstall` reversal. Semble's MCP mode requires per-agent `mcpServers` config, global sub-agent/skill files and instruction blocks; its installer overwrites same-name files, does not reverse exactly, deletes the shared skill for other agents, and uses conflicting config paths. CLI mode avoids MCP config but still writes global instruction blocks unless Fovea owns the wrapper. |
| ADR-0009 capability contract | `commands.yaml` has no `mcp` feature or fallback; M1a targets Claude/OpenCode, Codex/agy are M1b. A default dependency would add a required/optional capability, support matrix, sandbox implications (external process, network/HF downloads) and install paths for four agents. An optional CLI-only wrapper would need an availability check with grep fallback and Claude + OpenCode manual prompt testing. |
| Agent neutrality / token principle | Semble supports Claude, OpenCode, Codex and Antigravity through both MCP and CLI; CLI mode is agent-neutral. The measured OpenCode gains and Claude variance support only an opt-in path, not a default. |
| ADR-0013 worktree removal | `fovea worktree remove --cleanup` closes Fovea state only. Semble keeps a per-path index in its own cache (`~/Library/Caches/semble/`, 12–32 MB per repo here) that Fovea does not track, so a removed or renamed worktree leaves it orphaned. A Fovea-owned wrapper must clean it or document it. |
| Scope | Investigation only; no Fovea prompts, source or install code changed; M1 tickets F1–F5 untouched. |

## Maintenance risk

| Item | Finding |
|---|---|
| License | MIT for code, `minishlab/blink-code-16M-int8` and `minishlab/shimmer` weights (HF metadata). |
| Maturity / cadence | Created 2026-04-06; 40 PyPI versions (0.0.1 → 0.9.2 on 2026-12-15), 30 GitHub releases, 3–12 per month; `Development Status :: 4 - Beta`; pre-1.0 schema/cache changes (cache version 3); exact version pins in configs mean reinstall + MCP restart after upgrades. |
| Bus factor | 14 contributors; two maintainers account for 167 of 179 commits (~93%: Pringled 125, stephantul 42); 6.58k stars, 301 forks, 18 watchers, 5 open issues, 1 open PR (2026-12-20); MinishLab (Model2Vec) project. |
| Dependency weight | 51 Python distributions, 190 MB uv tool env (scipy 71 MB, numpy 26 MB, cryptography 12 MB, tokenizers 10 MB, model2vec_rs 9 MB, semble-grammars 8.4 MB, hf-xet 8 MB, MCP server stack); requires `uv`; downloads models (~2 MB) and grammars (8.2 MB so far) from Hugging Face/GitHub on first use; CPU-only, no API keys. |
| Operational | One stdio MCP server and in-memory index per agent session; CLI mode pays Python/model startup per call; each search stats every non-ignored file to validate cache; multi-GB indexes on very large repos. |

## Recommendation

**Adopt optionally — not a default or Fovea-installed integration.** The OpenCode MCP gain held across all 24 OpenCode pairs in this one run (one model, one run per pair). Claude shows no reliable token gain and is 16–17% slower in wall time. Linux hits a 15-minute/3.9 GB cold-start cliff. The installer conflicts with ADR-0007/0008/0009; users install `semble` themselves outside Fovea.

Proposed follow-up tickets (not created):

1. Optional Fovea-owned `semble` CLI skill/sub-agent: detect `semble` on `PATH`, use `semble search` (no global instruction/MCP edits), fall back to Grep/Read, test Claude + OpenCode. The CLI path is unmeasured; its own Claude + OpenCode bench is required before adoption.
2. Document opt-in semble caveats: per-worktree indexes, cache cleanup on worktree removal (ADR-0013), monorepo cold build, version pinning.

## Artifacts

[semble-2026-12/README.md](semble-2026-12/README.md): queries, scripts, results, and probe JSON.
