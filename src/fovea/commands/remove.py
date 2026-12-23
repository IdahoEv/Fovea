"""`fovea remove <id>`: plan and run a Triage List row's remove action."""

from __future__ import annotations

import argparse
import io
import json
import shlex
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

from fovea.adapters.worktree import git
from fovea.commands import drop as drop_cmd
from fovea.commands import finish as finish_cmd
from fovea.commands import finish_shared, runtime, snapshot
from fovea.commands import session as session_cmd
from fovea.lifecycle import close as close_lc
from fovea.lifecycle import hidden as hidden_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query
from fovea.record.schema import RecordError
from fovea.telemetry.events import TelemetryError
from fovea.ui import hidden as ui_hidden
from fovea.ui import triage
from fovea.ui.view import Row, remove_id

REFUSED = 3
MUTATING = ("dismiss", "drop", "finish", "forget")


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser(
        "remove", help="Plan or run a Triage List row's remove action: hide, dismiss, drop, finish or forget"
    )
    p.add_argument("id", help="ws-<id>, session ID, worktree path, or host:<label>")
    p.add_argument("--host", default="", help="The host whose ID starts with this")
    p.add_argument(
        "--plan", action="store_true", help="Print the choices and warnings as JSON (default without --action)"
    )
    p.add_argument("--action", default="", help="hide, unhide, dismiss, drop, finish or forget")
    p.add_argument("--confirm", default="", metavar="DIGEST", help="The digest of a drop summary you approved")
    p.add_argument("--branch", default="", help="Assert the checked-out branch is this one before finishing")
    p.add_argument("--ticket-closed", action="store_true", help="Re-run finish after closing a Shortcut ticket by hand")
    runtime.add_session_args(p)


def _matches(row: Row, ident: str) -> bool:
    if row.kind == "host":
        return ident in (f"host:{row.host}", row.host)
    if row.kind == "workstream":
        return ident == row.workstream_id
    if row.kind in ("helper", "standalone"):
        return ident == row.session_id
    if row.kind == "worktree":
        return ident in (row.path, row.name, Path(row.path).name)
    return False


def _on_host(row: Row, host: str) -> bool:
    return not host or (bool(row.host) and (host.startswith(row.host) or row.host.startswith(host)))


def _resolve(rows: list[Row], ident: str, host: str) -> Row:
    flat: list[Row] = []
    for row in rows:
        flat.append(row)
        flat.extend(row.helpers)
    found = [r for r in flat if _matches(r, ident) and _on_host(r, host)]
    if not found:
        raise LookupError(f"no row found for {ident}" + (f" on host {host}" if host else ""))
    if len(found) > 1:
        hosts = ", ".join(sorted({r.host for r in found}))
        raise LookupError(f"{ident} matches several rows on {hosts}; pass --host")
    return found[0]


def _is_main_checkout(path: str) -> bool:
    if not path or not Path(path).is_dir():
        return False
    try:
        return Path(path).resolve() == Path(git.main_worktree(path)).resolve()
    except (git.GitError, OSError):
        return False


def _actions(row: Row, *, local: bool, hidden: bool, main: bool) -> list[str]:
    if not local or row.kind == "host":
        actions = ["hide"]
    elif row.kind in ("helper", "standalone"):
        actions = ["dismiss", "hide"]
    elif row.kind == "workstream":
        if main:
            actions = ["forget", "hide"]
        elif row.done:
            if row.shortcut_tickets:
                actions = ["finish-closed", "finish", "hide"]
            else:
                actions = ["finish", "hide"]
        else:
            actions = ["hide", "drop"]
    elif row.kind == "worktree":
        actions = ["hide", "drop"]
    else:
        actions = ["hide"]
    if hidden:
        actions = ["unhide", *[a for a in actions if a != "hide"]]
    return actions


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


def _finish_problem(row: Row, env: LifecycleEnv) -> str:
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
        progress = "Finish (ticket closed)" if action == "finish-closed" else "Finish"
        choice = _choice_dict(action, progress)
        problem = _finish_problem(row, env)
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


def _plan(row: Row, *, hidden: bool, local: bool, env: LifecycleEnv, caller: str) -> dict[str, Any]:
    main = local and row.kind == "workstream" and _is_main_checkout(row.path)
    actions = _actions(row, local=local, hidden=hidden, main=main)
    choices = [_choice(row, action, env=env, caller=caller) for action in actions]
    if not local:
        for label, command in _commands(row):
            choice = _choice_dict("command", label)
            choice["runnable"] = False
            choice["summary"] = f"Nothing changes on this machine; run this on host {row.host}:"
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


def _prune_hidden(listing: snapshot.Listing, env: LifecycleEnv) -> None:
    flat = [r for row in listing.rows for r in (row, *row.helpers)]
    by_key = {ui_hidden.row_key(r): r for r in flat}
    local = triage.host_label(listing.host_id)
    for key, entry in listing.hidden.items():
        row = by_key.get(key)
        diverged = row is not None and not ui_hidden.is_hidden(row, {key: entry})
        if diverged or (row is None and ui_hidden.owner_host(entry) == local):
            hidden_lc.clear_if(key, entry, env=env)


