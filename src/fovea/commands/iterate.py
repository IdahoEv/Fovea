"""`fovea iterate` (`/iterate`): long-lived exploratory workstream with running log and optional queue."""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from fovea.adapters.tracker import TrackerError, Unsupported, for_provider
from fovea.adapters.worktree import git
from fovea.commands import launch, runtime, start
from fovea.commands import worktree as worktree_cmd
from fovea.commands.session_placement import decide_session_placement
from fovea.contracts import NamingContext
from fovea.install import assets
from fovea.lifecycle import session as session_lc
from fovea.record import paths
from fovea.record.files import atomic_write_text
from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import resolve
from fovea.ui import documents
from fovea.ui.names import surface_name

DEFAULT_REVIEW_CYCLE: list[dict[str, str]] = [{"review": "local"}]
DEFAULT_QUEUE_LIMIT = 100
MAX_QUEUE_LIMIT = 4000


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    iterate = subparsers.add_parser("iterate", help="Start an exploratory iterate workstream with a running log")
    iterate.add_argument("description", nargs="?", default="", help="Short or long description of the iterate goal")
    iterate.add_argument("--slug", default="", help="Explicit slug (always prefixed with iterate-)")
    iterate.add_argument("--label", action="append", default=[], help="Filter open queue issues by label")
    iterate.add_argument("--list-queue", action="store_true", help="List matching open labeled issues as JSON and exit")
    iterate.add_argument(
        "--launcher", default="", choices=launch.LAUNCHER_CHOICES,
        help="bg, opencode[-terminal|-headless], codex[-herdr|-terminal], agy[-herdr|-terminal], or none",
    )
    iterate.add_argument("--permission-mode", default="default", help="Claude launch permission mode (default: default)")
    iterate.add_argument("--force", action="store_true", help="Launch even when the memory guard blocks")
    iterate.add_argument("--relaunch", action="store_true", help="Launch even if the workstream already has a lead")
    runtime.add_session_args(iterate)


def iterate_slug(description: str, explicit: str = "") -> str:
    """Summarize text to 2-5 lowercase kebab words prefixed with ``iterate-``."""
    raw = explicit.strip() or description.strip()
    if raw.lower().startswith("iterate-"):
        raw = raw[len("iterate-") :]
    distilled = documents.slug_from_title(raw)
    if not distilled:
        words = [w[:30] for w in re.split(r"[^a-z0-9]+", raw.lower()) if w]
        distilled = " ".join(words[: documents.MAX_SLUG_WORDS])
    kebab = re.sub(r"[^a-z0-9]+", "-", distilled).strip("-") or "session"
    return f"iterate-{kebab}"


def iterate_log_path(worktree: Path, state_root: Path | None) -> Path:
    return paths.worktree_state_dir(worktree, state_root) / "iterate-log.md"


def init_iterate_log(log_path: Path, *, slug: str, description: str, state_root: Path | None) -> Path:
    if log_path.exists():
        return log_path
    heading = f"# Iterate Log: {slug}\n\n"
    goal = f"Goal: {description.strip() or slug}\n\n"
    body = "## Changes\n\n"
    atomic_write_text(log_path, heading + goal + body, root=state_root)
    return log_path


def _configured_labels(args: argparse.Namespace, ctx: SettingsContext) -> list[str]:
    if args.label:
        return [str(label).strip() for label in args.label if str(label).strip()]
    raw = resolve("iterate.labels", ctx)
    if isinstance(raw, list):
        return [str(label).strip() for label in raw if str(label).strip()]
    return []


def auto_review_config(ctx: SettingsContext) -> dict[str, Any]:
    enabled = bool(resolve("iterate.auto_review", ctx) is True)
    cycle = resolve("iterate.review_cycle", ctx)
    return {
        "enabled": enabled,
        "review_cycle": cycle if isinstance(cycle, list) and cycle else list(DEFAULT_REVIEW_CYCLE),
    }


def fetch_labeled_issues_page(
    main: Path, labels: Sequence[str], ctx: SettingsContext, *, limit: int = DEFAULT_QUEUE_LIMIT
) -> tuple[list[dict[str, Any]], bool]:
    provider = str(resolve("tracker.provider", ctx) or "github")
    tracker = for_provider(provider)
    current_limit = max(1, limit)
    while True:
        page = tracker.list_issues("open", current_limit, cwd=str(main))
        truncated = bool(page.get("truncated"))
        if not truncated or current_limit >= MAX_QUEUE_LIMIT:
            break
        current_limit = min(current_limit * 2, MAX_QUEUE_LIMIT)
    issues = page.get("issues", [])
    if not labels:
        return [item for item in issues if isinstance(item, dict)], truncated
    wanted = {label.lower() for label in labels}
    matched: list[dict[str, Any]] = []
    for item in issues:
        if not isinstance(item, dict):
            continue
        item_labels = item.get("labels", [])
        names = {
            str(lbl.get("name", lbl) if isinstance(lbl, dict) else lbl).lower()
            for lbl in item_labels
        }
        if names & wanted:
            matched.append(item)
    return matched, truncated


def fetch_labeled_issues(
    main: Path, labels: Sequence[str], ctx: SettingsContext, *, limit: int = DEFAULT_QUEUE_LIMIT
) -> list[dict[str, Any]]:
    matched, _ = fetch_labeled_issues_page(main, labels, ctx, limit=limit)
    return matched


