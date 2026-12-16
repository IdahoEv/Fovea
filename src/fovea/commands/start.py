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
from fovea.adapters.tracker import TrackerError
from fovea.adapters.tracker import github as gh_tracker
from fovea.adapters.worktree import git
from fovea.commands import launch, review_unattended, runtime
from fovea.commands import worktree as worktree_cmd
from fovea.contracts import NamingContext, TicketFact
from fovea.install import assets
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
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
        help="bg, opencode, opencode-terminal, opencode-headless, or none (default: the caller's tool)",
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
        help="bg, opencode, opencode-terminal, opencode-headless, or none (default: the caller's tool)",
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


def kickoff_templates() -> documents.KickoffTemplates:
    return documents.KickoffTemplates(
        session=assets.read_prompt("kickoff", "session.md"),
        sequence=assets.read_prompt("kickoff", "sequence.md"),
        chain=assets.read_prompt("kickoff", "chain.md"),
        design_gate=assets.read_prompt("kickoff", "design-gate.md"),
        unattended=assets.read_prompt("kickoff", "unattended.md"),
    )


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


def handle_start(args: argparse.Namespace) -> int:
    ids = [t.strip().removeprefix("#") for t in str(args.tickets).split(",") if t.strip()]
    if not ids:
        return runtime.fail("give a ticket id")
    directory = Path(args.dir).resolve()
    main_str = git.main_worktree(directory)
    if not main_str:
        return runtime.fail(f"{directory} is not inside a git repository")
    main = Path(main_str)
    try:
        ctx = runtime.settings_for(main)
    except git.GitError as exc:
        return runtime.fail(str(exc))
    provider = str(resolve("tracker.provider", ctx) or "github")
    if provider != "github":
        return runtime.fail(f"`fovea start` fetches GitHub issues only in M1a; tracker.provider is {provider!r}")
    repo = git.repo_slug(main)
    try:
        tickets = [gh_tracker.fetch(repo, i, cwd=str(main)) for i in ids]
    except TrackerError as exc:
        return runtime.fail(str(exc))

    slug = (
        args.slug
        or documents.slug_from_body(tickets[0].body)
        or documents.slug_from_title(tickets[0].title)
        or f"ticket {ids[0]}"
    )
    naming = NamingContext(tickets=tuple(tickets), slug=slug, provider=provider, tags="[PLAN]")
    branch = surface_name("branch", naming, ctx)
    wt_name = surface_name("worktree", naming, ctx)
    label = surface_name("session", naming, ctx)

    launcher = _launcher(args, ctx)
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
    record = _ensure_workstream(worktree, branch, slug, tickets, env)
    for ticket in tickets:
        if not gh_tracker.mark_in_progress(repo, ticket.id, branch, cwd=str(main)):
            print(f"warning: could not mark {ticket.id} in progress")

    kickoff = paths.worktree_state_dir(worktree, env.state_root) / "fovea-kickoff.md"
    kickoff.parent.mkdir(parents=True, exist_ok=True)
    ref = f"GitHub issue{'s' if len(tickets) > 1 else ''} {', '.join('#' + t.id for t in tickets)}"
    kickoff.write_text(
        documents.render_kickoff(
            kickoff_templates(),
            ref=ref,
            branch=branch,
            tickets=tickets,
            design_gate=str(resolve("workflow.design_gate", runtime.settings_for(worktree)) or ""),
            unattended=review_unattended.is_active(runtime.settings_for(worktree)),
        ),
        encoding="utf-8",
    )
    print(f"worktree={worktree}")
    print(f"branch={branch}")
    print(f"workstream={record['id']}")
    print(f"kickoff={kickoff}")
    existing_lead = _has_open_lead(record["id"])
    if existing_lead and not args.relaunch:
        print(f"lead={existing_lead} (already open; pass --relaunch to start another)")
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
    if outcome.result.launcher_name == "none":
        print("In that session, run `fovea takeover --here` to link it as the workstream lead.")
    return 0 if outcome.result.launched or outcome.result.launcher_name == "none" else 1


def _ensure_workstream(
    worktree: Path, branch: str, slug: str, tickets: list[TicketFact], env: LifecycleEnv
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
            origin="ticket",
            env=env,
            title=tickets[0].title,
        )
    except RecordError as exc:
        raise SystemExit(f"error: {exc}") from exc


def handle_discuss(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    main_str = git.main_worktree(directory)
    if not main_str:
        return runtime.fail(f"{directory} is not inside a git repository")
    main = Path(main_str)
    ctx = runtime.settings_for(main)
    naming = NamingContext(slug=args.topic.lower(), tags="[TALK]")
    label = surface_name("session", naming, ctx)
    launcher = _launcher(args, ctx)
    blocked = memory_guard("fovea discuss", force=args.force, launcher=launcher)
    if blocked:
        return runtime.fail(f"memory guard blocked the launch:\n{blocked}", code=MEM_GUARD_BLOCKED)
    env = runtime.lifecycle_env(main)
    kickoff = paths.worktree_state_dir(main, env.state_root) / f"fovea-kickoff-discuss-{surface_name('branch', naming, ctx)}.md"
    kickoff.parent.mkdir(parents=True, exist_ok=True)
    about = f"\n{args.about}\n" if args.about else ""
    kickoff.write_text(assets.read_prompt("kickoff", "discuss.md").format(topic=args.topic, about=about), encoding="utf-8")
    with _without_guard_override():
        outcome = launch.launch_session(
            launcher=launcher, worktree=main, kickoff_path=kickoff, label=label, env=env, purpose="talk",
            permission_mode="default",
        )
    print(f"dir={main}")
    print(f"kickoff={kickoff}")
    _print_launch(outcome, kickoff, main)
    return 0 if outcome.result.launched or outcome.result.launcher_name == "none" else 1