def _dismiss(row: Row, caller: str) -> int:
    record = query.read_session(row.session_id)
    if record is None:
        return runtime.fail(f"no session record {row.session_id}")
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = session_cmd.dismiss_session(record, caller_id=caller, force=True)
    stdout, stderr = out.getvalue().rstrip(), err.getvalue().rstrip()
    if rc != 0:
        message = "\n".join(x for x in (stdout, stderr) if x)
        if message:
            print(message, file=sys.stderr)
        return rc
    if stdout:
        print(stdout)
    if stderr:
        print(stderr, file=sys.stderr)
    return 0


def _drop(row: Row, args: argparse.Namespace) -> int:
    if not args.confirm:
        return runtime.fail(
            "refusing: drop needs --confirm <digest> from `fovea remove <id> --plan`; nothing changed",
            REFUSED,
        )
    target_id = remove_id(row)
    directory = row.path if row.kind == "worktree" else args.dir
    ns = argparse.Namespace(
        id=target_id, confirm=args.confirm, unattended=False, noninteractive=True,
        session=args.session, tool=args.tool, dir=directory,
    )
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = drop_cmd.handle(ns)
    stdout, stderr = out.getvalue().rstrip(), err.getvalue().rstrip()
    if rc != 0:
        message = "\n".join(x for x in (stdout, stderr) if x)
        if message:
            print(message, file=sys.stderr)
        return rc
    if stdout:
        print(stdout)
    if stderr:
        print(stderr, file=sys.stderr)
    return 0


def _finish(row: Row, args: argparse.Namespace, *, ticket_closed: bool = False) -> int:
    env = runtime.lifecycle_env(row.path or args.dir)
    problem = _finish_problem(row, env)
    if problem:
        return runtime.fail(f"refusing to finish {row.workstream_id}: {problem}", REFUSED)
    out, err = io.StringIO(), io.StringIO()
    result = finish_cmd.finish_worktree(
        Path(row.path), branch=args.branch, ticket_closed=args.ticket_closed or ticket_closed, env=env,
        session=args.session, tool=args.tool,
        reporter=finish_shared.Reporter(out, err),
    )
    stdout, stderr = out.getvalue().rstrip(), err.getvalue().rstrip()
    if result.code != 0:
        lines = [x for x in (stdout, stderr, result.reason) if x]
        if lines:
            print("\n".join(dict.fromkeys(lines)), file=sys.stderr)
        return result.code
    if stdout:
        print(stdout)
    if stderr:
        print(stderr, file=sys.stderr)
    return 0


def _forget(row: Row, env: LifecycleEnv) -> int:
    path = Path(row.path) if row.path else None
    if path is None or not path.is_dir():
        return runtime.fail(
            f"refusing to forget {row.workstream_id}: {row.path or 'no worktree'} is missing", REFUSED
        )
    try:
        main = Path(git.main_worktree(path)).resolve()
    except (git.GitError, OSError) as exc:
        return runtime.fail(f"refusing to forget {row.workstream_id}: {exc}", REFUSED)
    if path.resolve() != main:
        return runtime.fail(
            f"refusing to forget {row.workstream_id}: only a workstream on the main checkout can be forgotten",
            REFUSED,
        )
    close_lc.forget_workstream(row.workstream_id, row.path, env=env)
    print(f"forgotten: {row.workstream_id}")
    return 0


def handle(args: argparse.Namespace) -> int:
    try:
        return _remove(args)
    except (RecordError, OSError, ValueError, git.GitError, session_lc.CallingSessionError, TelemetryError) as exc:
        return runtime.fail(str(exc))


def _remove(args: argparse.Namespace) -> int:
    listing = snapshot.build_listing(refresh=False)
    try:
        row = _resolve(listing.rows, args.id, args.host)
    except LookupError as exc:
        return runtime.fail(str(exc))
    local = row.host == triage.host_label(listing.host_id)
    hidden = ui_hidden.is_hidden(row, listing.hidden)
    if not args.action:
        env = runtime.lifecycle_env(args.dir)
        caller = str(args.session or runtime.env_caller_session_id())
        print(json.dumps(_plan(row, hidden=hidden, local=local, env=env, caller=caller)))
        return 0
    main = local and row.kind == "workstream" and _is_main_checkout(row.path)
    offered = _actions(row, local=local, hidden=hidden, main=main)
    if args.action not in offered:
        if not local and args.action in MUTATING:
            return runtime.fail(
                f"{args.id} belongs to host {row.host}; nothing remote is changed. "
                "Run the command for that host there",
                REFUSED,
            )
        return runtime.fail(f"refused: {args.action} is not offered for {args.id}", REFUSED)
    env = runtime.lifecycle_env(args.dir)
    caller = str(args.session or runtime.env_caller_session_id())
    action = args.action
    key = ui_hidden.row_key(row)
    _prune_hidden(listing, env)
    if action == "hide":
        hidden_lc.hide(key, ui_hidden.baseline(row), env=env)
        print(f"hidden: {remove_id(row)}")
        return 0
    if action == "unhide":
        removed = hidden_lc.unhide(key, env=env)
        print(f"unhidden: {remove_id(row)}" if removed else f"not hidden: {remove_id(row)}")
        return 0
    if action == "dismiss":
        rc = _dismiss(row, caller)
    elif action == "drop":
        rc = _drop(row, args)
    elif action == "finish":
        rc = _finish(row, args)
    elif action == "finish-closed":
        rc = _finish(row, args, ticket_closed=True)
    elif action == "forget":
        rc = _forget(row, env)
    else:
        return runtime.fail(f"unknown action {action}", REFUSED)
    if rc == 0:
        hidden_lc.unhide(key, env=env)
    return rc
