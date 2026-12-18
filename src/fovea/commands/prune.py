"""`fovea worktree prune` (`wm prune`): remove worktrees and local branches whose PR provably landed.

Dry run unless `--yes`. By default only clean, unrecorded, session-free worktrees are removed. `--cleanup`
closes attached Fovea state through finish or session cleanup; `--force` removes merge-proven candidates raw
and leaves Fovea state stale."""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from fovea.adapters.worktree import git
from fovea.adapters.worktree import landing as probes
from fovea.commands import finish, runtime
from fovea.commands import landing as collect_landing
from fovea.commands import worktree_cleanup as cleanup
from fovea.commands import worktree_guard as guard
from fovea.contracts import WorktreeFacts
from fovea.lifecycle import close as close_lc
from fovea.lifecycle import landing as landing_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.record.schema import RecordError
from fovea.telemetry.events import TelemetryError

SKIP_REASONS = {
    "no-pr": "unmerged: no pull request",
    "not-merged": "unmerged: PR not merged",
    "local-commits": "unpushed: commits the PR never held",
    "not-on-base": "unmerged: merge commit not on the base",
    "squash-merged": "unproven: landing could not be verified",
    "unknown": "unproven: GitHub or the base could not be read",
}
PENDING_SKIP = "cleanup pending: run `fovea finish`"


@dataclass(frozen=True)
class Candidate:
    branch: str
    path: str = ""
    head: str = ""
    skip: str = ""
    detail: str = ""
    action: str = "remove"
    workstream_id: str = ""
    record: dict[str, Any] | None = None
    repo: str = ""
    pending: close_lc.PendingClose | None = None
    guard_items: tuple[guard.Guard, ...] = ()
    sessions: tuple[tuple[dict[str, Any], str], ...] = ()


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("prune", help="Remove worktrees and branches whose PR has landed (dry run without --yes)")
    p.add_argument("--yes", action="store_true", help="Remove what the report lists")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--cleanup", action="store_true", help="Also close recorded Fovea workstreams and sessions")
    mode.add_argument("--force", action="store_true", help="Remove merge-proven candidates despite guards; leaves records stale")
    p.add_argument("--delete-remote", action="store_true", help="Also delete each pruned branch on origin")
    p.add_argument("--dir", default=".")


def _inside(record: dict[str, object], folder: Path) -> bool:
    return guard.inside_folder(record, folder.resolve())


def _workstream_id(path: str) -> str:
    found = query.read_workstream(path)
    return str(found.record.get("id") or "") if found is not None else ""


def _active_session(path: str, check: session_lc.RunningCheck) -> bool:
    workstream_id = _workstream_id(path)
    return any(
        check(record) not in (session_lc.NOT_RUNNING, session_lc.REMOVED)
        for record in query.list_sessions()
        if _inside(record, Path(path)) or (workstream_id and record.get("workstream_id") == workstream_id)
    )


def _pending_branches(trees: tuple[WorktreeFacts, ...], root: Path | None = None) -> set[str]:
    """Branches of this repository that `fovea finish` still has to remove and log as closed."""
    here = {Path(tree.path).resolve() for tree in trees}
    found = [query.cleanup_of(entry) for entry in query.list_index(root)]
    return {str(c["branch"]) for c in found if c and Path(str(c["base_worktree"])).resolve() in here}


def _proof(worktree: Path, branch: str, path: str) -> Candidate:
    facts = collect_landing.collect(worktree, branch)
    verdict = landing_lc.verdict(facts)
    if verdict != landing_lc.READY:
        return Candidate(branch, path, facts.head, skip=SKIP_REASONS[verdict])
    detail = f"PR #{facts.pr.number} merged" if facts.pr else "merged"
    return Candidate(branch, path, facts.head, detail=detail)


def _tree_guards(
    tree: WorktreeFacts, locked: set[Path], check: session_lc.RunningCheck, host: query.HostState,
    root: Path | None,
) -> tuple[guard.Attachments, list[guard.Guard]]:
    path = Path(tree.path)
    attached = guard.inspect_attachments(path, host, check, root=root)
    changed = git.changed_paths(path)
    guards = guard.collect_guards(attached, changed=changed, locked=path.resolve() in locked)
    if _active_session(tree.path, check) and not any(item.kind == "active_session" for item in guards):
        guards.insert(0, guard.Guard("active_session", "active session", "an active session uses this worktree"))
    return attached, guards


