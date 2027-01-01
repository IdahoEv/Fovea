"""`fovea start` (`/start`, `/implement`) and `fovea discuss` (`/discuss`, `/talk`): worktree, workstream
record, kickoff, pending launch, and the agent session."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from fovea.adapters.agent import opencode
from fovea.adapters.host import memory as host_memory
from fovea.adapters.tracker import TrackerError, for_provider
from fovea.adapters.worktree import git
from fovea.commands import launch, runtime
from fovea.commands import worktree as worktree_cmd
from fovea.commands.session_placement import decide_session_placement
from fovea.contracts import NamingContext, TicketFact
from fovea.install import assets
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.record.files import atomic_write_text
from fovea.record.schema import RecordError
from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import resolve
from fovea.ui import documents
from fovea.ui.names import surface_name

MEM_GUARD_BLOCKED = host_memory.EXIT_BLOCKED


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    start = subparsers.add_parser("start", help="Start a ticket (or a comma chain) in its own worktree and session")
    start.add_argument("tickets", help="Ticket id, or a comma-separated chain (12,13)")
    start.add_argument(
        "--slug", default="",
        help="Workstream slug (default: the head ticket's Fovea Workstream Slug line, else distilled from its title)",
    )
    start.add_argument(
        "--launcher", default="", choices=launch.LAUNCHER_CHOICES,
        help="bg, opencode[-terminal|-headless], codex[-herdr|-terminal], agy[-herdr|-terminal], or none (default: the caller's tool)",
    )
    start.add_argument("--permission-mode", default="plan", help="Claude launch permission mode (default: plan)")
    start.add_argument("--force", action="store_true", help="Launch even when the memory guard blocks")
    start.add_argument("--relaunch", action="store_true", help="Launch even if the workstream already has a lead")
    runtime.add_session_args(start)

    discuss = subparsers.add_parser("discuss", help="Open a non-ticket discussion session in this repository")
    discuss.add_argument("topic")
    discuss.add_argument("about", nargs="?", default="", help="Short description")
    discuss.add_argument(
        "--launcher", default="", choices=launch.LAUNCHER_CHOICES,
        help="bg, opencode[-terminal|-headless], codex[-herdr|-terminal], agy[-herdr|-terminal], or none (default: the caller's tool)",
    )
    discuss.add_argument("--force", action="store_true")
    runtime.add_session_args(discuss)


@contextmanager
def _without_guard_override() -> Iterator[None]:
    """Prevent spawned agent sessions from inheriting a one-shot `MEM_GUARD_OVERRIDE`."""
    previous = os.environ.pop("MEM_GUARD_OVERRIDE", None)
    try:
        yield
    finally:
        if previous is not None:
            os.environ["MEM_GUARD_OVERRIDE"] = previous


def memory_guard(context: str, *, force: bool, launcher: str = "") -> str:
    """Run the native pre-launch memory guard. Returns a blocking message, or '' to proceed."""
    if launcher == "none":
        return ""
    outcome = host_memory.check(context, force=force)
    if outcome.blocked:
        return outcome.message or "memory guard blocked the launch"
    if outcome.message:
        print(outcome.message, file=sys.stderr)
    return ""


def _launcher(args: argparse.Namespace, ctx: SettingsContext) -> str:
    tool = runtime.calling_tool(args)
    return str(args.launcher or resolve("launch.launcher", replace(ctx, calling_tool=tool)))


def _has_open_lead(workstream_id: str) -> str:
    for session in query.list_sessions():
        if session.get("workstream_id") == workstream_id and session.get("role") == "lead" and session.get("state") == "open":
            return str(session["id"])
    return ""


def _print_launch(outcome: launch.LaunchOutcome, kickoff: Path, worktree: Path) -> None:
    print(f"launcher={outcome.result.launcher_name}")
    print(f"launched={'yes' if outcome.result.launched else 'no'}")
    if outcome.session_id:
        print(f"session={outcome.session_id}")
    if outcome.result.tool == opencode.TOOL and outcome.result.native_id:
        print(launch.resume_line(worktree, outcome.result.native_id))
    if outcome.result.message:
        print(outcome.result.message)
    if not outcome.result.launched:
        print(f"Start an agent in the worktree and give it {kickoff}")


def fetch_tickets(main: Path, raw: str, ctx: SettingsContext) -> tuple[str, str, list[TicketFact]]:
    ids = [t.strip().removeprefix("#") for t in raw.split(",") if t.strip()]
    if not ids:
        raise ValueError("give a ticket id")
    provider = str(resolve("tracker.provider", ctx) or "github")
    repo = git.repo_slug(main)
    try:
        tracker = for_provider(provider)
        tickets = [tracker.fetch(repo, i, cwd=str(main)) for i in ids]
    except TrackerError as exc:
        raise TrackerError(f"tracker.provider={provider}: {exc}") from exc
    return provider, repo, tickets


def ticket_slug(tickets: list[TicketFact], explicit: str = "") -> str:
    return (
        explicit
        or documents.slug_from_body(tickets[0].body)
        or documents.slug_from_title(tickets[0].title)
        or f"ticket {tickets[0].id}"
    )


def mark_tickets_in_progress(
    main: Path, provider: str, repo: str, tickets: list[TicketFact], branch: str, ctx: SettingsContext
) -> None:
    tracker = for_provider(provider)
    in_progress = str(resolve(f"tracker.{provider}.in_progress_state", ctx) or "")
    for ticket in tickets:
        try:
            tracker.mark_in_progress(repo, ticket.id, branch, state=in_progress, cwd=str(main))
        except TrackerError as exc:
            print(f"warning: could not mark {ticket.id} in progress: {exc}")


def handle_start(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    main = Path(git.main_worktree(directory))
    try:
        ctx = runtime.settings_for(main)
    except git.GitError as exc:
        return runtime.fail(str(exc))
    try:
        provider, repo, tickets = fetch_tickets(main, str(args.tickets), ctx)
    except (ValueError, TrackerError) as exc:
        return runtime.fail(str(exc))

    slug = ticket_slug(tickets, args.slug)
    naming = NamingContext(tickets=tuple(tickets), slug=slug, provider=provider, tags="[PLAN]")
    branch = surface_name("branch", naming, ctx)
    wt_name = surface_name("worktree", naming, ctx)
    label = surface_name("session", naming, ctx)

    main_env = runtime.lifecycle_env(main)
    placement = decide_session_placement(args, main_env, force_launch=bool(args.launcher))
    if placement.action == "ask":
        print("placement=ask")
        print(f"reason={placement.reason}")
        return 2
    launcher = _launcher(args, ctx)
    if placement.action == "launch":
        blocked = memory_guard("fovea start", force=args.force, launcher=launcher)
        if blocked:
            return runtime.fail(f"memory guard blocked the launch:\n{blocked}", code=MEM_GUARD_BLOCKED)
    try:
        worktree, seeded = worktree_cmd.create(main, branch, name=wt_name)
    except git.GitError as exc:
        return runtime.fail(str(exc))
    for line in seeded:
        print(line)

    env = runtime.lifecycle_env(worktree)
    record = ensure_workstream(worktree, branch, slug, tickets, env)
    mark_tickets_in_progress(main, provider, repo, tickets, branch, ctx)

    kickoff = paths.worktree_state_dir(worktree, env.state_root) / "fovea-kickoff.md"
    ref = for_provider(provider).describe_refs([t.id for t in tickets])
    atomic_write_text(
        kickoff,
        documents.render_kickoff(
            assets.read_prompt("kickoff", "session.md"), ref=ref, branch=branch, tickets=tickets
        ),
        root=env.state_root,
    )
    print(f"worktree={worktree}")
    print(f"branch={branch}")
    print(f"workstream={record['id']}")
    print(f"kickoff={kickoff}")
    print(f"placement={placement.action}")
    existing_lead = _has_open_lead(record["id"])
    if existing_lead and not args.relaunch:
        print(f"lead={existing_lead} (already open; pass --relaunch to start another)")
        return 0
    if placement.action == "in_place":
        session_lc.link(placement.session_id, record["id"], "lead", reason="start", env=env)
        session_lc.set_purpose(placement.session_id, "implement", source="user", env=env)
        print(f"session={placement.session_id}")
        print("launched=in_place")
        return 0
    with _without_guard_override():
        outcome = launch.launch_session(
            launcher=launcher,
            worktree=worktree,
            kickoff_path=kickoff,
            label=label,
            env=env,
            workstream_id=record["id"],
            role="lead",
            purpose="implement",
            permission_mode=args.permission_mode,
        )
    _print_launch(outcome, kickoff, worktree)
    if not outcome.result.launched:
        print(launch.shell_cd_command("manual=", worktree, "fovea takeover --here --kickoff"))
    return 0 if outcome.result.launched or outcome.result.launcher_name == "none" else 1


def ensure_workstream(
    worktree: Path,
    branch: str,
    slug: str,
    tickets: list[TicketFact],
    env: LifecycleEnv,
    *,
    origin: str = "ticket",
    from_session_id: str = "",
) -> dict[str, Any]:
    existing = workstream_lc.ensure_v0(worktree, env=env)
    if existing is not None:
        return existing
    entries: list[dict[str, Any]] = []
    for ticket in tickets:
        entry: dict[str, Any] = {"provider": ticket.provider, "id": ticket.id}
        if ticket.url:
            entry["url"] = ticket.url
        if ticket.title:
            entry["title"] = ticket.title
        entries.append(entry)
    try:
        return workstream_lc.create(
            worktree,
            slug=slug,
            tickets=entries,
            branch=branch,
            origin=origin,
            env=env,
            title=tickets[0].title if tickets else "",
            from_session_id=from_session_id,
        )
    except RecordError as exc:
        raise SystemExit(f"error: {exc}") from exc


def handle_discuss(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    main = Path(git.main_worktree(directory))
    ctx = runtime.settings_for(main)
    topic = " ".join(str(args.topic).split())
    naming = NamingContext(slug=topic.lower(), tags="[TALK]")
    label = surface_name("session", naming, ctx)
    env = runtime.lifecycle_env(main)
    placement = decide_session_placement(args, env, force_launch=bool(args.launcher))
    if placement.action == "ask":
        print("placement=ask")
        print(f"reason={placement.reason}")
        return 2
    launcher = _launcher(args, ctx)
    if placement.action == "launch":
        blocked = memory_guard("fovea discuss", force=args.force, launcher=launcher)
        if blocked:
            return runtime.fail(f"memory guard blocked the launch:\n{blocked}", code=MEM_GUARD_BLOCKED)
    kickoff = paths.worktree_state_dir(main, env.state_root) / f"fovea-kickoff-discuss-{surface_name('branch', naming, ctx)}.md"
    about = f"\n{args.about}\n" if args.about else ""
    atomic_write_text(
        kickoff,
        assets.read_prompt("kickoff", "discuss.md").format(topic=args.topic, about=about),
        root=env.state_root,
    )
    if placement.action == "in_place":
        session_lc.set_purpose(placement.session_id, "talk", source="user", env=env)
        session_lc.set_goal(placement.session_id, topic, source="user", env=env)
        print(f"dir={main}")
        print(f"kickoff={kickoff}")
        print(f"placement={placement.action}")
        print(f"session={placement.session_id}")
        print("launched=in_place")
        return 0
    with _without_guard_override():
        outcome = launch.launch_session(
            launcher=launcher, worktree=main, kickoff_path=kickoff, label=label, env=env, purpose="talk", goal=topic,
            permission_mode="default",
        )
    print(f"dir={main}")
    print(f"kickoff={kickoff}")
    _print_launch(outcome, kickoff, main)
    return 0 if outcome.result.launched or outcome.result.launcher_name == "none" else 1
