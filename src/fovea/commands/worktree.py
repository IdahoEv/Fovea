"""`fovea worktree` (`wm`): create, list, locate, and remove sibling worktrees, seeding synced paths."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from fovea.adapters.worktree import git
from fovea.adapters.worktree import landing as probes
from fovea.commands import prune, runtime
from fovea.commands import worktree_cleanup as cleanup
from fovea.commands import worktree_guard as guard
from fovea.lifecycle import close as close_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.record import paths, query
from fovea.record.schema import RecordError
from fovea.settings.resolve import resolve_all
from fovea.telemetry.events import TelemetryError


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("worktree", help="Manage this repository's worktrees (also `wm`)")
    sub = p.add_subparsers(dest="worktree_cmd", required=True)
    add = sub.add_parser("add", help="Create a worktree and branch beside the main checkout")
    add.add_argument("branch")
    add.add_argument("--name", default="", help="Directory name (default: the branch name)")
    add.add_argument("--base", default="", help="Start point (default: origin/<default branch>)")
    add.add_argument("--dir", default=".")
    lst = sub.add_parser("list", help="List worktrees")
    lst.add_argument("--dir", default=".")
    path = sub.add_parser("path", help="Print the path of the worktree holding a branch")
    path.add_argument("branch")
    path.add_argument("--dir", default=".")
    rm = sub.add_parser(
        "remove", help="Remove a worktree (refuses Fovea-owned or dirty trees unless --cleanup or --force)"
    )
    rm.add_argument("target", help="Branch name or worktree path")
    mode = rm.add_mutually_exclusive_group()
    mode.add_argument("--force", action="store_true", help="Remove despite Fovea state or dirty files; leaves records stale")
    mode.add_argument("--cleanup", action="store_true", help="Remove and close the worktree's Fovea records and sessions")
    rm.add_argument("--dir", default=".")
    prune.register(sub)


def sync_rules(main: Path) -> dict[str, Any]:
    values = resolve_all(runtime.settings_for(main))
    return {k.removeprefix("worktree.sync."): v for k, v in values.items() if k.startswith("worktree.sync.")}


def seed(main: Path, worktree: Path, rules: dict[str, Any]) -> list[str]:
    """Link or copy each `worktree.sync` path that exists in the main checkout and not in the new tree."""
    done: list[str] = []
    main_resolved = main.resolve()
    for pattern, rule in rules.items():
        mode = rule if isinstance(rule, str) else ("copy" if isinstance(rule, dict) and rule.get("copy") else "link")
        if mode == "off":
            continue
        excludes = list(rule.get("exclude", [])) if isinstance(rule, dict) else []
        bare = pattern.rstrip("/")
        if not bare or Path(bare).is_absolute() or ".." in Path(bare).parts or ".git" in Path(bare).parts:
            continue
        matches = sorted(main.glob(bare)) if any(c in bare for c in "*?[") else [main / bare]
        for source in matches:
            if not source.exists():
                continue
            try:
                rel = source.relative_to(main)
            except ValueError:
                continue
            if ".." in rel.parts or ".git" in rel.parts or not source.parent.resolve().is_relative_to(main_resolved):
                continue
            target = worktree / rel
            if target.exists() or target.is_symlink():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if mode == "copy":
                if source.is_dir():
                    shutil.copytree(source, target, ignore=shutil.ignore_patterns(*excludes))
                else:
                    shutil.copy2(source, target)
            else:
                os.symlink(source, target)
            done.append(f"{mode}: {source.relative_to(main)}")
    return done


def create(directory: Path, branch: str, *, name: str = "", base: str = "") -> tuple[Path, list[str]]:
    main_str = git.main_worktree(directory)
    if not main_str:
        raise git.GitError(f"{directory} is not inside a git repository")
    main = Path(main_str)
    existing = next((w for w in git.list_worktrees(main) if w.branch == branch), None)
    if existing is not None:
        return Path(existing.path), []
    git.fetch(main)
    start_point = base or git.base_ref(main)
    # Settings read the base ref too; resolve them first so a failure can't strand a new worktree.
    rules = sync_rules(main)
    target = main.parent / (name or branch.replace("/", "-"))
    git.add_worktree(main, target, branch, start_point)
    paths.clear_worktree_state(target)
    return target, seed(main, target, rules)


def handle(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    try:
        if args.worktree_cmd == "prune":
            return prune.handle(args)
        if args.worktree_cmd == "add":
            path, seeded = create(directory, args.branch, name=args.name, base=args.base)
            for line in seeded:
                print(line)
            print(path)
            return 0
        if args.worktree_cmd == "list":
            for wt in git.list_worktrees(directory):
                print(f"{wt.path}\t{wt.branch or '(detached)'}{'\t(main)' if wt.is_main else ''}")
            return 0
        if args.worktree_cmd == "path":
            found = next((w for w in git.list_worktrees(directory) if w.branch == args.branch), None)
            if found is None:
                return runtime.fail(f"no worktree holds branch {args.branch}")
            print(found.path)
            return 0
        target = next((w for w in git.list_worktrees(directory) if args.target in (w.branch, w.path)), None)
        if target is None:
            return runtime.fail(f"no worktree for {args.target}")
        if target.is_main:
            return runtime.fail("refusing to remove the main checkout")
        return _remove(directory, Path(target.path), force=args.force, cleanup_mode=args.cleanup)
    except (close_lc.PendingSessionsError, git.GitError, RecordError, TelemetryError, OSError, ValueError) as exc:
        return runtime.fail(str(exc))


def _remove(directory: Path, path: Path, *, force: bool, cleanup_mode: bool) -> int:
    env = runtime.lifecycle_env(directory)
    host = query.load_host(env.state_root)
    attached = guard.inspect_attachments(path, host, runtime.running_check(), root=env.state_root)
    main = git.main_worktree(directory) or str(directory)
    locked = {Path(item).resolve() for item in probes.locked_paths(main)}
    changed = git.changed_paths(path)
    guards = guard.collect_guards(attached, changed=changed, locked=path.resolve() in locked)
    if force:
        if guards:
            print(f"warning: --force removes {path} without closing Fovea state:", file=sys.stderr)
            for item in guards:
                print(f"  {item.detail}", file=sys.stderr)
        git.remove_worktree(directory, path, force=True)
        if not attached.has_workstream:
            paths.clear_worktree_state(path, env.state_root)
        print(f"removed: {path}")
        return 0
    if cleanup_mode:
        stored_close = next(
            (
                entry.cleanup
                for entry in attached.entries
                if entry.cleanup is not None and entry.cleanup.get("handler") == "close"
            ),
            None,
        )
        blockers = guard.cleanup_blockers(
            [item for item in guards if not (item.kind == "pending" and stored_close is not None)]
        )
        if blockers:
            return _fail_guards(
                f"cannot clean up {path}", blockers,
                hint="fix these first, or use --force to remove it anyway and leave Fovea state stale",
            )
        caller_id = runtime.env_caller_session_id()
        caller = query.read_session(caller_id, env.state_root) if caller_id else None
        if caller is not None and guard.inside_folder(caller, path.resolve()):
            return runtime.fail(
                f"the calling session {caller_id} is inside the worktree being removed; run from outside it",
                code=3,
            )
        if not attached.has_workstream and not attached.sessions:
            git.remove_worktree(directory, path)
            paths.clear_worktree_state(path, env.state_root)
            print(f"removed: {path}")
            return 0
        stopped = cleanup.stop_sessions(attached.sessions, caller_id=caller_id)
        if stopped:
            return runtime.fail(f"cannot clean up {path}: session {stopped} could not be stopped; nothing removed", code=3)
        branch = git.current_branch(path) or ""
        head = git.head_sha(path, f"refs/heads/{branch}") if branch else git.head_sha(path, "HEAD")
        saved_branch = str(stored_close.get("branch", "")) if stored_close is not None else ""
        saved_head = str(stored_close.get("head", "")) if stored_close is not None else ""
        if stored_close is not None and branch == saved_branch and head == saved_head:
            decision = cleanup.Outcome(
                str(stored_close.get("outcome", "dropped")), str(stored_close.get("pr_state", "stale"))
            )
        elif attached.has_workstream:
            decision = cleanup.outcome_for(path, attached.record)
        else:
            decision = cleanup.Outcome("dropped")
        repo = workstream_lc.repo_of(path)
        record = attached.record
        if attached.has_workstream and not attached.workstream_ids:
            record = workstream_lc.ensure_v0(path, env=env) or record
        ids = list(attached.workstream_ids)
        if record is not None and isinstance(record.get("id"), str) and record["id"]:
            ids = list(dict.fromkeys([*ids, record["id"]]))
        session_records = [session for session, _ in attached.sessions]

        def remove_checkout() -> str:
            git.remove_worktree(directory, path)
            paths.clear_worktree_state(path, env.state_root)
            return ""

        if attached.has_workstream and ids:
            recorded_branch = str(record.get("branch") or "") if isinstance(record, dict) else ""
            pending_branch = branch or recorded_branch or head[:12] or "detached"
            pending = close_lc.PendingCleanup(
                handler="close",
                record=record if isinstance(record, dict) else {},
                repo=repo,
                base_worktree=git.main_worktree(directory) or str(directory),
                branch=pending_branch,
                head=head,
                pr_state=decision.pr_state,
                outcome=decision.outcome,
                drop_reason="removed" if decision.outcome == "dropped" else "",
                session_ids=tuple(str(session.get("id", "")) for session in session_records),
                session_links={
                    str(session.get("id", "")): str(session["workstream_id"])
                    for session in session_records if session.get("workstream_id")
                },
            )
            cleanup_state = pending.to_dict()
            marked: list[str] = []

            def prepare() -> None:
                for workstream_id in ids:
                    close_lc.mark_pending(
                        workstream_id,
                        pending,
                        repo=repo,
                        target=path,
                        create_index=query.read_index(workstream_id, env.state_root) is None,
                        env=env,
                    )
                    marked.append(workstream_id)

            def complete() -> None:
                for workstream_id in ids:
                    result = close_lc.resume_pending(
                        workstream_id,
                        cleanup_state,
                        path,
                        running_check=runtime.running_check(caller_id),
                        caller_id=caller_id,
                        env=env,
                    )
                    if result.blocked:
                        raise ValueError(result.blocked)

            def discard() -> None:
                for workstream_id in marked:
                    close_lc.discard_pending(workstream_id, env=env)

            close_lc.remove_then_complete(
                path, remove_checkout, prepare=prepare, complete=complete, discard=discard
            )
        else:
            close_lc.remove_then_complete(
                path,
                remove_checkout,
                prepare=lambda: None,
                complete=lambda: close_lc.close_sessions(
                    session_records,
                    outcome="dropped",
                    running_check=runtime.running_check(caller_id),
                    caller_id=caller_id,
                    env=env,
                ),
                discard=lambda: None,
            )
        print(f"removed: {path}")
        if attached.has_workstream and ids:
            print(f"closed: {', '.join(ids)}")
        return 0
    if guards:
        return _fail_guards(
            f"refusing to remove {path}", guards,
            hint="stop sessions or run `fovea finish`/`fovea drop`, or use --cleanup to close Fovea state or --force to remove it anyway",
        )
    git.remove_worktree(directory, path)
    paths.clear_worktree_state(path, env.state_root)
    print(f"removed: {path}")
    return 0


def _fail_guards(headline: str, guards: list[guard.Guard], *, hint: str) -> int:
    lines = [f"{headline}:"]
    lines.extend(f"  {item.detail}" for item in guards)
    lines.append(f"  {hint}")
    return runtime.fail("\n".join(lines))
