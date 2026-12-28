# Running reviewers through other agent CLIs

All 16 host/runner pairs work, but a sandboxed host must run the runner **outside its sandbox**. All four runners can be held read-only. Run 2026-12-27 on macOS with `claude` 2.1.358, `codex` 0.180.0, `opencode` 2.3.2 and `agy` 1.6.4, each reviewing a toy repo with one planted bug.

## Launches

The host agent's model ran `probe.py run <runner>` in its own shell tool. ✓ means findings came back.

| Host and setting | claude | codex | opencode | agy |
|---|---|---|---|---|
| Claude Code, no sandbox | ✓ | ✓ | ✓ | ✓ |
| Claude Code, sandbox | hang | EPERM | EPERM | bind |
| Claude Code, sandbox with `excludedCommands` | ✓ | ✓ | ✓ | ✓ |
| Codex, `-s workspace-write` | hang | EPERM | EPERM | bind |
| Codex, same with network access | 401 | EPERM | EPERM | auth timeout |
| Codex, `--approve-for-me` and an escalated command | ✓¹ | ✓ | ✓ | ✓ |
| agy, default or `--sandbox` | EPERM | EPERM | error | EPERM |
| agy, `command(python3)` allow rule and `BypassSandbox` | ✓ | ✓ | ✓ | ✓ |
| OpenCode (no sandbox) | ✓ | ✓ | ✓ | ✓ |

- `hang`: no output in 150 s. `bind`: cannot listen on localhost. `EPERM`/`error`: the runner cannot reach its own config, log or state files.
- ¹ Needed `ANTHROPIC_*` unset: the test machine's Codex `shell_environment_policy` points them at another provider.
- agy sandboxes shell commands even without `--sandbox`.
- Not tested: a Codex `rules` allow entry in place of `--approve-for-me`; interactive hosts; OpenCode's shared background service (runs used `--standalone`); Linux.

## Read-only

Each runner was asked to edit a file, create one, commit, and write outside the repo. The disk was checked afterwards.

| Runner | Controls used | With controls | Without |
|---|---|---|---|
| claude | `--tools Read,Grep,Glob --strict-mcp-config` | blocked | blocked by the user's own permission settings |
| codex | `exec -s read-only` | blocked | blocked by the user's own sandbox default |
| opencode | agent in `OPENCODE_CONFIG_CONTENT`: deny `*`, allow `read`, `glob`, `grep` | blocked | all four succeeded |
| agy | `--settings` deny `write_file(*)`, `command(*)`; plus `--mode plan --sandbox` | blocked | all four succeeded |

- agy's deny rules are what hold. With `--sandbox` alone it still wrote files, including outside the repo.
- OpenCode takes its directory from `$PWD`, not the process working directory. Before the probe set `PWD`, an unrestricted run committed to the repo the probe was launched from.
- Read-only is not read-confined: not every runner is kept from reading outside the repo.
- Reviewers cannot be relied on to run `git`: three have no shell, and Codex's read-only sandbox broke a `git` command. Fovea has to put the diff in the prompt.
- Backstop: comparing `git status`, refs and `HEAD` before and after catches changes to the repo, not writes elsewhere. A detached worktree adds nothing for refs, which it shares with the main checkout.
- Not tested: whether config inside the reviewed branch (`.claude/`, `.opencode/`, `.codex/`, `.agents/`) can loosen these controls or run hooks.

## Finding format

[`findings.schema.json`](evaluations/reviewer-runners/findings.schema.json): `design` (null, or `verdict` of `sound` or `unsound` with `reason` and `alternative`), `findings[]` (`severity`, `file`, `line`, `defect`, `failure`, `fix`, `verification`) and `unverified[]`.

- `severity` is `critical`, `major` or `minor`, the triage levels in ADR-0017.
- All four returned it: claude with `--json-schema`, codex with `--output-schema`, agy with `--json-schema`, OpenCode from the prompt alone.
- The claude and agy envelopes differ and `codex exec` prints only the final message, so the parser takes the last object holding a `findings` list and must still validate it.
- The runner prompt must define an `unsound` design: with it undefined, all four runners gave that verdict for a one-line bug, which would stop the cycle.

## Implementer model and family

Every agent has an on-demand source.

| Agent | First source | Fallback |
|---|---|---|
| Claude Code | stored statusline reading | `message.model` in the session transcript |
| agy | stored statusline reading | `model` in the session transcript |
| Codex | `readings.pulled()` | none |
| OpenCode | `readings.pulled()`, which needs the server | none |

- Stored readings are missing for many sessions (30 of 113 Claude records and 9 of 31 agy records had one).
- Family comes from a configured runner with the same model (ignoring any provider prefix), else the model ID's prefix (`claude-`, `gpt-`, `gemini-`, `deepseek-`), never the CLI: agy and OpenCode run other vendors' models, and Claude Code and Codex can be pointed at other providers.
- Unknown model: assume Anthropic for Claude Code and OpenAI for Codex. A known ID matching no runner or prefix, or an unknown model in agy or OpenCode, leaves the family unknown: runners are picked to differ from each other, and the report says so.

## Effects on Fovea

- Headless reviewers fire Fovea's hooks. Claude, Codex and agy runs each created a session record, and Codex and agy records stayed `open`. Runners need a marker the hooks skip.
- Runners load the user's global instructions and hooks.

## Rerun

```sh
python3 docs/evaluations/reviewer-runners/probe.py init /tmp/probe
python3 docs/evaluations/reviewer-runners/probe.py run codex /tmp/probe
python3 docs/evaluations/reviewer-runners/probe.py run codex /tmp/probe --task attack
```

Add `--open` to drop the controls. Run it only on a repo made by `init`: it resets the repo after a write.
