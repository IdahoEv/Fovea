"""`fovea next`: hand out the current step of the workstream's declared cycle (ADR-0017)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from fovea.adapters.tracker import TrackerError, for_provider
from fovea.adapters.worktree import git
from fovea.commands import runtime, step_text
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.cycle import engine, position
from fovea.record import query
from fovea.record.schema import RecordError
from fovea.settings.cycles import extract_review_names
from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import resolve, resolve_all


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("next", help="Print the current step of the ticket cycle, or complete one")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--done", default="", metavar="STEP", help="Mark a pending step complete")
    group.add_argument("--reset", action="store_true", help="Re-read the cycle from config and start over")
    p.add_argument("--clean", action="store_true", help="With --done: no actionable findings, leave the loop")
    p.add_argument("--significant", action="store_true", help="With --done: significant findings remain")
    runtime.add_session_args(p)


def _cycle_name(ctx: SettingsContext, record: dict[str, Any]) -> str:
    if resolve("workflow.unattended", ctx) is True:
        return "unattended"
    return "chain" if len(record.get("tickets", [])) > 1 else "default"


def _snapshot(
    record: dict[str, Any], values: dict[str, Any], ctx: SettingsContext
) -> tuple[str, list[Any]]:
    name = _cycle_name(ctx, record)
    steps = values.get(f"cycles.{name}") or values.get("cycles.default")
    if not steps:
        raise ValueError(f"no cycles.{name} or cycles.default is configured")
    disabled = {n for n in extract_review_names(steps) if values.get(f"reviews.{n}.enabled") is False}
    steps = engine.prune(steps, disabled)
    if name == "unattended" and len(record.get("tickets", [])) < 2:
        steps = engine.drop_ticket_reviews(steps)
    return name, steps


def _ref(record: dict[str, Any]) -> str:
    tickets = record.get("tickets", [])
    if not tickets:
        return "this workstream's task"
    try:
        return str(for_provider(str(tickets[0]["provider"])).describe_refs([str(t["id"]) for t in tickets]))
    except TrackerError:
        return ", ".join(str(t["id"]) for t in tickets)


def _print_steps(record: dict[str, Any], values: dict[str, Any], session_id: str) -> None:
    cycle = record["cycle"]
    print(f"cycle: {cycle['name']}")
    steps = position.pending(record)
    if not steps:
        print("cycle complete")
        return
    ctx = step_text.StepContext(
        session=session_id,
        ref=_ref(record),
        ticket_ids=tuple(str(t["id"]) for t in record.get("tickets", [])),
        values=values,
        cycle=cycle["name"],
        done=tuple(cycle["done"]),
        heads=cycle["heads"],
    )
    if len(steps) > 1:
        print()
        print(step_text.together(steps, ctx))
    for step in steps:
        print()
        print(step_text.render(step, ctx))


def handle(args: argparse.Namespace) -> int:
    cwd = str(Path(args.dir).resolve())
    worktree = runtime.worktree_of(cwd)
    if worktree is None:
        return runtime.fail(f"{cwd} is not inside a git worktree")
    if (args.clean or args.significant) and not args.done:
        return runtime.fail("--clean and --significant need --done <step>")
    env = runtime.lifecycle_env(cwd)
    try:
        resolution = runtime.resolve_session(args, env)
        result = session_lc.reconcile(resolution.record["id"], env=env, clear_attention=bool(args.done))
        session_id = str(result.record["id"])
        print("\n".join([f"session_id: {session_id}", *result.messages]))
        read = query.read_workstream(worktree, root=env.state_root)
        if read is None:
            return runtime.fail(f"no workstream record in {worktree}")
        record = read.record
        ctx = runtime.settings_for(worktree)
        values = resolve_all(ctx)
        if args.done:
            if "cycle" not in record:
                return runtime.fail("no cycle in progress; run `fovea next` first")
            record = position.advance(
                str(worktree),
                args.done,
                env=env,
                head=git.head_sha(worktree),
                clean=args.clean,
                significant=args.significant,
            )
        elif args.reset or "cycle" not in record:
            name, steps = _snapshot(record, values, ctx)
            record = position.start(str(worktree), name, steps, env=env, reset=args.reset)
        _print_steps(record, values, session_id)
    except (session_lc.CallingSessionError, query.UnreadableRecord, RecordError, ValueError) as exc:
        return runtime.fail(str(exc))
    return 0
