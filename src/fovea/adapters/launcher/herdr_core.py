"""Run an agent in a herdr-core terminal when no herdr app window is there to open a tab."""

from __future__ import annotations

import json
import re
import subprocess

from fovea.adapters import exec as ex
from fovea.adapters.launcher import herdr_layout as layout
from fovea.adapters.launcher import tab_script
from fovea.contracts import DisplayResult, LaunchSpec

_run = ex.run

PROBE_TIMEOUT = 5
RUN_TIMEOUT = 30
NAME_LIMIT = 32
SUFFIX_LENGTH = 6


def default_run() -> layout.Runner:
    """The seam every herdr call goes through, so tests can keep them off the real binaries."""
    return _run


def window_open(run: layout.Runner | None = None) -> bool:
    try:
        return (run or _run)(["herdr-app", "ls"], timeout=PROBE_TIMEOUT).returncode == 0
    except (OSError, UnicodeDecodeError, subprocess.TimeoutExpired):
        return False


def terminal_name(spec: LaunchSpec) -> str:
    """The workstream's session label in `hc`'s alphabet, made unique among live terminals."""
    suffix = spec.launch_id[:SUFFIX_LENGTH]
    stem = re.sub(r"^\s*\[[^\]]*\]", "", spec.label).lower()
    stem = re.sub(r"[^a-z0-9_]+", "-", stem).strip("-")
    stem = stem[: NAME_LIMIT - len(suffix) - 1].rstrip("-") or "fovea"
    return f"{stem}-{suffix}"


def open_terminal(
    spec: LaunchSpec, argv: list[str], *, env: dict[str, str], run: layout.Runner | None = None
) -> DisplayResult:
    run = run or _run
    # The core's environment is not the caller's, so the agent starts from the same script a tab runs.
    script = tab_script.write(spec, argv, env, preserve_herdr=True)
    if script is None:
        return DisplayResult(launched=False, message="could not start a herdr terminal: could not write the launch script")
    folder = spec.space_folders[0] if spec.space_folders else spec.worktree
    tab_id, hidden, created = layout.new_id("tb"), "", ""
    try:
        doc, _ = layout.read(run)
        space_id = layout.find_space(doc, spec.space_name, spec.space_folders)
        if not space_id:
            space_id = created = layout.new_id("sp")
    except layout.LayoutError as exc:
        space_id, hidden = "", str(exc)
    name = terminal_name(spec)
    labels = [f"fovea.workstream={spec.workstream_id}"] if spec.workstream_id else []
    if space_id:
        labels += [f"herdr.space={space_id}", f"herdr.tab={tab_id}"]
    command = ["hc", "run", "--json", "--bg", "--no-parent", "--no-notify", "--name", name, "--cwd", spec.worktree]
    for label in labels:
        command += ["--label", label]
    address, failure = _start(run, [*command, "--", str(script)], spec, env)
    if failure:
        # A call that timed out may still have started the program.
        close(name, run=run)
        script.unlink(missing_ok=True)
        return DisplayResult(launched=False, message=f"could not start a herdr terminal: {failure}")
    if space_id:
        try:
            layout.update(run, lambda d: layout.add_tab(
                d, space_id=space_id, space_name=spec.space_name, folder=folder, tab_id=tab_id,
                name=spec.label or name, terminal=address,
            ))
        except layout.LayoutError as exc:
            hidden, created = str(exc), ""
    message = f"started herdr terminal {address}; attach with: hc attach {address}"
    if hidden:
        message += f"\nnot shown in the herdr app: {hidden}"
    return DisplayResult(launched=True, message=message, terminal=address, created_space=created)


def _start(run: layout.Runner, command: list[str], spec: LaunchSpec, env: dict[str, str]) -> tuple[str, str]:
    """The new terminal's address, or why there is none."""
    try:
        res = run(command, cwd=spec.worktree, env=env, timeout=RUN_TIMEOUT)
        if res.returncode != 0:
            return "", res.stderr.strip() or res.stdout.strip() or f"hc exited {res.returncode}"
        return str(json.loads(res.stdout)["address"]), ""
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
        return "", str(exc)


def close(terminal: str, *, created_space: str = "", run: layout.Runner | None = None) -> None:
    """End and forget a terminal whose launch failed, with the tab that showed it."""
    run = run or _run
    for verb in ("kill", "rm"):
        try:
            run(["hc", verb, terminal], timeout=PROBE_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired):
            return
    try:
        doc, _ = layout.read(run)
        before = json.dumps(doc, sort_keys=True)
        layout.remove_tab(doc, terminal, created_space=created_space)
        if json.dumps(doc, sort_keys=True) != before:
            layout.update(run, lambda d: layout.remove_tab(d, terminal, created_space=created_space))
    except layout.LayoutError:
        return
