# semble evaluation artifacts

Supporting data for [the 2026-12-20 evaluation](../2026-12-semble-code-search.md) (issue #7).

- `queries.json` — 12 pre-registered Fovea queries and 12 Kardashev queries with expected path and symbol.
- `queries_linux.json` — 12 Linux queries plus literal `grep_terms` for the CLI scale probe.
- `semble_instructions.md` — the installer's MCP instruction block (pinned to `semble[mcp]==0.9.2`), appended to semble-arm prompts.
- `bench.py` — runs one fresh headless Claude Code or OpenCode session per (repo, query, agent, approach), denies edit/write/Bash, parses agent-reported tokens/turns/tool calls, grades path and symbol, writes `runs/<repo>/<query>/<agent>/<approach>/meta.json` + `raw.*`, and aggregates `results.json` / `results.csv`.
- `probe.py` — CLI-level probe: cold index build (wall, max RSS, cache size), 12 warm searches (latency, hit@1/hit@5, output tokens, optional `rg -l` baseline), and a temporary-repo worktree/staleness probe.
- `results.csv` / `results.json` — 96 agent runs (Fovea 48, Kardashev 48); columns carry tokens, wall seconds, turns, tool calls, semble calls, path/symbol match and final answer.
- `index-probe.json` — cold/warm cache measurements for Fovea and Kardashev plus the worktree probe.
- `index-probe-linux.json` — Linux clone (`5c47761b`, 97,280 files) cold probe: timed out at 900 s with a 3.9 GB partial cache and 1.7M semantic vectors; warm queries and the Linux agent matrix were not run.

Reproduce from a clone with `uv`, Claude Code and OpenCode on `PATH`, and the `claude-haiku-5-5` (Claude Code) and `opencode-go/claude-haiku-5-5` (OpenCode) models available:

```sh
uv tool install "semble[mcp]==0.9.2"
python3 bench.py --bench-dir <dir> --warm-indexes --repo fovea=<fovea> --repo kardashev=<kardashev-main>
python3 bench.py --bench-dir <dir> --warm-indexes --queries queries_linux.json --repo linux=<linux> --only-repo linux
python3 probe.py --repo fovea=<fovea> --repo kardashev=<kardashev-main> --queries queries.json \
  --out index-probe.json --cache-root <cache> --worktree-probe
python3 probe.py --repo linux=<linux> --queries queries_linux.json --out index-probe-linux.json --cache-root <cache>
```

These commands have not been rerun against the committed scripts; the committed results were produced by an earlier harness (its `model` column holds configured IDs, not observed output). `probe.py` parses BSD `/usr/bin/time -l` output and runs on macOS only.

The recorded runs had warm indexes, warmed outside the committed scripts. `--warm-indexes` reproduces that condition with one CLI search per repo against the default cache; without it, the first semble-arm run per repo builds the index in-session, which on a large repo (97k files took over 15 minutes in the Linux probe) exceeds the 240 s run timeout.

`index-probe.json` predates the current `probe.py` schema (no per-run `error` field, no warm `failed_queries`). `index-probe-linux.json` is hand-augmented: its git metadata, `partial_cache` breakdown, `note`, and `decision` fields were collected manually from the timeout run. `probe.py` emits a narrower `cold` schema on timeout and does not delete the partial cache.
