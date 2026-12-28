"""`fovea remove <id>`: resolve a Triage List row and run one of its planned actions."""

from __future__ import annotations

import argparse
import io
import json
import sys
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from fovea.adapters.worktree import git
from fovea.commands import drop as drop_cmd
from fovea.commands import finish as finish_cmd
from fovea.commands import finish_shared, remove_plan, runtime, snapshot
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


def _prune_hidden(listing: snapshot.Listing, env: LifecycleEnv) -> None:
    flat = [r for row in listing.rows for r in (row, *row.helpers)]
    by_key = {ui_hidden.row_key(r): r for r in flat}
    local = triage.host_label(listing.host_id)
    for key, entry in listing.hidden.items():
        row = by_key.get(key)
        diverged = row is not None and not ui_hidden.is_hidden(row, {key: entry})
        if diverged or (row is None and ui_hidden.owner_host(entry) == local):
            hidden_lc.clear_if(key, entry, env=env)


def _captured(run: Callable[[io.StringIO, io.StringIO], int]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = run(out, err)
    return rc, out.getvalue().rstrip(), err.getvalue().rstrip()


def _relay(rc: int, stdout: str, stderr: str, extra: str = "") -> int:
    if rc != 0:
        lines = [x for x in (stdout, stderr, extra) if x]
        if lines:
            print("\n".join(dict.fromkeys(lines)), file=sys.stderr)
        return rc
    if stdout:
        print(stdout)
    if stderr:
        print(stderr, file=sys.stderr)
    return 0


def _dismiss(row: Row, caller: str) -> int:
    record = query.read_session(row.session_id)
    if record is None:
        return runtime.fail(f"no session record {row.session_id}")
    rc, stdout, stderr = _captured(
        lambda _out, _err: session_cmd.dismiss_session(record, caller_id=caller, force=True)
    )
    return _relay(rc, stdout, stderr)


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
    rc, stdout, stderr = _captured(lambda _out, _err: drop_cmd.handle(ns))
    return _relay(rc, stdout, stderr)


def _finish(row: Row, args: argparse.Namespace, *, ticket_closed: bool = False) -> int:
    env = runtime.lifecycle_env(row.path or args.dir)
    problem = remove_plan.finish_problem(row, env)
    if problem:
        return runtime.fail(f"refusing to finish {row.workstream_id}: {problem}", REFUSED)
    result: finish_shared.FinishResult | None = None

    def run(out: io.StringIO, err: io.StringIO) -> int:
        nonlocal result
        result = finish_cmd.finish_worktree(
            Path(row.path), branch=args.branch, ticket_closed=args.ticket_closed or ticket_closed, env=env,
            session=args.session, tool=args.tool, reporter=finish_shared.Reporter(out, err),
            pipeline_timeout=0.0,
        )
        return result.code

    rc, stdout, stderr = _captured(run)
    extra = result.reason if result is not None and rc != 0 else ""
    return _relay(rc, stdout, stderr, extra)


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
        print(json.dumps(remove_plan.plan(row, hidden=hidden, local=local, env=env, caller=caller)))
        return 0
    offered = remove_plan.actions(row, local=local, hidden=hidden)
    if args.action not in offered:
        if not local and args.action in remove_plan.MUTATING:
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