def classify(
    tree: WorktreeFacts, base: str, locked: set[Path], check: session_lc.RunningCheck, pending: set[str],
    *, host: query.HostState | None = None, root: Path | None = None,
    cleanup_mode: bool = False, force: bool = False,
) -> Candidate:
    name = tree.branch or "(detached)"
    if tree.is_main:
        return Candidate(name, tree.path, skip="main checkout")
    if not tree.branch:
        return Candidate(name, tree.path, skip="detached HEAD")
    if tree.branch == base:
        return Candidate(name, tree.path, skip="base branch worktree")
    if tree.branch in pending:
        return Candidate(name, tree.path, skip=PENDING_SKIP)
    active_host = host or query.load_host(root)
    attached, guards = _tree_guards(tree, locked, check, active_host, root)
    if attached.pending:
        return Candidate(name, tree.path, skip=PENDING_SKIP, guard_items=tuple(guards), sessions=attached.sessions)
    if force:
        proof = _proof(Path(tree.path), tree.branch, tree.path)
        if proof.skip:
            return replace(proof, guard_items=tuple(guards))
        return replace(
            proof, action="force", workstream_id=next(iter(attached.workstream_ids), ""),
            guard_items=tuple(guards), sessions=attached.sessions,
        )
    if cleanup_mode:
        blockers = guard.cleanup_blockers(guards)
        if blockers:
            return Candidate(
                name, tree.path, skip=guard.guard_summary(blockers),
                guard_items=tuple(guards), sessions=attached.sessions,
            )
        proof = _proof(Path(tree.path), tree.branch, tree.path)
        if proof.skip:
            return replace(proof, guard_items=tuple(guards), sessions=attached.sessions)
        if attached.has_workstream:
            workstream_id = next(iter(attached.workstream_ids), "")
            return replace(
                proof, detail=f"finish {workstream_id or 'workstream'}", action="finish",
                workstream_id=workstream_id, record=attached.record, repo=workstream_lc.repo_of(Path(tree.path)),
                guard_items=tuple(guards), sessions=attached.sessions,
            )
        if attached.sessions:
            ids = ", ".join(attached.session_ids)
            return replace(
                proof, detail=f"clean up sessions: {ids}", action="remove-clean",
                guard_items=tuple(guards), sessions=attached.sessions,
            )
        return replace(proof, action="remove", guard_items=tuple(guards), sessions=attached.sessions)
    if guards:
        return Candidate(
            name, tree.path, skip=guard.guard_summary(guards),
            guard_items=tuple(guards), sessions=attached.sessions,
        )
    proof = _proof(Path(tree.path), tree.branch, tree.path)
    if proof.skip:
        return replace(proof, guard_items=tuple(guards), sessions=attached.sessions)
    return replace(proof, action="remove", guard_items=tuple(guards), sessions=attached.sessions)


def plan(
    directory: Path, *, cleanup_mode: bool = False, force: bool = False, env: LifecycleEnv | None = None
) -> list[Candidate]:
    root = env.state_root if env is not None else None
    host = query.load_host(root)
    base = git.default_branch(directory)
    trees = git.list_worktrees(directory, git_dirs=False)
    main = git.main_worktree(directory)
    repo_of_directory = workstream_lc.repo_of(main or directory)
    locked = {Path(item).resolve() for item in probes.locked_paths(main or directory)}
    check = runtime.running_check()
    pending = _pending_branches(trees, root)
    pending_closes = (
        [
            item for item in close_lc.list_pending(env=env)
            if item.repo == repo_of_directory and not Path(item.target).exists()
        ]
        if cleanup_mode and env is not None else []
    )
    pending_ids = {ws_id for item in pending_closes for ws_id in item.workstream_ids}
    pending_targets = {Path(item.target).resolve() for item in pending_closes}
    pending_branches = {item.branch for item in pending_closes if item.branch}
    found = [
        classify(
            tree, base, locked, check, pending, host=host, root=root,
            cleanup_mode=cleanup_mode, force=force,
        )
        for tree in trees
    ]
    held = {tree.branch for tree in trees}
    for branch in git.local_branches(directory):
        if branch != base and branch not in held and branch not in pending_branches:
            proof = Candidate(branch, skip=PENDING_SKIP) if branch in pending else _proof(Path(main or directory), branch, "")
            found.append(proof)
    tree_paths = {Path(tree.path).resolve() for tree in trees}
    for item in pending_closes:
        first_record = item.records[0][1] if item.records else None
        found.append(Candidate(
            item.branch, item.target, detail=f"resume cleanup for {item.target}", action="resume-close",
            workstream_id=item.workstream_ids[0] if item.workstream_ids else "", record=first_record,
            repo=item.repo, pending=item,
        ))
    for entry in host.workstreams:
        if entry.status != "gone" or entry.cleanup is not None or not entry.path:
            continue
        if entry.repo != repo_of_directory:
            continue
        entry_path = Path(entry.path).resolve()
        if entry_path in tree_paths or entry.id in pending_ids or entry_path in pending_targets:
            continue
        attached = guard.inspect_attachments(Path(entry.path), host, check, root=root)
        guards = guard.collect_guards(attached, changed=[], locked=False)
        if cleanup_mode:
            blockers = guard.cleanup_blockers(guards)
            if blockers:
                found.append(Candidate(entry.id, entry.path, skip=guard.guard_summary(blockers)))
            else:
                record, session_repo = close_lc.stale_record(
                    entry.path, entry.id, [session for session, _ in attached.sessions], root=root
                )
                if record is None:
                    record = attached.record
                repo = entry.repo or session_repo
                found.append(Candidate(
                    entry.id, entry.path, detail=f"close stale record {entry.id}", action="close-record",
                    workstream_id=entry.id, record=record, repo=repo, guard_items=tuple(guards),
                    sessions=attached.sessions,
                ))
        else:
            found.append(Candidate(
                entry.id, entry.path,
                skip=f"stale record (worktree is missing); run `fovea drop {entry.id}` or `fovea worktree prune --cleanup --yes`",
                guard_items=tuple(guards),
            ))
    return found


