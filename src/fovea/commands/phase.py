"""`fovea phase`: stage, review, and attention transitions reported by the calling session."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from fovea.commands import runtime
from fovea.lifecycle import attention, reviews
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query
from fovea.record.schema import RecordError
from fovea.settings.resolve import resolve_all

STAGES = {"PLAN": "plan", "WIP": "wip", "REVIEW": "review"}


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("phase", help="Report a stage, review, or attention change")
    p.add_argument("stage", nargs="?", default="", help="PLAN, WIP, or REVIEW")
    p.add_argument("--plan-reviews", action="store_true", help="List the enabled reviews as planned")
    p.add_argument(
        "--review",
        nargs=2,
        metavar=("SOURCE", "ROUND"),
        help="SOURCE is L|G|H or local|github|human; ROUND is N, next, ok, - (planned), or drop",
    )
    p.add_argument("--reviewer", default="", help="Named reviewer for --review or --review-summary")
    p.add_argument("--review-summary", metavar="SOURCE", default="", help="Log a review cycle's totals")
    for count in ("fixed", "dismissed", "deferred", "findings"):
        p.add_argument(f"--{count}", type=int, default=None, help=f"With --review-summary: {count} count")
    p.add_argument("--attn", action="store_true", help="Raise [!] on the calling session")
    p.add_argument("--cause", default="question", help="Attention cause (default: question)")
    p.add_argument("--request", default="", help="With --attn (required): what is being asked")
    p.add_argument("--effort", default="", help="Estimated effort to answer")
    p.add_argument("--holds-up", default="", help="What the wait holds up")
    p.add_argument("--ok", action="store_true", help="Clear [!] on the session (or --workstream)")
    p.add_argument("--workstream", default="", help="With --ok: clear workstream alerts for this ws id")
    runtime.add_session_args(p)


def _planned_reviewers(cwd: str) -> list[tuple[str, str]]:
    values = resolve_all(runtime.settings_for(cwd))
    names = sorted({k.split(".")[1] for k in values if k.startswith("reviews.") and k.count(".") == 2})
    out: list[tuple[str, str]] = []
    for name in names:
        if values.get(f"reviews.{name}.enabled", True) is False:
            continue
        source = str(values.get(f"reviews.{name}.source", name))
        out.append((source, str(values.get(f"reviews.{name}.reviewer", ""))))
    return out


def _review_action(env: LifecycleEnv, worktree: Path, source: str, value: str, reviewer: str) -> None:
    if value == "ok":
        reviews.transition(worktree, source, "accept", env=env, reviewer=reviewer)
    elif value == "next":
        reviews.transition(worktree, source, "start", env=env, reviewer=reviewer)
    elif value == "-":
        reviews.transition(worktree, source, "reset", env=env, reviewer=reviewer)
    elif value == "drop":
        reviews.transition(worktree, source, "remove", env=env, reviewer=reviewer)
    elif value.isdigit():
        reviews.transition(worktree, source, "start", env=env, reviewer=reviewer, round_number=int(value))
    else:
        raise ValueError(f"--review round must be N, next, ok, -, or drop; got {value!r}")


def handle(args: argparse.Namespace) -> int:
    if conflict := runtime.session_tool_conflict(args):
        return runtime.fail(conflict)
    cwd = str(Path(args.dir).resolve())
    env = runtime.lifecycle_env(cwd)
    stage = STAGES.get(str(args.stage).upper(), "") if args.stage else ""
    if args.stage and not stage:
        return runtime.fail(f"unknown stage {args.stage!r}; use PLAN, WIP, or REVIEW")
    if args.attn and not args.request.strip():
        return runtime.fail("--attn needs --request: the question or approval being asked")

    updates_worktree = bool(stage or args.plan_reviews or args.review or args.review_summary)
    session_record: dict[str, Any] | None = None
    try:
        resolution = runtime.resolve_session(args, env)
    except session_lc.CallingSessionError as exc:
        if not (args.ok and args.workstream):
            return runtime.fail(str(exc))
    else:
        result = session_lc.reconcile(
            resolution.record["id"],
            env=env,
            clear_attention=not args.attn,
            preserve_ended=args.ok and not (args.attn or updates_worktree or args.workstream),
        )
        session_record = result.record
        print(f"session_id: {session_record['id']}")
        for line in result.messages:
            print(line)

    worktree = runtime.worktree_of(cwd)
    try:
        if (
            args.attn
            and args.cause == "plan-approval"
            and session_record is not None
            and not session_record.get("workstream_id")
            and worktree is not None
        ):
            try:
                has_workstream = query.read_workstream(worktree) is not None
            except query.UnreadableRecord as exc:
                return runtime.fail(f"cannot verify workstream record before plan approval: {exc}")
            if has_workstream:
                return runtime.fail(
                    f"session {session_record['id']} is unlinked; run "
                    f"`fovea takeover --here --session {session_record['id']}` before requesting plan approval"
                )
        if updates_worktree:
            if worktree is None:
                return runtime.fail(f"{cwd} is not inside a git worktree")
            if stage:
                reviews.set_stage(worktree, stage, env=env)
            if args.plan_reviews:
                reviews.plan(worktree, _planned_reviewers(cwd), env=env)
            if args.review:
                _review_action(env, worktree, args.review[0], args.review[1], args.reviewer)
            if args.review_summary:
                counts = {
                    key: value
                    for key, value in (
                        ("fixed", args.fixed),
                        ("dismissed", args.dismissed),
                        ("deferred", args.deferred),
                        ("findings_count", args.findings),
                    )
                    if value is not None
                }
                reviews.summary(worktree, args.review_summary, env=env, reviewer=args.reviewer, counts=counts)
        if args.attn:
            if session_record is None:
                return runtime.fail("--attn needs the calling session")
            entry = attention.raise_session(
                session_record["id"],
                cause=args.cause,
                request=args.request,
                effort=args.effort,
                holds_up=args.holds_up,
                env=env,
            )
            print(f"attention: {entry['wait_id']} {entry['cause']}")
        if args.ok and args.workstream:
            target = runtime.worktree_for_workstream(args.workstream)
            if target is None:
                return runtime.fail(f"no open workstream {args.workstream}")
            cleared = attention.clear_workstream(target, cleared_by="clear_alert", env=env)
            print(f"cleared {len(cleared)} workstream alert(s)")
    except (RecordError, ValueError) as exc:
        return runtime.fail(str(exc))
    return 0
