"""Display targets run an agent launch command headlessly or in a visible terminal tab."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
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
    run: Runner = ex.run,
    spawn: Spawner = subprocess.Popen,
    env: Mapping[str, str] | None = None,
) -> DisplayResult:
    if spec.display not in (DISPLAY_HEADLESS, DISPLAY_TERMINAL):
        return DisplayResult(launched=False, message=f"unknown display target: {spec.display!r}")
    source = os.environ if env is None else env
    child_env = ex.env_at(spec.worktree) if env is None else {**source, "PWD": spec.worktree}
    if spec.display == DISPLAY_TERMINAL:
        return _terminal_tab(spec, argv, run=run, env=child_env)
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
) -> DisplayResult:
    # The new tab shell starts from its rc PATH, which can lack the caller's binary; resolve
    # argv[0] against the caller's PATH (and fail before opening a tab if it is absent there).
    resolved = shutil.which(argv[0], path=env.get("PATH")) if argv else None
    if resolved is None:
        return DisplayResult(
            launched=False, message=f"could not open Terminal tab: {argv[0] if argv else ''} not found on PATH"
        )
    # The argv (which carries untrusted kickoff text) rides in a script file run by /bin/sh; only
    # file paths are typed into the tab's login shell, whose quoting rules are not POSIX sh's.
    script_path = _write_tab_script(spec, [resolved, *argv[1:]])
    if script_path is None:
        return DisplayResult(launched=False, message="could not open Terminal tab: could not write the launch script")
    command = _typed_safe(f"cd {shlex.quote(spec.worktree)} && exec {shlex.quote(str(script_path))}")
    try:
        res = run(["osascript", "-e", _terminal_script(command)], cwd=spec.worktree, env=env, timeout=30)
    except (OSError, TimeoutError, subprocess.TimeoutExpired) as exc:
        return DisplayResult(launched=False, message=f"could not open Terminal tab: {exc}")
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or f"osascript exited {res.returncode}"
        return DisplayResult(launched=False, message=f"could not open Terminal tab: {detail}")
    return DisplayResult(launched=True, message="opened Terminal tab")


def _write_tab_script(spec: LaunchSpec, argv: list[str]) -> Path | None:
    directory = Path(spec.log_path).parent if spec.log_path else Path(spec.worktree)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=directory, prefix="fovea-tab-", suffix=".sh")
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(f"#!/bin/sh\nexec {shlex.join(argv)}\n")
        os.chmod(name, 0o755)
    except OSError:
        return None
    return Path(name)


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
