"""`fovea next`: hand out the current step of the workstream's declared cycle (ADR-0017)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from fovea.adapters.worktree import git
from fovea.commands import runtime, step_text
from fovea.commands.step_context import StepContext, describe_ref
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.cycle import engine, position
from fovea.record import query
from fovea.record.schema import RecordError
from fovea.settings.resolve import resolve_all


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("next", help="Print the current step of the ticket cycle, or complete one")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--done", default="", metavar="STEP", help="Mark a pending step complete")
    group.add_argument("--reset", action="store_true", help="Re-read the cycle from config and start over")
    p.add_argument("--clean", action="store_true", help="With --done: no actionable findings, leave the loop")
    p.add_argument("--significant", action="store_true", help="With --done: significant findings remain")
    runtime.add_session_args(p)


def make_step_context(
    record: dict[str, Any] | None,
    values: dict[str, Any],
    session_id: str,
    *,
    cycle_name: str = "",
) -> StepContext:
    cycle = (record or {}).get("cycle", {})
    return StepContext(
        session=session_id,
        ref=describe_ref(record),
        ticket_ids=tuple(str(t["id"]) for t in (record or {}).get("tickets", [])),
        values=values,
        cycle=cycle_name or str(cycle.get("name", "default")),
        done=tuple(cycle.get("done", ())),
        heads=dict(cycle.get("heads", {})),
        run=position.active_run(record, session_id=session_id) or {} if record else {},
    )


def _print_steps(
    record: dict[str, Any],
    values: dict[str, Any],
    session_id: str,
    *,
    manual_run_ended: bool = False,
) -> None:
    cycle = record["cycle"]
    print(f"cycle: {cycle['name']}")
    steps = position.pending(record, session_id=session_id)
    if manual_run_ended:
        nxt = ", ".join(f"{s.id}: {s.kind}" for s in steps) or "cycle complete"
        print(f"review run complete — stop here (next cycle step: {nxt})")
        return
    if not steps:
        print("cycle complete")
        return
    ctx = make_step_context(record, values, session_id)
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
        source_of = lambda name: str(values.get(f"reviews.{name}.source", name))  # noqa: E731
        manual_run_ended = False
        if args.done:
            if "cycle" not in record:
                return runtime.fail("no cycle in progress; run `fovea next` first")
            record, manual_run_ended = position.advance(
                str(worktree),
                args.done,
                env=env,
                head=git.head_sha(worktree),
                clean=args.clean,
                significant=args.significant,
                source_of=source_of,
                session_id=session_id,
            )
        elif args.reset or "cycle" not in record:
            name, steps = engine.snapshot_steps(values, ticket_count=len(record.get("tickets", [])))
            record = position.start(
                str(worktree), name, steps, env=env, reset=args.reset, source_of=source_of
            )
        else:
            record = position.sync_offsets(
                str(worktree), env=env, source_of=source_of, session_id=session_id
            )
        _print_steps(record, values, session_id, manual_run_ended=manual_run_ended)
    except (session_lc.CallingSessionError, query.UnreadableRecord, RecordError, ValueError) as exc:
        return runtime.fail(str(exc))
    return 0