def _remove(directory: Path, candidate: Candidate, delete_remote: bool, *, force: bool = False) -> str:
    """Re-prove, then remove; "" on success, else why it was left."""
    main = git.main_worktree(directory)
    if candidate.path:
        again = _proof(Path(candidate.path), candidate.branch, candidate.path)
        if again.skip or again.head != candidate.head:
            return again.skip or "the branch moved since the report"
        if git.current_branch(Path(candidate.path)) != candidate.branch:
            return "the worktree's branch changed since the report"
        if not force and _active_session(candidate.path, runtime.running_check()):
            return "active session"
        if force and candidate.guard_items:
            print(f"warning: --force removes {candidate.path} without closing Fovea state:", file=sys.stderr)
            for item in candidate.guard_items:
                print(f"  {item.detail}", file=sys.stderr)
        try:
            git.remove_worktree(main, candidate.path, force=force)
        except git.GitError as exc:
            return str(exc)
        paths.clear_worktree_state(candidate.path)
    else:
        again = _proof(Path(main), candidate.branch, "")
        if again.skip or again.head != candidate.head:
            return again.skip or "the branch moved since the report"
    failure = probes.delete_branch_at(main, candidate.branch, candidate.head)
    if failure:
        return f"worktree removed; branch not deleted: {failure}"
    if delete_remote:
        remote = git.delete_remote_branch(main, candidate.branch, only_at=candidate.head)
        if remote:
            return f"branch deleted locally; remote kept: {remote}"
    return ""


def _finish_candidate(
    directory: Path, candidate: Candidate, delete_remote: bool, env: LifecycleEnv, caller_id: str
) -> str:
    stopped = cleanup.stop_sessions(candidate.sessions, caller_id=caller_id)
    if stopped:
        return f"session {stopped} could not be stopped"
    result = finish.finish_worktree(Path(candidate.path), branch=candidate.branch, env=env)
    if result.code != 0:
        return result.reason or f"finish exited {result.code}"
    if not result.removed:
        return "finish did not remove the worktree"
    links = {
        str(record.get("id", "")): str(record["workstream_id"])
        for record, _ in candidate.sessions
        if record.get("workstream_id")
    }
    remaining = [
        current for record, _ in candidate.sessions
        if (current := query.read_session(str(record.get("id", "")), env.state_root)) is not None
    ]
    tickets = workstream_lc.ticket_refs(candidate.record) if candidate.record else None
    close_lc.close_sessions(
        remaining,
        workstream_ids=[candidate.workstream_id] if candidate.workstream_id else [],
        outcome="finished",
        tickets=tickets,
        running_check=runtime.running_check(caller_id),
        caller_id=caller_id,
        links=links,
        env=env,
    )
    if delete_remote:
        remote = git.delete_remote_branch(
            git.main_worktree(directory), candidate.branch, only_at=candidate.head
        )
        if remote:
            return f"branch deleted locally; remote kept: {remote}"
    return ""


