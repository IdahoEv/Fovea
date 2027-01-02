"""Display targets run an agent launch command headlessly or in a visible terminal tab."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from fovea.adapters import exec as ex
from fovea.adapters.launcher import herdr_core, tab_script
from fovea.contracts import (
    DISPLAY_CORE,
    DISPLAY_HEADLESS,
    DISPLAY_HERDR,
    DISPLAY_NONE,
    DISPLAY_TERMINAL,
    DisplayResult,
    LaunchSpec,
)

Runner = Callable[..., ex.CommandResult]
Spawner = Callable[..., Any]

# What Claude Code's built-in default becomes in a herdr terminal; never a `--launcher` choice.
CLAUDE_INTERACTIVE = "claude-interactive"


def claude_default(
    launcher: str,
    *,
    env: Mapping[str, str] | None = None,
    herdr_running: Callable[[], bool],
    window_open: Callable[[], bool],
) -> str:
    """The launcher for Claude Code when none was chosen: interactive from a herdr terminal,
    else `launcher` unchanged."""
    source = os.environ if env is None else env
    if source.get("HC_TERMINAL_ID", "").strip() and (window_open() or herdr_running()):
        return CLAUDE_INTERACTIVE
    return launcher


def target_for(
    launcher: str,
    *,
    env: Mapping[str, str] | None = None,
    platform: str = sys.platform,
    herdr_running: Callable[[], bool] = lambda: False,
    window_open: Callable[[], bool] = lambda: False,
) -> str:
    """Explicit launcher suffixes win; auto prefers herdr (a tab in an open window, else a core
    terminal), then a macOS GUI terminal."""
    if launcher == "opencode-headless":
        return DISPLAY_HEADLESS
    if launcher in ("opencode-terminal", "codex-terminal", "agy-terminal"):
        return DISPLAY_TERMINAL
    if launcher == CLAUDE_INTERACTIVE:
        return DISPLAY_HERDR if window_open() else DISPLAY_CORE
    # `claude --bg` opens no display, so no herdr probe delays it.
    window = launcher in ("codex", "agy", "opencode", "codex-herdr", "agy-herdr") and window_open()
    if launcher in ("codex-herdr", "agy-herdr"):
        return DISPLAY_CORE if not window and herdr_running() else DISPLAY_HERDR
    source = os.environ if env is None else env
    if launcher in ("codex", "agy", "opencode"):
        if window and launcher == "opencode":
            return DISPLAY_HERDR
        if not window and herdr_running():
            return DISPLAY_CORE
    if launcher in ("codex", "agy"):
        if source.get("HC_TERMINAL_ID", "").strip():
            return DISPLAY_HERDR
        # A shared daemon has no terminal ID to name, and its TERM_PROGRAM is whoever started it.
        if source.get("CODEX_THREAD_ID", "").strip() and herdr_running():
            return DISPLAY_HERDR
        if platform == "darwin" and source.get("TERM_PROGRAM") in ("Apple_Terminal", "iTerm.app"):
            return DISPLAY_TERMINAL
        return DISPLAY_HERDR if window else DISPLAY_NONE
    # The tab always opens in Terminal.app; Apple_Terminal/iTerm.app callers signal a plain
    # macOS GUI terminal, while tmux/vscode set TERM_PROGRAM too and must not auto-open a tab.
    if launcher == "opencode" and platform == "darwin" and source.get("TERM_PROGRAM") in (
        "Apple_Terminal",
        "iTerm.app",
    ):
        return DISPLAY_TERMINAL
    return DISPLAY_HEADLESS


def open(
    spec: LaunchSpec,
    argv: list[str],
    *,
    run: Runner | None = None,
    spawn: Spawner = subprocess.Popen,
    env: Mapping[str, str] | None = None,
) -> DisplayResult:
    if spec.display == DISPLAY_NONE:
        return DisplayResult(
            launched=False,
            message=f"no interactive terminal target for {spec.tool} outside herdr or Terminal.app/iTerm.app",
        )
    if spec.display not in (DISPLAY_HEADLESS, DISPLAY_TERMINAL, DISPLAY_HERDR, DISPLAY_CORE):
        return DisplayResult(launched=False, message=f"unknown display target: {spec.display!r}")
    child_env = ex.env_at(spec.worktree, env)
    if spec.display == DISPLAY_CORE:
        return _core_terminal(spec, argv, run=run, env=child_env)
    if spec.display == DISPLAY_HERDR:
        return _herdr_tab(spec, argv, run=run or herdr_core.default_run(), env=child_env)
    run = run or ex.run
    if spec.display == DISPLAY_TERMINAL:
        return _terminal_tab(spec, argv, run=run, env=child_env)
    return _headless(spec, argv, spawn=spawn, env=child_env)


def _core_terminal(
    spec: LaunchSpec, argv: list[str], *, run: Runner | None, env: dict[str, str]
) -> DisplayResult:
    resolved = shutil.which(argv[0], path=env.get("PATH")) if argv else None
    if resolved is None:
        return DisplayResult(
            launched=False, message=f"could not start a herdr terminal: {argv[0] if argv else ''} not found on PATH"
        )
    return herdr_core.open_terminal(spec, [resolved, *argv[1:]], run=run, env=env)


def _headless(spec: LaunchSpec, argv: list[str], *, spawn: Spawner, env: dict[str, str]) -> DisplayResult:
    log = Path(spec.log_path) if spec.log_path else Path(spec.worktree) / ".fovea-launch.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("ab") as out:
            proc = spawn(
                argv,
                cwd=spec.worktree,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError as exc:
        return DisplayResult(launched=False, message=str(exc))
    return DisplayResult(launched=True, pid=getattr(proc, "pid", None), message=f"log: {log}")


def _terminal_tab(
    spec: LaunchSpec,
    argv: list[str],
    *,
    run: Runner,
    env: dict[str, str],
) -> DisplayResult:
    # The new tab shell starts from its rc PATH, which can lack the caller's binary; resolve
    # argv[0] against the caller's PATH (and fail before opening a tab if it is absent there).
    resolved = shutil.which(argv[0], path=env.get("PATH")) if argv else None
    if resolved is None:
        return DisplayResult(
            launched=False, message=f"could not open Terminal tab: {argv[0] if argv else ''} not found on PATH"
        )
    # The argv (which carries untrusted kickoff text) and the cd ride in a script file run by
    # /bin/sh; only the script path is typed into the tab's login shell, whose quoting rules are
    # not POSIX sh's. A path containing ' or \ (or controls) cannot be quoted safely for every
    # login shell, so fail cleanly instead of typing it.
    script_path = tab_script.write(spec, [resolved, *argv[1:]], env)
    if script_path is None:
        return DisplayResult(launched=False, message="could not open Terminal tab: could not write the launch script")
    if any(char in str(script_path) for char in "'\\") or any(
        ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F for char in str(script_path)
    ):
        script_path.unlink(missing_ok=True)
        return DisplayResult(
            launched=False,
            message="could not open Terminal tab: launch script path contains characters a tab shell cannot quote safely",
        )
    command = _typed_safe(f"exec {shlex.quote(str(script_path))}")
    try:
        res = run(["osascript", "-e", _terminal_script(command)], cwd=spec.worktree, env=env, timeout=30)
    except (OSError, TimeoutError, subprocess.TimeoutExpired) as exc:
        script_path.unlink(missing_ok=True)
        return DisplayResult(launched=False, message=f"could not open Terminal tab: {exc}")
    if res.returncode != 0:
        script_path.unlink(missing_ok=True)
        detail = res.stderr.strip() or res.stdout.strip() or f"osascript exited {res.returncode}"
        return DisplayResult(launched=False, message=f"could not open Terminal tab: {detail}")
    return DisplayResult(launched=True, message="opened Terminal tab", artifacts=(str(script_path),))


def _herdr_tab(
    spec: LaunchSpec,
    argv: list[str],
    *,
    run: Runner,
    env: dict[str, str],
) -> DisplayResult:
    resolved = shutil.which(argv[0], path=env.get("PATH")) if argv else None
    if resolved is None:
        return DisplayResult(
            launched=False, message=f"could not open herdr tab: {argv[0] if argv else ''} not found on PATH"
        )
    script_path = tab_script.write(spec, [resolved, *argv[1:]], env, preserve_herdr=True)
    if script_path is None:
        return DisplayResult(launched=False, message="could not open herdr tab: could not write the launch script")
    cmd = ["herdr-app", "do", "tab.new", "--folder", spec.worktree, "--argv", json.dumps([str(script_path)])]
    if spec.label:
        cmd += ["--name", spec.label]
    try:
        res = run(cmd, cwd=spec.worktree, env=env, timeout=30)
    except (OSError, TimeoutError, subprocess.TimeoutExpired) as exc:
        script_path.unlink(missing_ok=True)
        return DisplayResult(launched=False, message=f"could not open herdr tab: {exc}")
    if res.returncode != 0:
        script_path.unlink(missing_ok=True)
        detail = res.stderr.strip() or res.stdout.strip() or f"herdr-app exited {res.returncode}"
        return DisplayResult(launched=False, message=f"could not open herdr tab: {detail}")
    # The script deletes itself before exec, so do not return it as a cleanup artifact.
    return DisplayResult(launched=True, message="opened herdr tab")


# The command is typed into an interactive shell, whose line editor acts on control
# characters (DEL deletes, Ctrl-U kills the line, tab completes) before the shell parser
# sees the quoting, so only newline survives; tab becomes a space.
def _typed_safe(command: str) -> str:
    return "".join(
        " " if char == "\t" else char
        for char in command
        if char in ("\t", "\n") or (ord(char) >= 0x20 and not 0x7F <= ord(char) <= 0x9F)
    )


def _quoted(command: str) -> str:
    return json.dumps(command, ensure_ascii=False)


def _terminal_script(command: str) -> str:
    quoted = _quoted(command)
    return f"""tell application "Terminal"
    activate
    if (count of windows) is 0 then
        do script {quoted}
    else
        set newTab to make new tab at end of tabs of front window
        do script {quoted} in newTab
    end if
end tell"""
