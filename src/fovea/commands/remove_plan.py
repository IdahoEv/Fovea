"""`fovea remove <id> --plan`: the choices and warnings each Triage List row offers."""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

from fovea.adapters.worktree import git
from fovea.commands import drop as drop_cmd
from fovea.commands import runtime
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query
from fovea.record.schema import RecordError
from fovea.ui import triage
from fovea.ui.view import Row, remove_id

MUTATING = ("dismiss", "drop", "finish", "finish-closed", "forget")


def main_checkout(path: str) -> bool:
    if not path or not Path(path).is_dir():
        return False
    try:
        return Path(path).resolve() == Path(git.main_worktree(path)).resolve()
    except (git.GitError, OSError):
        return False


def actions(row: Row, *, local: bool, hidden: bool) -> list[str]:
    main = local and row.kind == "workstream" and main_checkout(row.path)
    if not local or row.kind == "host":
        offered = ["hide"]
    elif row.kind in ("helper", "standalone"):
        offered = ["dismiss", "hide"]
    elif row.kind == "workstream":
        if main:
            offered = ["forget", "hide"]
        elif row.done:
            offered = ["finish-closed", "finish", "hide"] if row.shortcut_tickets else ["finish", "hide"]
        else:
            offered = ["hide", "drop"]
    elif row.kind == "worktree":
        offered = ["hide", "drop"]
    else:
        offered = ["hide"]
    if hidden:
        offered = ["unhide", *[a for a in offered if a != "hide"]]
    return offered


def _commands(row: Row) -> list[tuple[str, str]]:
    if row.kind in ("helper", "standalone") and row.session_id:
        return [("Dismiss on that host", f"fovea dismiss {shlex.quote(row.session_id)}")]
    if row.kind == "workstream":
        if row.main_checkout and row.workstream_id:
            return [(
                "Forget on that host",
                f"fovea remove {shlex.quote(row.workstream_id)} --action forget",
            )]
        if row.done and row.path:
            flag = " --ticket-closed" if row.shortcut_tickets else ""
            return [("Finish on that host", f"fovea finish --dir {shlex.quote(row.path)}{flag}")]
        if row.workstream_id:
            return [("Drop on that host", f"fovea drop {shlex.quote(row.workstream_id)}")]
    if row.kind == "worktree" and row.path:
        return [("Drop on that host", f"fovea drop {shlex.quote(row.path)}")]
    return []


def _choice_dict(action: str, label: str) -> dict[str, Any]:
    return {
        "action": action,
        "label": label,
        "default": False,
        "runnable": True,
        "summary": "",
        "warnings": [],
        "confirm": "",
        "command": "",
    }


def _dismiss_choice(row: Row) -> dict[str, Any]:
    choice = _choice_dict("dismiss", "Dismiss")
    warnings: list[str] = []
    if row.status in triage.LIVE_STATUSES:
        warnings.append(
            f"{row.session_id} is running; Fovea stops it first if it can, so it may still be running."
        )
        note = ""
    elif row.status == "unknown":
        warnings.append(f"{row.session_id} may still be running; Fovea can't confirm whether it has stopped.")
        note = ""
    else:
        note = " The session is not running."
    choice["summary"] = (
        f"Delete Fovea's record for {row.session_id}. Its folder and the agent's own session files are left alone."
        + note
    )
    choice["warnings"] = warnings
    return choice


def _drop_facts(row: Row, env: LifecycleEnv, caller: str) -> drop_cmd.Facts:
    host = query.load_host(env.state_root)
    check = runtime.running_check(caller)
    if row.kind == "workstream":
        entry = next((w for w in host.workstreams if w.id == row.workstream_id), None)
        if entry is None:
            raise ValueError(f"no workstream record for {row.workstream_id}")
        return drop_cmd.gather_facts("workstream", entry, env, check)
    if row.kind == "worktree":
        path = Path(row.path)
        if not path.is_dir():
            raise ValueError(f"worktree {row.path} is missing")
        return drop_cmd.worktree_facts(path, env, check)
    raise ValueError(f"drop is not offered for a {row.kind} row")


def finish_problem(row: Row, env: LifecycleEnv) -> str:
    path = Path(row.path) if row.path else None
    if path is None or not path.is_dir():
        return f"worktree {row.path or '(none)'} is missing"
    if runtime.worktree_of(path) is None:
        return f"{row.path} is not a git worktree"
    try:
        record = query.read_workstream(path, root=env.state_root)
    except query.UnreadableRecord as exc:
        return exc.reason
    if record is None:
        return f"no workstream record at {row.path}"
    return ""


def _choice(row: Row, action: str, *, env: LifecycleEnv, caller: str) -> dict[str, Any]:
    if action == "unhide":
        choice = _choice_dict("unhide", "Unhide")
        choice["summary"] = "Show this row again in the panel and `fovea list`."
        return choice
    if action == "hide":
        choice = _choice_dict("hide", "Hide")
        choice["summary"] = (
            "Hide this row from the panel and `fovea list` on this machine. It deletes nothing and "
            "returns on new activity, including a new [!]."
        )
        return choice
    if action == "dismiss":
        return _dismiss_choice(row)
    if action == "drop":
        choice = _choice_dict("drop", "Drop")
        try:
            facts = _drop_facts(row, env, caller)
        except (RecordError, OSError, ValueError, git.GitError) as exc:
            choice["runnable"] = False
            choice["warnings"] = [f"Drop unavailable: {exc}"]
            return choice
        choice["summary"] = drop_cmd.render(facts)
        choice["confirm"] = drop_cmd.digest(facts)
        return choice
    if action in ("finish", "finish-closed"):
        label = "Finish (ticket closed)" if action == "finish-closed" else "Finish"
        choice = _choice_dict(action, label)
        problem = finish_problem(row, env)
        if problem:
            choice["runnable"] = False
            choice["warnings"] = [f"Finish unavailable: {problem}"]
            return choice
        choice["summary"] = (
            f"Finish workstream {row.workstream_id}: close its tickets and record, pull the base, "
            "and remove its worktree and branch."
        )
        if action == "finish-closed":
            choice["warnings"] = [
                "Close its Shortcut tickets by hand first; finishing does not close them from the panel."
            ]
        return choice
    if action == "forget":
        choice = _choice_dict("forget", "Forget")
        choice["summary"] = (
            f"Forget workstream {row.workstream_id}: delete its Fovea record and index entry. "
            "Its checkout, files, branches, PRs and session records are kept; linked session records are unlinked."
        )
        choice["warnings"] = [
            "Record only: nothing in the checkout, branches or PRs is touched; linked session records are kept and unlinked."
        ]
        return choice
    choice = _choice_dict(action, action.capitalize())
    choice["runnable"] = False
    return choice


def plan(row: Row, *, hidden: bool, local: bool, env: LifecycleEnv, caller: str) -> dict[str, Any]:
    offered = actions(row, local=local, hidden=hidden)
    choices = [_choice(row, action, env=env, caller=caller) for action in offered]
    if not local:
        for label, command in _commands(row):
            choice = _choice_dict("command", label)
            choice["runnable"] = False
            choice["summary"] = f"Nothing changes on this machine; run this on host {row.host_display}:"
            choice["command"] = command
            choices.append(choice)
    default = next((choice for choice in choices if choice["runnable"]), choices[0] if choices else None)
    for choice in choices:
        choice["default"] = choice is default
    return {
        "id": remove_id(row),
        "host": row.host,
        "local": local,
        "kind": row.kind,
        "name": row.name,
        "hidden": hidden,
        "default": default["action"] if default else "",
        "choices": choices,
    }
