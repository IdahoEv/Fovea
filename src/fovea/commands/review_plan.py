"""`fovea review-plan`: plan a manual review command on the declared cycle (ADR-0017)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from fovea.adapters.tracker import TrackerError, for_provider
from fovea.commands import next_step, review_step_text, runtime, step_text
from fovea.commands.step_context import StepContext
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.cycle import commands as cycle_cmds
from fovea.lifecycle.cycle import engine, position
from fovea.record import query
from fovea.record.schema import RecordError
from fovea.settings.cycles import extract_review_names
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


def _cycle_steps(record: dict[str, Any] | None, values: dict[str, Any], ctx: Any) -> tuple[str, list[Any]]:
    if record is not None and "cycle" in record:
        return str(record["cycle"]["name"]), list(record["cycle"]["steps"])
    if record is not None:
        return next_step._snapshot(record, values, ctx)
    steps = list(values.get("cycles.default") or [])
    disabled = {n for n in extract_review_names(steps) if values.get(f"reviews.{n}.enabled") is False}
    return "default", engine.prune(steps, disabled)


def _ref(record: dict[str, Any] | None) -> str:
    if not record:
        return "this branch's changes"
    tickets = record.get("tickets", [])
    if not tickets:
        return "this workstream's task"
    try:
        return str(for_provider(str(tickets[0]["provider"])).describe_refs([str(t["id"]) for t in tickets]))
    except TrackerError:
        return ", ".join(str(t["id"]) for t in tickets)


def _render_matching(
    plan: cycle_cmds.CommandPlan,
    ctx: StepContext,
    *,
    base_override: str,
) -> list[str]:
    ids = ", ".join(s.id for s in plan.pending_steps)
    lines = [
        f"position: matches step {ids}",
        "",
    ]
    if plan.spec.single_round:
        lines.append(
            "This command matches the current cycle step. Advance each step below with its `fovea next --done` "
            "command for this single round, then stop without starting another round."
        )
    elif plan.spec.scope == "all":
        lines.append(
            "This command matches the current cycle step. Advance through the matching review loop(s) "
            "(and any intervening `open-pr` step before another review loop) with `fovea next --done` until "
            "the review loops finish; stop before any later non-review step."
        )
    else:
        lines.append(
            "This command matches the current cycle step. Advance through the matching review loop with "
            "`fovea next --done` until the loop exits."
        )
    if plan.unattended:
        lines.append(
            "Unattended override active for this run: ignore configured `stop` steps in the loop and defer "
            "non-auto findings instead of asking."
        )
    if plan.mode != "default":
        lines.append(
            f"Repair mode override for this run: **{plan.mode}** (apply the {plan.mode} repair procedure below "
            "on every repair step of this run, overriding the cycle's default `repair` delegation)."
        )
        if not any(s.kind == "repair" for s in plan.pending_steps):
            sample = plan.pending_steps[0]
            lines += [
                "",
                review_step_text.repair(
                    sample,
                    ctx,
                    mode=plan.mode,
                    allow_request=not plan.spec.single_round,
                    base_override=base_override,
                ),
            ]
    if len(plan.pending_steps) > 1:
        lines += ["", review_step_text.together(list(plan.pending_steps), ctx)]
    for step in plan.pending_steps:
        lines.append("")
        if step.kind == "review":
            body = review_step_text.review(step, ctx, narrow=plan.narrow, base_override=base_override)
            lines += [
                f"## step {step.id}: {step.kind}",
                "",
                body,
                "",
                f"When done: `fovea next --done {step.id} --session {ctx.session}`",
            ]
        elif step.kind == "repair":
            body = review_step_text.repair(
                step,
                ctx,
                mode=plan.mode,
                allow_request=not plan.spec.single_round,
                base_override=base_override,
            )
            lines += [
                f"## step {step.id}: {step.kind}",
                "",
                body,
                "",
                f"When done: `fovea next --done {step.id} --session {ctx.session}`",
            ]
            if step.loop:
                lines.append(review_step_text.clean_hint(step, ctx))
                lines.append(review_step_text.cap_hint(step))
        else:
            lines.append(step_text.render(step, ctx))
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

    for idx, seg in enumerate(plan.segments, start=1):
        end_round = seg.start_round + seg.run_rounds - 1
        loop_id = f"manual-{idx}"
        limit_note = (
            "1 round"
            if plan.spec.single_round
            else f"up to {seg.run_rounds} round(s) (rounds {seg.start_round}–{end_round}; declared max_rounds={seg.declared_max_rounds})"
        )
        lines += [
            "",
            f"## {plan.spec.name}: {', '.join(seg.reviews)} ({limit_note})",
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
        if plan.spec.scope == "comments":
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
                lines += ["", review_step_text.together(review_steps, ctx)]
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
                    review_step_text.review(r_step, ctx, narrow=plan.narrow, base_override=base_override),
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
                mode=plan.mode,
                allow_request=not plan.spec.single_round and plan.spec.scope != "comments",
                base_override=base_override,
                standalone=True,
            ),
        ]
        if not plan.spec.single_round and seg.run_rounds > 1:
            lines += [
                "",
                f"Repeat steps 1–3 for rounds {seg.start_round + 1}–{end_round} until clean (no actionable findings or no code changed).",
            ]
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
        cycle_name, steps = _cycle_steps(record, values, ctx)
        pending_steps = position.pending(record) if (record is not None and "cycle" in record) else []
        step_ctx = StepContext(
            session=session_id,
            ref=_ref(record),
            ticket_ids=tuple(str(t["id"]) for t in (record or {}).get("tickets", [])),
            values=values,
            cycle=cycle_name,
            done=tuple((record or {}).get("cycle", {}).get("done", [])),
            heads=dict((record or {}).get("cycle", {}).get("heads", {})),
        )
        plan = cycle_cmds.plan_command(
            spec,
            steps,
            pending=pending_steps,
            record=record,
            source_of=step_ctx.source_of,
            fallback_reviews=_enabled_for_scope(values, spec.scope),
            rounds_override=args.rounds,
            unattended=args.unattended,
            mode=args.mode,
            narrow=args.narrow,
        )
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
        _render_matching(plan, step_ctx, base_override=args.base)
        if plan.matches_position
        else _render_standalone(plan, step_ctx, base_override=args.base)
    )
    print("\n".join([*header, *body]))
    return 0
