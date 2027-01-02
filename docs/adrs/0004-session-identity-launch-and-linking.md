# ADR-0004: Session identity, launch, linking, and takeover

- **Status:** Accepted (2026-12-14)
- **Milestone:** M1a
- **Map items:** §1 lifecycle rows, §4 (`/start`, `/discuss`), §5 scenario 1, B1, B2, B4
- **Sources:** [#274][i274]+[#275][i275] / PR #278 ([lifecycle][lifecycle]), [#280][i280] / PR #286, [#281][i281] / PR #287 ([UI §Identity][ui-id]), B1, B2, B4
- **Related:** [0002](0002-code-layout-and-boundaries.md), [0003](0003-records-and-state-ownership.md), [0005](0005-running-check-exit-resume-and-attention.md), [0008](0008-prompt-delivery-and-composition.md)

## Decision

A session gets a `workstream_id` and `role` only from an explicit Fovea launch or command, a user instruction, or carry-over across resume, compact, `/clear`, or fork. **A session's `cwd` never links it (B2).**

### Record creation and linking at launch (B1, B2)

`#274`'s ban on launcher record creation and `#280`'s `cwd`-linking walkthrough (steps 3–5) are superseded. `/start`, `/discuss`, and `fovea takeover` launch sessions through `fovea` (defaulting to the calling session's `tool` when `launch.launcher` is not explicitly set, replacing `opencode-local.md`'s `--no-tab`/`--launcher none` + raw Bash `opencode run`), and every generated kickoff runs `fovea prompt kickoff` as step 1:

| Launch path | What happens |
|---|---|
| Launcher knows or assigns `native_id` before spawn | The launching command (`/start`, `/discuss`, `fovea takeover`) calls `lifecycle.session.start` immediately and writes `<state-root>/sessions/<tool>-<native_id>.json` with the declared `workstream_id` (none for `/discuss`), `role` (`lead` for `/start` and `takeover`), and `purpose` (`purpose_source: "launcher"`). |
| Launcher lacks `native_id` before spawn | **Before** `adapters/launcher/<agent>.py` spawns the child process, `lifecycle.session.prepare_launch` writes `fovea-pending-launch.json` (`<state-root>/worktrees/<hash>/fovea-pending-launch.json`; `{tool, workstream_id, role, purpose, purpose_source: "launcher", created_at, launch_id?, handoff_from?, herdr?}`, 60 s TTL, E2, B9) under `with_record_lock`. `prepare_launch` **never** captures ambient `os.environ["HC_TERMINAL_ID"]` (which belongs to the launching/governor terminal, not the spawned child); `herdr: {terminal, core_id}` is populated only when a herdr launcher explicitly supplies the new terminal's address or when the spawned child's own `SessionStart` hook / `fovea prompt` captures `HC_TERMINAL_ID` + `core_id` (excluding `claude` `kind: "bg"` warm spares, which inherit stale terminal IDs). The first `SessionStart` hook (`fovea-hook`) or step-1 `fovea prompt kickoff` (or `fovea prompt <command>`) in that worktree for that `tool` within 60 s atomically consumes (reads and deletes) the file and creates the linked session record; expired files are deleted without linking. |
| Hand-started session in any directory (including a worktree) | When no pending-launch file applies, its start hook or first `fovea prompt` creates an unlinked record (`workstream_id` and `role` unset). It stays standalone until told otherwise. `fovea start --launcher none` prints `manual=cd <worktree> && fovea takeover --here --kickoff` as the single manual-start command; running it in the hand-started session links that session as lead and prints the kickoff without extending the 60 s pending-launch TTL. `fovea phase --attn --cause plan-approval` refuses an unlinked session in a workstream worktree so plan approval never precedes linking. |

### Codex and agy display targets (amended 2026-12-27)

`adapters/launcher/codex.py` (`codex --no-daemon <kickoff>`) and `adapters/launcher/agy.py` (`agy --prompt-interactive <kickoff>`) build interactive launch commands and pass them to `adapters/launcher/display.py`.

| `launch.launcher` / `--launcher` | Display target |
|---|---|
| `codex`, `agy` | Auto: with no herdr app window and `hc server status` answering, a [core terminal](#herdr-core-terminals), whether or not the caller is in herdr. Otherwise a `herdr` tab (`herdr-app do tab.new`) when `HC_TERMINAL_ID` is set or the caller is Codex (`CODEX_THREAD_ID`, as in shared daemon mode) and `hc server status` answers, else a Terminal.app tab on macOS `Apple_Terminal` / `iTerm.app`, else a `herdr` tab when the window is open, else `DISPLAY_NONE` (`launched=no` with manual instructions). |
| `codex-herdr`, `agy-herdr` | `herdr-app do tab.new` tab; a core terminal when there is no window and `hc` answers. |
| `codex-terminal`, `agy-terminal` | Explicit Terminal.app tab. |

Both herdr and Terminal.app targets run a self-deleting `/bin/sh` script that unsets `CALLER_VARS`, exports `TAB_ENV_KEYS` (including `CODEX_HOME`), changes into the worktree, and `exec`s the agent. Outside herdr, nothing requires `hc` or `herdr-app`. On a failed launch, the script is deleted and `discard_pending_launch` cleans up `fovea-pending-launch.json`. Codex launches with `--no-daemon` so hooks and tools stay inside the spawned terminal with a per-thread PID.

### Claude Code display targets

`claude` → built-in default (no `--launcher`, no `launch.launcher`) is `bg` on macOS and `none` elsewhere. In a herdr terminal (`HC_TERMINAL_ID` set) with a window open or `hc server status` answering, that default becomes an interactive `claude`, with the same `--name` and `--permission-mode` as `claude --bg`: a `herdr-app do tab.new` tab when the window is open, else a [core terminal](#herdr-core-terminals). An explicit or configured launcher is used as given, and outside herdr the default is unchanged. The session links from the pending launch through its `SessionStart` hook, as a `bg` session does.

### herdr-core terminals

A "window" is a local app that answers `herdr-app ls`. Without one, `adapters/launcher/herdr_core.py` runs the same launch script with `hc run --bg --no-parent --no-notify`, so the session outlives the launcher, and prints `hc attach <address>`. The name is the session label in `hc`'s alphabet plus part of the launch ID; `fovea.workstream` labels the workstream.

Phone apps show only what is in the core's shared `herdr-app` document; a `herdr.space` label alone is not enough. `herdr_layout.py` therefore writes the tab itself over `hc connect` (`doc.get` / `doc.set`, retried on a version conflict), in the space named `Fovea <project>`, else the space on the checkout or bare-layout project folder, else a new `Fovea <project>` space. A failed write leaves the session running and says it is not shown. The document's shape is herdr's and undocumented.

A failed launch kills and removes the terminal, drops its tab and discards the pending launch.

### OpenCode display targets

The agent adapter builds the launch command; a display target runs it. `adapters/launcher/opencode.py` chooses between the TUI and headless CLI arguments, while `adapters/launcher/display.py` owns detached execution and terminal-tab opening. The construction/display split can serve the Claude launcher and future herdr panes or tmux windows; agent-specific confirmation (currently OpenCode's session-list check) stays with the launching command in `commands/launch.py`, the one layer allowed to import both adapter domains.

| `launch.launcher` / `--launcher` | Display target |
|---|---|
| `opencode` | Auto: a herdr tab when the app window is open; else a core terminal when `hc` answers; else a Terminal.app tab when `TERM_PROGRAM` is `Apple_Terminal` or `iTerm.app`, otherwise headless. Herdr targets run the TUI and, like Terminal.app, wait for the session to appear. |
| `opencode-terminal` | Explicit tab in Terminal.app, the one macOS terminal with a stable AppleScript tab API; the tab always opens there whatever terminal called Fovea. Failure to open the tab, or a tab whose session never appears, is a failed launch. |
| `opencode-headless` | Explicit detached `opencode run`, with the launch log; this remains the CI and e2e target. |

The terminal target runs `opencode --session <fovea-chosen-id> --prompt <kickoff>` from a self-deleting `/bin/sh` script (owner-only temp file, deleted when a launch fails). The script carries `cd` and the caller's `PATH`, `HOME`, and path-valued state/config variables (`XDG_*_HOME`, `OPENCODE_CONFIG_DIR`, `FOVEA_STATE_DIR`, `CLAUDE_CONFIG_DIR`) so the tab uses the same agent roots; credential-shaped variables are never exported. Only the script path is typed into the tab's login shell. The headless target keeps `opencode run --session <id> --title <label> <kickoff>`. OpenCode v2.3.2 was verified on 2026-12-13 to create a previously unknown session ID when the TUI is opened with `--prompt`; no headless-seeding fallback is needed. Opening the TUI without `--prompt` did not create the session before input, so the prompt is part of the launch contract.

Fovea assigns `native_id` before opening the target. After a tab opens it confirms the session appears in `opencode session list` for the worktree (up to 20 s) before linking, so a tab that never starts its TUI cannot leave a half-linked record. If tab opening or confirmation fails, it discards the pending declaration, writes no session record, and prints `launched=no` plus `open=cd <worktree> && opencode --session <id>`. The launch message tells the kickoff which approval rule applies: an interactive session uses the `question` tool; a headless session raises `[!]` with `fovea phase --attn` and ends its turn.

### Calling-session ID resolution and propagation in CLI commands (E1)

| Priority | Resolution source (`fovea prompt`, `fovea phase`, etc. with no hook stdin) |
|---|---|
| 1 | Explicit `--session <id>` CLI flag (every skill's step-1 `fovea prompt <command>` passes `--session <id>` whenever `session_id` is already present in conversation context from `SessionStart` or an earlier `fovea prompt`) |
| 2 | Agent session env var (`CLAUDE_CODE_SESSION_ID`, `OPENCODE_SESSION_ID`, `ANTIGRAVITY_CONVERSATION_ID`) when present |
| 3 | `fovea-pending-launch.json` within 60 s TTL (E2, B9; for OpenCode, matched against the newest unrecorded session in `opencode session list --format json` for that `realpath`-normalized worktree) |
| 4 | For OpenCode, any session in `opencode session list --format json` for `realpath(cwd)` without an existing session record creates a new **unlinked** session record (B2); otherwise, a single `state: open` session record for `(tool, realpath(cwd))` (never falling back to `role: lead` by `cwd`); if multiple open sessions of the same tool share `cwd`, `fovea` lists them and requires `--session <id>` |

An agent started inside the other inherits its variables. When both hosts' variables are present, the caller is the nearest `claude` (or `CLAUDE_PID`) or `opencode` process ancestor; launchers strip the caller's session variables from the agent they start.

Claude's `SessionStart` hook (`additionalContext`) and `fovea prompt <command|kickoff>` both print `session_id: <tool>-<native_id>` so the agent passes `--session <id>` on all subsequent `fovea` calls.

### Transitions after start

| Event | Record effect |
|---|---|
| Resume | Reopens the existing `<tool>-<native_id>` record (`state: open`). If another session took `lead` while it was ended, its `role` is now `helper`; the resume hook or next `fovea prompt` / `fovea phase` tells the agent so (B4). |
| Compact | Updates the same record. |
| `/clear` with new ID | When matched to the prior session (via hook payload, `SessionEnd(clear)`, or same `process.pid`), marks old record `ended` (`end_reason: clear`) and creates new record with `previous_id` set to old `id`. Linked sessions carry over `workstream_id` and `purpose` (new record takes `lead`, old becomes `helper`; a `helper` stays `helper`); unlinked sessions carry over `purpose` only for `talk`, `governor` or `walkthrough`. When the old ID cannot be matched, creates an unlinked record with no purpose ([lifecycle][lifecycle]). |
| Fork | Original unchanged; fork gets a new record (`role: helper` if linked). |
| Talk promotion | `fovea promote [<tickets>] [--slug <slug>]` creates worktree, branch, and workstream record (`stage: plan`, `origin: talk` with no tickets or `origin: ticket` with tickets) and updates the existing session record in place with `workstream_id`, `role: lead`, `purpose: implement` (`purpose_source: user`), emitting `session.linked` with `reason: promoted`. No new session is launched. |
| Set purpose to `talk` or `governor` | Removes `workstream_id` and `role` (logs `session.unlinked`). An agent's guessed purpose never changes a link. |

### Talk promotion working directory

Both Claude Code and OpenCode fix a session's process `cwd` at launch and provide no portable way to retarget an existing session to a worktree created by Fovea. A promoted session therefore keeps its original process `cwd` (and its `cwd` record field stays unchanged) and works in the new worktree using absolute paths for file tools, `-C <worktree>` (or `cd <worktree> &&`) for shell commands, and `--dir <worktree> --session <id>` for `fovea` commands. Because `resolve_session` checks `--session <id>` first and `cwd` never links a session, Fovea commands target the new worktree and session accurately without launching a new session.

### Lead check and takeover (B2)

Starting a session never runs `lifecycle.lead.check` (B2). The lead check runs when a user or command asks a session to resume work in a workstream, when an unlinked session runs a workstream delivery/review command (`/local-review-cycle`, `/open-pr`, `/github-review-comments`, `/sync`, `/merge`, `/finalize`, `/land`) in a worktree with a `.workstream.json` (including a converted legacy workstream with no lead record), or when a governor checks workstreams:

| Lead state found | Session asked to resume | Governor |
|---|---|---|
| `ended` or confirmed not running ([0005](0005-running-check-exit-resume-and-attention.md)) | Takes `lead` and tells user | Launches new `lead` and tells user |
| `running` | Leaves it untouched | Leaves it untouched |
| No lead record (including converted legacy records) or `"can't tell"` | Asks: `"I can't find a lead session for this worktree. Shall I take that role?"` (unattended stops) | Asks: `"I can't find a lead session for this worktree. Shall I start a new one for you?"` |

**Takeover (`fovea takeover`):** replaces the lead on explicit request (after warning if the old lead is `running` or `"can't tell"`). It marks the old lead `state: ended`, `end_reason: replaced` and clears its earlier attention entries while keeping `role: lead` on the old record so a failed launch stays findable; launches the new session with the record, ticket, code, and old `transcript_path`; and once the new session record is created, `lifecycle.lead.assign_role` makes the new session `lead` and demotes the old record to `helper`.

**Takeover by the calling session (`fovea takeover --here`, amended 2026-12-31):** `--session` names the new, calling session, and a `--tool` that disagrees with its prefix is refused by `takeover`, `prompt` and `phase`. With neither `--session` nor a session environment variable, takeover alone looks in the worktree for the calling tool's sessions, from Fovea's records and the tool's own listing (Claude process files, `opencode session list`, Codex thread metadata, agy summaries). A session belongs to the worktree when it is the innermost one holding the session's directory. Running sessions win; otherwise `open` records and listed unrecorded sessions that can't be checked count together, except that a lone record that is also the newest listed session wins. A Codex thread that can't be checked holds no writer lock and is never a candidate. A session that is not running or was removed is never a candidate, nor is a parked Claude session or an `ended` record the tool no longer lists. If the listing cannot be read, only running sessions count. Anything but exactly one fails. A caller that is already lead changes nothing. This does not relax B2: `cwd` is read only on that explicit command and never links a session by itself.

**Handoff (`/handoff <agent>`, `fovea handoff`):** the lead passes the workstream on while it can still write a summary. It launches the new session as `helper`, with the summary and its own `transcript_path`, and keeps `lead` until that session runs `fovea prompt kickoff`, which proves its model responds. The old record then becomes `ended`/`replaced` with its alerts cleared; no session is shut down. A failed launch, or no acceptance within 3 minutes, leaves the old lead in place. Review runners, subagents, remote Claude sessions, non-leads and quota-exhausted callers are refused and pointed to takeover. The offer is void once the waiting `fovea handoff` process has exited.

## Consequences

- Two simultaneous sessions in the same worktree (e.g., a launched `lead` and an ad-hoc terminal or `helper`) never collide on `role: lead`: the ad-hoc terminal does not auto-link by `cwd`, `fovea-pending-launch.json` is consumed once by the launched session (or expires after 60 s if the launch fails), and all `cwd` comparisons normalize symlinks with `realpath` (e.g. macOS `/tmp` → `/private/tmp`).

## Deferred

- Cross-host takeover and remote session launch wait on M1b (`D5`, B9, B10).

[i274]: https://github.com/IdahoEv/dotfiles/issues/274
[i275]: https://github.com/IdahoEv/dotfiles/issues/275
[i280]: https://github.com/IdahoEv/dotfiles/issues/280
[i281]: https://github.com/IdahoEv/dotfiles/issues/281
[lifecycle]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-lifecycle.md
[ui-id]: https://github.com/IdahoEv/dotfiles/blob/a736ee7961512c83a9877c306e8294895c90701b/docs/workstream-ui.md#identity
[roadmap-m2]: ../fovea-roadmap.md#milestone-2
