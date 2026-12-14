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
from fovea.contracts import DISPLAY_HEADLESS, DISPLAY_TERMINAL, DisplayResult, LaunchSpec

Runner = Callable[..., ex.CommandResult]
Spawner = Callable[..., Any]


def target_for(launcher: str, *, env: Mapping[str, str] | None = None, platform: str = sys.platform) -> str:
    """Explicit launcher suffixes win; auto uses a macOS GUI terminal when the caller has one."""
    if launcher == "opencode-headless":
        return DISPLAY_HEADLESS
    if launcher == "opencode-terminal":
        return DISPLAY_TERMINAL
    source = os.environ if env is None else env
    # Only the terminals the tab scripts drive count as plain GUI terminals; tmux/vscode set
    # TERM_PROGRAM too and must not auto-open a Terminal.app tab.
    if launcher == "opencode" and platform == "darwin" and source.get("TERM_PROGRAM") in ("Apple_Terminal", "iTerm.app"):
        return DISPLAY_TERMINAL
    return DISPLAY_HEADLESS


def open(
    spec: LaunchSpec,
    argv: list[str],
    *,
    run: Runner = ex.run,
    spawn: Spawner = subprocess.Popen,
    env: Mapping[str, str] | None = None,
) -> DisplayResult:
    if spec.display not in (DISPLAY_HEADLESS, DISPLAY_TERMINAL):
        return DisplayResult(launched=False, message=f"unknown display target: {spec.display!r}")
    source = os.environ if env is None else env
    child_env = ex.env_at(spec.worktree) if env is None else {**source, "PWD": spec.worktree}
    if spec.display == DISPLAY_TERMINAL:
        return _terminal_tab(spec, argv, run=run, env=child_env, term_program=source.get("TERM_PROGRAM", ""))
    return _headless(spec, argv, spawn=spawn, env=child_env)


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
    term_program: str,
) -> DisplayResult:
    app = "iTerm" if term_program == "iTerm.app" else "Terminal"
    # The new tab shell starts from its rc PATH, which can lack the caller's binary; resolve
    # argv[0] against the caller's PATH (and fail before opening a tab if it is absent there).
    resolved = shutil.which(argv[0], path=env.get("PATH")) if argv else None
    if resolved is None:
        return DisplayResult(launched=False, message=f"could not open {app} tab: {argv[0] if argv else ''} not found on PATH")
    command = _typed_safe(f"cd {shlex.quote(spec.worktree)} && exec {shlex.join([resolved, *argv[1:]])}")
    script = _iterm_script(command) if app == "iTerm" else _terminal_script(command)
    try:
        res = run(["osascript", "-e", script], cwd=spec.worktree, env=env, timeout=30)
    except (OSError, TimeoutError, subprocess.TimeoutExpired) as exc:
        return DisplayResult(launched=False, message=f"could not open {app} tab: {exc}")
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or f"osascript exited {res.returncode}"
        return DisplayResult(launched=False, message=f"could not open {app} tab: {detail}")
    return DisplayResult(launched=True, message=f"opened {app} tab")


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
        set frontWindow to front window
        set tabCount to count of tabs of frontWindow
        tell application "System Events" to keystroke "t" using command down
        set created to false
        repeat 30 times
            if (count of tabs of frontWindow) > tabCount then
                set created to true
                exit repeat
            end if
            delay 0.1
        end repeat
        if not created then error "Terminal did not create a new tab"
        do script {quoted} in last tab of frontWindow
    end if
end tell"""


def _iterm_script(command: str) -> str:
    quoted = _quoted(command)
    return f"""tell application "iTerm"
    activate
    if (count of windows) is 0 then
        create window with default profile
        tell current session of current window to write text {quoted}
    else
        tell current window
            create tab with default profile
            tell current session to write text {quoted}
        end tell
    end if
end tell"""