def _remove_clean(
    directory: Path, candidate: Candidate, delete_remote: bool, env: LifecycleEnv, caller_id: str
) -> str:
    stopped = cleanup.stop_sessions(candidate.sessions, caller_id=caller_id)
    if stopped:
        return f"session {stopped} could not be stopped"
    pending = close_lc.prepare_pending(
        candidate.path,
        branch=candidate.branch,
        repo=candidate.repo or workstream_lc.repo_of(Path(candidate.path)),
        sessions=[record for record, _ in candidate.sessions],
        outcome="dropped",
        env=env,
    )
    try:
        left = _remove(directory, candidate, delete_remote)
    except Exception:
        if Path(candidate.path).exists():
            close_lc.discard_pending(candidate.path, env=env)
        raise
    if candidate.path and not Path(candidate.path).exists():
        close_lc.complete_pending(
            pending,
            running_check=runtime.running_check(caller_id),
            caller_id=caller_id,
            env=env,
        )
    else:
        close_lc.discard_pending(candidate.path, env=env)
    return left


def _close_record_candidate(candidate: Candidate, env: LifecycleEnv, caller_id: str) -> str:
    stopped = cleanup.stop_sessions(candidate.sessions, caller_id=caller_id)
    if stopped:
        return f"session {stopped} could not be stopped"
    tickets = workstream_lc.ticket_refs(candidate.record) if candidate.record else None
    close_lc.close_sessions(
        [record for record, _ in candidate.sessions],
        workstream_ids=[candidate.workstream_id],
        outcome="dropped",
        tickets=tickets,
        running_check=runtime.running_check(caller_id),
        caller_id=caller_id,
        env=env,
    )
    close_lc.close_workstream(
        candidate.workstream_id,
        candidate.record,
        repo=candidate.repo,
        outcome="dropped",
        drop_reason="removed",
        pr_state="stale",
        env=env,
    )
    return ""


def _resume_close_candidate(candidate: Candidate, env: LifecycleEnv, caller_id: str) -> str:
    if candidate.pending is None:
        return "no pending cleanup to resume"
    close_lc.complete_pending(
        candidate.pending,
        running_check=runtime.running_check(caller_id),
        caller_id=caller_id,
        env=env,
    )
    return ""


def _run_candidate(
    directory: Path, candidate: Candidate, args: argparse.Namespace, env: LifecycleEnv,
    caller_id: str, caller: dict[str, Any] | None,
) -> str:
    if (
        candidate.path
        and candidate.action != "force"
        and caller is not None
        and guard.inside_folder(caller, Path(candidate.path).resolve())
    ):
        return f"the calling session {caller_id} is inside the worktree being removed; run from outside it"
    try:
        if candidate.action == "finish":
            return _finish_candidate(directory, candidate, args.delete_remote, env, caller_id)
        if candidate.action == "close-record":
            return _close_record_candidate(candidate, env, caller_id)
        if candidate.action == "resume-close":
            return _resume_close_candidate(candidate, env, caller_id)
        if candidate.action == "remove-clean":
            return _remove_clean(directory, candidate, args.delete_remote, env, caller_id)
        if candidate.action == "force":
            return _remove(directory, candidate, args.delete_remote, force=True)
        return _remove(directory, candidate, args.delete_remote)
    except (git.GitError, RecordError, TelemetryError, OSError, ValueError) as exc:
        return str(exc)


def handle(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    try:
        env = runtime.lifecycle_env(directory)
        candidates = plan(directory, cleanup_mode=args.cleanup, force=args.force, env=env)
    except git.GitError as exc:
        return runtime.fail(str(exc))
    caller_id = runtime.env_caller_session_id()
    caller = query.read_session(caller_id, env.state_root) if caller_id else None
    removable = [c for c in candidates if not c.skip]
    for c in candidates:
        where = c.path or "(no worktree)"
        label = _label(c)
        if c.skip:
            print(f"SKIP    {label}  {where}: {c.skip}")
        elif not args.yes:
            verb = "CLOSE" if c.action in ("close-record", "resume-close") else "REMOVE"
            print(f"{verb:<7} {label}  {where}  ({c.detail})")
    if not args.yes:
        print(f"dry run: {len(removable)} removable, {len(candidates) - len(removable)} kept; pass --yes to remove")
        return 0
    failed = 0
    for c in removable:
        left = _run_candidate(directory, c, args, env, caller_id, caller)
        label = _label(c)
        where = c.path or "(no worktree)"
        if left:
            failed += 1
            print(f"KEPT    {label}  {where}: {left}")
        elif c.action in ("close-record", "resume-close"):
            print(f"CLOSED  {label}  {where}")
        else:
            print(f"REMOVED {label}  {where}")
    return 1 if failed else 0


def _label(candidate: Candidate) -> str:
    if candidate.action == "close-record":
        return candidate.workstream_id
    if candidate.action == "resume-close" and candidate.workstream_id:
        return candidate.workstream_id
    return candidate.branch