def _render_kickoff(
    slug: str,
    description: str,
    branch: str,
    log_path: Path,
    review_cfg: dict[str, Any],
    labels: list[str],
    verify_cmd: str,
) -> str:
    template = assets.read_prompt("kickoff", "iterate.md")
    review_line = (
        f"enabled (`iterate.review_cycle`: {json.dumps(review_cfg['review_cycle'])}; invoke `/local-review-cycle`)"
        if review_cfg["enabled"]
        else "off (no commits during a pass)"
    )
    labels_line = ", ".join(labels) if labels else "none (freeform mode)"
    verify_line = verify_cmd or "none configured"
    return template.format(
        slug=slug,
        description=description.strip() or slug,
        branch=branch,
        log_path=log_path,
        auto_review=review_line,
        labels=labels_line,
        verify=verify_line,
    )


def handle(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    try:
        main = Path(git.main_worktree(directory))
        ctx = runtime.settings_for(main, worktree=directory if directory != main else None)
    except git.GitError as exc:
        return runtime.fail(str(exc))

    labels = _configured_labels(args, ctx)
    if args.list_queue:
        try:
            issues, truncated = fetch_labeled_issues_page(main, labels, ctx)
        except (Unsupported, TrackerError) as exc:
            return runtime.fail(str(exc), code=2 if isinstance(exc, Unsupported) else 1)
        print(json.dumps({"labels": labels, "issues": issues, "truncated": truncated}, ensure_ascii=False))
        return 0

    if not str(args.description).strip() and not str(args.slug).strip():
        return runtime.fail("give a description or --slug for /iterate")

    topic = " ".join(str(args.description).split())
    slug = iterate_slug(str(args.description), str(args.slug))
    naming = NamingContext(slug=slug, tags="[ITERATE]")
    branch = surface_name("branch", naming, ctx)
    wt_name = surface_name("worktree", naming, ctx)
    label = surface_name("session", naming, ctx)

    main_env = runtime.lifecycle_env(main)
    placement = decide_session_placement(args, main_env, force_launch=bool(args.launcher))
    if placement.action == "ask":
        print("placement=ask")
        print(f"reason={placement.reason}")
        return 2

    launcher = start._launcher(args, ctx)
    if placement.action == "launch":
        blocked = start.memory_guard("fovea iterate", force=args.force, launcher=launcher)
        if blocked:
            return runtime.fail(f"memory guard blocked the launch:\n{blocked}", code=start.MEM_GUARD_BLOCKED)

    try:
        worktree, seeded = worktree_cmd.create(main, branch, name=wt_name)
    except git.GitError as exc:
        return runtime.fail(str(exc))
    for line in seeded:
        print(line)

    env = runtime.lifecycle_env(worktree)
    ctx = runtime.settings_for(main, worktree=worktree)
    labels = _configured_labels(args, ctx)
    verify_cmd = str(resolve("iterate.verify", ctx) or "").strip()
    record = start.ensure_workstream(
        worktree, branch, slug, [], env, origin="iterate", from_session_id=placement.session_id
    )
    log_path = init_iterate_log(
        iterate_log_path(worktree, env.state_root),
        slug=slug,
        description=str(args.description),
        state_root=env.state_root,
    )
    review_cfg = auto_review_config(ctx)
    kickoff = paths.worktree_state_dir(worktree, env.state_root) / "fovea-kickoff-iterate.md"
    atomic_write_text(
        kickoff,
        _render_kickoff(slug, str(args.description), branch, log_path, review_cfg, labels, verify_cmd),
        root=env.state_root,
    )

    print(f"worktree={worktree}")
    print(f"branch={branch}")
    print(f"workstream={record['id']}")
    print(f"slug={slug}")
    print(f"log={log_path}")
    print(f"kickoff={kickoff}")
    print(f"auto_review={'on' if review_cfg['enabled'] else 'off'}")
    if verify_cmd:
        print(f"verify={verify_cmd}")
    print(f"placement={placement.action}")

    if labels:
        try:
            queue, truncated = fetch_labeled_issues_page(main, labels, ctx)
            print(f"queue_count={len(queue)}")
            if truncated:
                print(f"warning: iterate queue truncated at {MAX_QUEUE_LIMIT} open issues")
            if queue:
                head = queue[0]
                print(f"queue_next={head.get('number', head.get('id', ''))}")
        except (Unsupported, TrackerError) as exc:
            print(f"warning: could not fetch iterate queue: {exc}")

    existing_lead = start._has_open_lead(record["id"])
    if existing_lead and not args.relaunch:
        print(f"lead={existing_lead} (already open; pass --relaunch to start another)")
        return 0
    if placement.action == "in_place":
        session_lc.link(placement.session_id, record["id"], "lead", reason="iterate", env=env)
        session_lc.set_purpose(placement.session_id, "iterate", source="user", env=env)
        session_lc.set_goal(placement.session_id, topic, source="user", env=env)
        print(f"session={placement.session_id}")
        print("launched=in_place")
        return 0
    with start._without_guard_override():
        outcome = launch.launch_session(
            launcher=launcher,
            worktree=worktree,
            kickoff_path=kickoff,
            label=label,
            env=env,
            workstream_id=record["id"],
            role="lead",
            purpose="iterate",
            goal=topic,
            permission_mode=args.permission_mode,
        )
    start._print_launch(outcome, kickoff, worktree)
    if not outcome.result.launched:
        print(launch.shell_cd_command("manual=", worktree, "fovea takeover --here --kickoff"))
    return 0 if outcome.result.launched or outcome.result.launcher_name == "none" else 1
