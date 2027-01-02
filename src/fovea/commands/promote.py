"""`fovea promote`: convert a discussion session into implementation work in place."""

from __future__ import annotations

import argparse
from pathlib import Path

from fovea.adapters.tracker import TrackerError
from fovea.adapters.worktree import git
from fovea.commands import runtime
from fovea.commands import start as start_cmd
from fovea.commands import worktree as worktree_cmd
from fovea.contracts import NamingContext, TicketFact
from fovea.lifecycle import session as session_lc
from fovea.record import query
from fovea.record.schema import RecordError
from fovea.ui import documents
from fovea.ui.names import surface_name


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser(
        "promote", help="Promote this discussion session into a workstream in place"
    )
    p.add_argument(
        "tickets",
        nargs="?",
        default="",
        help="Optional ticket id or comma-separated chain (12,13); omit for origin: talk",
    )
    p.add_argument(
        "--slug",
        default="",
        help="Workstream slug (default: the session's topic, else the ticket's; required when neither exists)",
    )
    runtime.add_session_args(p)


def handle(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    caller_env = runtime.lifecycle_env(directory)
    try:
        resolution = runtime.resolve_session(args, caller_env)
    except (session_lc.CallingSessionError, RecordError, ValueError) as exc:
        return runtime.fail(str(exc))

    caller = resolution.record
    caller_id = str(caller["id"])
    if caller.get("workstream_id"):
        return runtime.fail(
            f"session {caller_id} is already linked to workstream {caller['workstream_id']}"
        )

    main = Path(git.main_worktree(directory))
    try:
        ctx = runtime.settings_for(main)
    except git.GitError as exc:
        return runtime.fail(str(exc))

    explicit = " ".join(str(args.slug or "").split())
    chosen = explicit or documents.slug_from_title(str(caller.get("goal", "")))
    raw_tickets = str(args.tickets or "").strip()
    tickets: list[TicketFact] = []
    provider = ""
    repo = ""
    if raw_tickets:
        origin = "ticket"
        try:
            provider, repo, tickets = start_cmd.fetch_tickets(main, raw_tickets, ctx)
        except (ValueError, TrackerError) as exc:
            return runtime.fail(str(exc))
        slug = start_cmd.ticket_slug(tickets, chosen)
        naming = NamingContext(tickets=tuple(tickets), slug=slug, provider=provider, tags="[PLAN]")
    else:
        origin = "talk"
        slug = chosen
        if not slug:
            return runtime.fail("this session has no topic; give --slug <name> when promoting without a ticket")
        naming = NamingContext(slug=slug, tags="[PLAN]")

    branch = surface_name("branch", naming, ctx)
    wt_name = surface_name("worktree", naming, ctx)
    existing_wt = next((w for w in git.list_worktrees(main) if w.branch == branch), None)
    if existing_wt is not None:
        return runtime.fail(
            f"branch {branch} already has a worktree at {existing_wt.path}; "
            "use a different --slug or /takeover instead"
        )
    try:
        worktree, seeded = worktree_cmd.create(main, branch, name=wt_name)
    except git.GitError as exc:
        return runtime.fail(str(exc))
    for line in seeded:
        print(line)

    wt_env = runtime.lifecycle_env(worktree)
    if query.read_workstream(worktree, root=wt_env.state_root) is not None:
        return runtime.fail(
            f"worktree {worktree} already has a workstream record; use /takeover instead"
        )
    record = start_cmd.ensure_workstream(
        worktree,
        branch,
        slug,
        tickets,
        wt_env,
        origin=origin,
        from_session_id=caller_id,
    )
    if tickets:
        start_cmd.mark_tickets_in_progress(main, provider, repo, tickets, branch, ctx)

    session_lc.set_purpose(caller_id, "implement", source="user", env=wt_env)
    session_lc.link(caller_id, str(record["id"]), "lead", reason="promoted", env=wt_env)

    print(f"worktree={worktree}")
    print(f"branch={branch}")
    print(f"workstream={record['id']}")
    print(f"origin={origin}")
    print(f"session_id: {caller_id}")
    print(f"role: lead (workstream {record['id']})")
    print("purpose: implement")
    print(
        f"Work in {worktree} using absolute paths and pass --dir {worktree} --session {caller_id} "
        "to fovea commands."
    )
    return 0
