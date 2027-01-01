"""`fovea review-plan`: plan a manual review command on the declared cycle (ADR-0017)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from fovea.commands import next_step, review_step_text, runtime, step_text
from fovea.commands.step_context import StepContext
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.cycle import commands as cycle_cmds
from fovea.lifecycle.cycle import engine, position
from fovea.record import query
from fovea.record.schema import RecordError
from fovea.settings.resolve import resolve_all

MODES = ("default", "quick", "slow")


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser(
        "review-plan",
        help="Print the steps for a manual review command on the declared cycle",
    )
    p.add_argument("command_name", choices=sorted(cycle_cmds.REVIEW_COMMANDS), metavar="command")
    p.add_argument("--base", default="", help="Base ref for local diffs (default: origin/<default branch>)")
    p.add_argument("--rounds", type=int, default=None, help="Explicit round count for a *-cycle command")
    p.add_argument("--mode", choices=MODES, default="default", help="Repair interaction mode")
    p.add_argument("--unattended", action="store_true", help="Ignore stop steps in the loop (/*-review-cycle only)")
    p.add_argument(
        "--narrow",
        action="store_true",
        help="Narrow local review to design/architecture and obvious correctness bugs only",
    )
    runtime.add_session_args(p)


def _enabled_for_scope(values: dict[str, Any], scope: str) -> tuple[str, ...]:
    names = sorted({k.split(".")[1] for k in values if k.startswith("reviews.") and k.count(".") == 2})
    target = "github" if scope == "comments" else scope
    found: list[str] = []
    for name in names:
        if values.get(f"reviews.{name}.enabled", True) is False:
            continue
        source = str(values.get(f"reviews.{name}.source", name))
        if target == "all" or source == target:
            found.append(name)
    return tuple(found)


def _render_segment(
    seg: cycle_cmds.PlanSegment,
    spec: cycle_cmds.CommandSpec,
    ctx: StepContext,
    *,
    mode: str,
    narrow: bool,
    base_override: str,
) -> list[str]:
    end_round = seg.start_round + seg.run_rounds - 1
    loop_id = seg.loop_id
    limit_note = (
        "1 round"
        if spec.single_round
        else f"up to {seg.run_rounds} round(s) (rounds {seg.start_round}–{end_round}; declared max_rounds={seg.declared_max_rounds})"
    )
    lines = [
        "",
        f"## {spec.name}: {', '.join(seg.reviews)} ({limit_note})",
    ]
    step_base = engine.Step(
        id=loop_id,
        kind="review",
        loop=loop_id,
        round=seg.start_round,
        max_rounds=end_round,
        defers=seg.repair["else"] == "defer",
        reviews=seg.reviews,
    )
    if spec.scope == "comments":
        lines += [
            "",
            "### 1. Collect comments",
            "",
            review_step_text.comments(step_base, ctx, base_override=base_override),
        ]
    else:
        if len(seg.reviews) > 1:
            review_steps = [
                engine.Step(
                    id=f"{loop_id}.r{seg.start_round}.{i}",
                    kind="review",
                    arg=name,
                    loop=loop_id,
                    round=seg.start_round,
                    max_rounds=end_round,
                    reviews=seg.reviews,
                )
                for i, name in enumerate(seg.reviews, start=1)
            ]
            lines += ["", review_step_text.together(review_steps, ctx, standalone=True)]
        for i, name in enumerate(seg.reviews, start=1):
            r_step = engine.Step(
                id=f"{loop_id}.r{seg.start_round}.{i}",
                kind="review",
                arg=name,
                loop=loop_id,
                round=seg.start_round,
                max_rounds=end_round,
                reviews=seg.reviews,
            )
            lines += [
                "",
                f"### 1.{i}. Review `{name}`",
                "",
                review_step_text.review(r_step, ctx, narrow=narrow, base_override=base_override),
            ]

    t_step = engine.Step(
        id=f"{loop_id}.triage",
        kind="triage",
        loop=loop_id,
        round=seg.start_round,
        max_rounds=end_round,
        defers=seg.repair["else"] == "defer",
        reviews=seg.reviews,
    )
    lines += [
        "",
        "### 2. Triage",
        "",
        review_step_text.triage(t_step, ctx, base_override=base_override, standalone=True),
    ]

    rep_step = engine.Step(
        id=f"{loop_id}.repair",
        kind="repair",
        arg=seg.repair,
        loop=loop_id,
        round=seg.start_round,
        max_rounds=end_round,
        defers=seg.repair["else"] == "defer",
        reviews=seg.reviews,
    )
    lines += [
        "",
        "### 3. Repair",
        "",
        review_step_text.repair(
            rep_step,
            ctx,
            mode=mode,
            allow_request=not spec.single_round and spec.scope != "comments",
            base_override=base_override,
            standalone=True,
        ),
    ]
    if not spec.single_round and seg.run_rounds > 1:
        lines += [
            "",
            f"Repeat steps 1–3 for rounds {seg.start_round + 1}–{end_round} until clean (no actionable findings or no code changed).",
        ]
    return lines


def _render_matching(
    plan: cycle_cmds.CommandPlan,
    pending_steps: list[engine.Step],
    ctx: StepContext,
    *,
    base_override: str,
) -> list[str]:
    ids = ", ".join(s.id for s in pending_steps)
    lines = [
        f"position: matches step {ids}",
        "",
    ]
    if plan.spec.single_round:
        lines.append(
            "This command matches the current cycle step. Advance each step below with its `fovea next --done` "
            "command until `fovea next` reports `review run complete`."
        )
    elif plan.spec.scope == "all":
        lines.append(
            "This command matches the current cycle step. Advance through the matching review loop(s) "
            "(and any intervening `open-pr` step before another review loop) with `fovea next --done` until "
            "`fovea next` reports `review run complete`."
        )
    else:
        lines.append(
            "This command matches the current cycle step. Advance through the matching review loop with "
            "`fovea next --done` until `fovea next` reports `review run complete`."
        )
    if plan.unattended:
        lines.append(
            "Unattended override active for this run: configured `stop` steps in the loop are skipped and "
            "non-auto findings are deferred."
        )
    if plan.spec.scope == "comments":
        first = pending_steps[0]
        lines += [
            "",
            "### Collect fresh unresolved PR comments first",
            "",
            review_step_text.comments(first, ctx, base_override=base_override),
        ]
        if first.kind == "repair":
            lines += [
                "",
                "### Triage collected comments before repairing",
                "",
                review_step_text.triage(first, ctx, base_override=base_override, standalone=True),
            ]
    if len(pending_steps) > 1:
        lines += ["", step_text.together(pending_steps, ctx)]
    for step in pending_steps:
        lines += ["", step_text.render(step, ctx)]

    # For `/review-round` on a multi-loop cycle, any remaining non-matching loops still run once without moving position.
    if plan.spec.scope == "all" and plan.spec.single_round:
        matched_group = pending_steps[0].group_id
        extra = [seg for seg in plan.segments if seg.loop_id != matched_group]
        if extra:
            lines += [
                "",
                "After the matching round completes, run the remaining declared review loop(s) once without calling `fovea next --done`:",
            ]
            for seg in extra:
                lines.extend(
                    _render_segment(
                        seg,
                        plan.spec,
                        ctx,
                        mode=plan.mode,
                        narrow=plan.narrow,
                        base_override=base_override,
                    )
                )
    return lines


def _render_standalone(
    plan: cycle_cmds.CommandPlan,
    ctx: StepContext,
    *,
    base_override: str,
) -> list[str]:
    current = ", ".join(f"{s.id}: {s.kind}" for s in plan.pending_steps) or "none"
    lines = [
        f"position: unchanged (current step: {current})",
        "",
        "Do **not** run `fovea next --done`: this command does not match the current cycle step, so the cycle position stays unchanged.",
    ]
    if not plan.segments:
        lines += ["", f"No enabled reviewers match `/{plan.spec.name}`."]
        return lines
    if plan.unattended:
        lines.append("Unattended override active for this run: ignore configured `stop` steps and defer non-auto findings.")
    for seg in plan.segments:
        lines.extend(
            _render_segment(
                seg,
                plan.spec,
                ctx,
                mode=plan.mode,
                narrow=plan.narrow,
                base_override=base_override,
            )
        )
    return lines


def handle(args: argparse.Namespace) -> int:
    cwd = str(Path(args.dir).resolve())
    worktree = runtime.worktree_of(cwd)
    if worktree is None:
        return runtime.fail(f"{cwd} is not inside a git worktree")
    spec = cycle_cmds.REVIEW_COMMANDS[args.command_name]
    if args.rounds is not None and args.rounds < 1:
        return runtime.fail("--rounds must be an integer >= 1")
    if args.rounds is not None and spec.single_round:
        return runtime.fail(f"--rounds is not valid for /{spec.name} (runs one round)")
    if args.unattended and not spec.supports_unattended:
        return runtime.fail(f"--unattended is only supported on /*-review-cycle commands, not /{spec.name}")
    env = runtime.lifecycle_env(cwd)
    try:
        resolution = runtime.resolve_session(args, env)
        result = session_lc.reconcile(resolution.record["id"], env=env, clear_attention=False)
        session_id = str(result.record["id"])
        read = query.read_workstream(worktree, root=env.state_root)
        record = read.record if read is not None else None
        ctx = runtime.settings_for(worktree)
        values = resolve_all(ctx)
        source_of = lambda name: str(values.get(f"reviews.{name}.source", name))  # noqa: E731
        if record is not None and "cycle" in record:
            record = position.sync_offsets(str(worktree), env=env, source_of=source_of)
            cycle_name = str(record["cycle"]["name"])
            steps = list(record["cycle"]["steps"])
            pending_steps = position.pending(record)
        else:
            ticket_count = len(record.get("tickets", [])) if record is not None else 1
            cycle_name, steps = engine.snapshot_steps(values, ticket_count=ticket_count)
            pending_steps = []
        plan = cycle_cmds.plan_command(
            spec,
            steps,
            pending=pending_steps,
            record=record,
            source_of=source_of,
            fallback_reviews=_enabled_for_scope(values, spec.scope),
            rounds_override=args.rounds,
            unattended=args.unattended,
            mode=args.mode,
            narrow=args.narrow,
        )
        if plan.matches_position and record is not None:
            run_override = cycle_cmds.build_run_override(
                plan, rounds_override=args.rounds, base_override=args.base
            )
            record = position.set_run(str(worktree), run_override, env=env)
            pending_steps = position.pending(record)
        step_ctx = next_step.make_step_context(record, values, session_id, cycle_name=cycle_name)
    except (session_lc.CallingSessionError, query.UnreadableRecord, RecordError, ValueError) as exc:
        return runtime.fail(str(exc))

    header = [
        f"session_id: {session_id}",
        *result.messages,
        f"command: /{spec.name}",
        f"cycle: {cycle_name}",
        f"mode: {plan.mode}",
    ]
    body = (
        _render_matching(plan, pending_steps, step_ctx, base_override=args.base)
        if plan.matches_position
        else _render_standalone(plan, step_ctx, base_override=args.base)
    )
    print("\n".join([*header, *body]))
    return 0
