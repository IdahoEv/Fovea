"""`fovea review-plan`: plan a manual review command on the declared cycle (ADR-0017)."""

from __future__ import annotations

import argparse
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from fovea.commands import next_step, review_step_text, runtime, step_text
from fovea.commands.step_context import StepContext, fill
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


def _render_standalone_item(
    item: Any,
    index: int,
    seg: cycle_cmds.PlanSegment,
    spec: cycle_cmds.CommandSpec,
    ctx: StepContext,
    *,
    mode: str,
    narrow: bool,
    unattended: bool,
    base_override: str,
) -> list[str]:
    end_round = seg.start_round + seg.run_rounds - 1
    loop_id = seg.loop_id
    defers = unattended or seg.repair["else"] == "defer"
    key, value = engine.split_step(item)
    if key == "stop":
        if unattended:
            return []
        return ["", f"### {index}. Stop", "", fill("stop", session=ctx.session)]
    if key == "parallel":
        members = [
            engine.Step(
                id=f"{loop_id}.r{seg.start_round}.{index}.{i}",
                kind=engine.split_step(member)[0],
                arg=engine.split_step(member)[1],
                loop=loop_id,
                round=seg.start_round,
                max_rounds=end_round,
                defers=defers,
                reviews=seg.reviews,
            )
            for i, member in enumerate(value, start=1)
        ]
        lines = ["", review_step_text.together(members, ctx, standalone=True)]
        for i, step in enumerate(members, start=1):
            lines.extend(
                _render_standalone_leaf(
                    step, f"{index}.{i}", spec, ctx, mode=mode, narrow=narrow, unattended=unattended, base_override=base_override
                )
            )
        return lines
    step = engine.Step(
        id=f"{loop_id}.r{seg.start_round}.{index}",
        kind=key,
        arg=value,
        loop=loop_id,
        round=seg.start_round,
        max_rounds=end_round,
        defers=defers,
        reviews=seg.reviews,
    )
    return _render_standalone_leaf(
        step, str(index), spec, ctx, mode=mode, narrow=narrow, unattended=unattended, base_override=base_override
    )


def _render_standalone_leaf(
    step: engine.Step,
    label: str,
    spec: cycle_cmds.CommandSpec,
    ctx: StepContext,
    *,
    mode: str,
    narrow: bool,
    unattended: bool,
    base_override: str,
) -> list[str]:
    if step.kind == "review":
        return [
            "",
            f"### {label}. Review `{step.arg}`",
            "",
            review_step_text.review(step, ctx, narrow=narrow, base_override=base_override),
        ]
    if step.kind == "triage":
        return [
            "",
            f"### {label}. Triage",
            "",
            review_step_text.triage(step, ctx, base_override=base_override, standalone=True),
        ]
    if step.kind == "repair":
        effective_arg = (
            {"auto": step.arg["auto"], "else": "defer"} if unattended else dict(step.arg)
        )
        rep_step = engine.Step(
            id=step.id,
            kind="repair",
            arg=effective_arg,
            loop=step.loop,
            round=step.round,
            max_rounds=step.max_rounds,
            defers=step.defers,
            reviews=step.reviews,
        )
        return [
            "",
            f"### {label}. Repair",
            "",
            review_step_text.repair(
                rep_step,
                ctx,
                mode=mode,
                allow_request=not spec.single_round and spec.scope != "comments",
                base_override=base_override,
                standalone=True,
                unattended=unattended,
            ),
        ]
    if step.kind == "run":
        return ["", f"### {label}. Run", "", fill("run", command=step.arg)]
    if step.kind == "prompt":
        return ["", f"### {label}. Prompt", "", fill("prompt", prompt=step.arg)]
    return []


def _render_segment(
    seg: cycle_cmds.PlanSegment,
    spec: cycle_cmds.CommandSpec,
    ctx: StepContext,
    *,
    mode: str,
    narrow: bool,
    unattended: bool,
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
    if spec.scope == "comments":
        base_step = engine.Step(
            id=loop_id,
            kind="review",
            loop=loop_id,
            round=seg.start_round,
            max_rounds=end_round,
            defers=seg.repair["else"] == "defer",
            reviews=seg.reviews,
        )
        lines += [
            "",
            "### 1. Collect comments",
            "",
            review_step_text.comments(base_step, ctx, base_override=base_override),
            "",
            "### 2. Triage",
            "",
            review_step_text.triage(base_step, ctx, base_override=base_override, standalone=True),
            "",
            "### 3. Repair",
            "",
            review_step_text.repair(
                engine.Step(
                    id=f"{loop_id}.repair",
                    kind="repair",
                    arg=seg.repair,
                    loop=loop_id,
                    round=seg.start_round,
                    max_rounds=end_round,
                    defers=seg.repair["else"] == "defer",
                    reviews=seg.reviews,
                ),
                ctx,
                mode=mode,
                allow_request=False,
                base_override=base_override,
                standalone=True,
                unattended=unattended,
            ),
        ]
        return lines

    step_num = 0
    for item in seg.steps:
        key, _ = engine.split_step(item)
        if key == "stop" and unattended:
            continue
        step_num += 1
        lines.extend(
            _render_standalone_item(
                item,
                step_num,
                seg,
                spec,
                ctx,
                mode=mode,
                narrow=narrow,
                unattended=unattended,
                base_override=base_override,
            )
        )
    if not spec.single_round and seg.run_rounds > 1:
        lines += [
            "",
            f"Repeat steps 1–{step_num} for rounds {seg.start_round + 1}–{end_round} until clean (no actionable findings or no code changed).",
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
            review_step_text.comments(first, ctx, base_override=base_override, matching_step_id=first.id),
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
        matched_group = re.sub(r"\.t\d+\.", ".t1.", pending_steps[0].group_id)
        matched_reviews = {r for s in pending_steps for r in s.reviews}
        extra = [
            seg
            for seg in plan.segments
            if seg.loop_id != matched_group and not set(seg.reviews).issubset(matched_reviews)
        ]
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
                        unattended=plan.unattended,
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
                unattended=plan.unattended,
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
            record = position.sync_offsets(
                str(worktree), env=env, source_of=source_of, session_id=session_id
            )
            cycle_name = str(record["cycle"]["name"])
            steps = list(record["cycle"]["steps"])
            pending_steps = position.pending(record, session_id=session_id)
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
                plan,
                session_id=session_id,
                rounds_override=args.rounds,
                base_override=args.base,
            )
            record = position.set_run(str(worktree), run_override, env=env)
            pending_steps = position.pending(record, session_id=session_id)
        step_ctx = next_step.make_step_context(record, values, session_id, cycle_name=cycle_name)
        if not plan.matches_position:
            # Do not destroy or leak an active cycle run override during standalone rendering.
            step_ctx = replace(step_ctx, run={})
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
