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
from fovea.lifecycle import drop as drop_lc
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
    cleanup_state: dict[str, Any] | None = None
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


def _pending_branches(trees: tuple[WorktreeFacts, ...], root: Path | None = None) -> set[str]:
    """Branches of this repository that `fovea finish` still has to remove and log as closed."""
    here = {Path(tree.path).resolve() for tree in trees}
    found = [
        cleanup for entry in query.list_index(root)
        for cleanup in (query.cleanup_of(entry),)
        if cleanup and not cleanup.get("unrecorded")
    ]
    return {str(c["branch"]) for c in found if Path(str(c["base_worktree"])).resolve() in here}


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
    changed = git.changed_paths(path) if path.is_dir() else None
    guards = guard.collect_guards(attached, changed=changed, locked=path.resolve() in locked)
    return attached, guards


def _has_saved_drop(workstream_id: str, env: LifecycleEnv) -> bool:
    try:
        return drop_lc.load(workstream_id, env) is not None
    except ValueError:
        return False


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
    if not force and tree.branch in pending:
        return Candidate(name, tree.path, skip=PENDING_SKIP)
    active_host = host or query.load_host(root)
    attached, guards = _tree_guards(tree, locked, check, active_host, root)
    if not force and attached.pending:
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
    directory: Path, *, cleanup_mode: bool = False, force: bool = False, env: LifecycleEnv | None = None,
    main: str | None = None,
) -> list[Candidate]:
    main = main if main is not None else git.main_worktree(directory)
    root = env.state_root if env is not None else None
    host = query.load_host(root)
    base = git.default_branch(directory)
    trees = git.list_worktrees(directory, git_dirs=False)
    repo_of_directory = workstream_lc.repo_of(main)
    locked = {Path(item).resolve() for item in probes.locked_paths(main)}
    check = runtime.running_check()
    pending = _pending_branches(trees, root)
    found = [
        classify(
            tree, base, locked, check, pending, host=host, root=root,
            cleanup_mode=cleanup_mode, force=force,
        )
        for tree in trees
    ]
    tree_paths = {Path(tree.path).resolve() for tree in trees if Path(tree.path).is_dir()}
    gitdir = paths.git_dir(main) or paths.git_dir(directory)
    current_common = str(paths.common_dir(gitdir)) if gitdir is not None else ""
    stale: list[tuple[Any, guard.Attachments, str, dict[str, Any] | None]] = []
    for entry in host.workstreams:
        if entry.status != "gone" or not entry.path:
            continue
        entry_path = Path(entry.path).resolve()
        if entry_path in tree_paths:
            continue
        if not current_common or entry.common_dir != current_common:
            continue
        attached = guard.inspect_attachments(Path(entry.path), host, check, root=root)
        session_repo = next(
            (str(s.get("repo")) for s, _ in attached.sessions if s.get("repo")), ""
        )
        record: dict[str, Any] | None = None
        if entry.cleanup is None:
            record, _ = close_lc.stale_record(
                entry.path, entry.id, [session for session, _ in attached.sessions], root=root
            )
            if record is None:
                record = attached.record
        stale.append((entry, attached, session_repo, record))
    stale_branches: set[str] = set()
    for entry, _attached, _session_repo, record in stale:
        branch = (
            entry.cleanup.get("branch") if entry.cleanup is not None
            else record.get("branch") if isinstance(record, dict) else ""
        )
        if isinstance(branch, str) and branch:
            stale_branches.add(branch)
    held = {tree.branch for tree in trees}
    for branch in git.local_branches(directory):
        if branch != base and branch not in held:
            if branch in pending and not force:
                proof = Candidate(branch, skip=PENDING_SKIP)
            elif branch in stale_branches and not force:
                if cleanup_mode:
                    continue
                proof = Candidate(
                    branch, skip="stale record: run `fovea worktree prune --cleanup --yes` first"
                )
            else:
                proof = _proof(Path(main), branch, "")
            found.append(proof)
    active_env = env if env is not None else LifecycleEnv()
    for entry, attached, session_repo, record in stale:
        if entry.cleanup is not None:
            if cleanup_mode:
                found.append(Candidate(
                    str(entry.cleanup.get("branch", "")), entry.path,
                    detail=f"resume cleanup for {entry.id}", action="resume-close",
                    workstream_id=entry.id, record=entry.cleanup.get("record")
                    if isinstance(entry.cleanup.get("record"), dict) else None,
                    repo=entry.repo or session_repo, cleanup_state=entry.cleanup,
                ))
            else:
                found.append(Candidate(
                    str(entry.cleanup.get("branch", entry.id)), entry.path,
                    skip="cleanup pending: run `fovea finish` or `fovea worktree prune --cleanup --yes`",
                    workstream_id=entry.id,
                ))
            continue
        if _has_saved_drop(entry.id, active_env):
            found.append(Candidate(
                entry.id, entry.path,
                skip=f"saved drop: resume with `fovea drop {entry.id}`",
            ))
            continue
        guards = guard.collect_guards(attached, changed=[], locked=False)
        if cleanup_mode:
            blockers = guard.cleanup_blockers(guards)
            if blockers:
                found.append(Candidate(entry.id, entry.path, skip=guard.guard_summary(blockers)))
            else:
                repo = entry.repo or session_repo or repo_of_directory
                found.append(Candidate(
                    entry.id, entry.path, detail=f"close stale record {entry.id}", action="close-record",
                    workstream_id=entry.id, record=record, repo=repo, guard_items=tuple(guards),
                    sessions=attached.sessions,
                ))
                branch = str(record.get("branch") or "") if isinstance(record, dict) else ""
                if branch and branch != base and branch not in held:
                    proof = _proof(Path(main), branch, "")
                    if not proof.skip:
                        found.append(replace(proof, workstream_id=entry.id))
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
        if not force:
            fresh = guard.inspect_attachments(
                Path(candidate.path), query.load_host(), runtime.running_check()
            )
            allowed = (
                {str(record.get("id", "")) for record, _ in candidate.sessions}
                if candidate.action == "remove-clean" else set()
            )
            new_sessions = [
                (record, state) for record, state in fresh.sessions
                if str(record.get("id", "")) not in allowed
            ]
            if new_sessions:
                active = any(
                    state not in (session_lc.NOT_RUNNING, session_lc.REMOVED)
                    for _, state in new_sessions
                )
                if active:
                    return "active session"
                return "Fovea state appeared in the worktree since the report; re-run prune"
            if fresh.has_workstream:
                return "Fovea state appeared in the worktree since the report; re-run prune"
        if force and candidate.guard_items:
            print(f"warning: --force removes {candidate.path} without closing Fovea state:", file=sys.stderr)
            for item in candidate.guard_items:
                print(f"  {item.detail}", file=sys.stderr)
        try:
            git.remove_worktree(main, candidate.path, force=force)
        except git.GitError as exc:
            return str(exc)
        if not (force and candidate.workstream_id):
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
    session_ids = tuple(
        str(record.get("id", "")) for record, _ in candidate.sessions if record.get("id")
    )
    links = {
        str(record.get("id", "")): str(record["workstream_id"])
        for record, _ in candidate.sessions
        if record.get("id") and record.get("workstream_id")
    }
    result = finish.finish_worktree(
        Path(candidate.path), branch=candidate.branch, env=env, delete_remote=delete_remote,
        prune_session_ids=session_ids, prune_session_links=links, pipeline_timeout=0.0,
    )
    if result.code != 0 and "handoff=sessions-running" in result.reason:
        tickets = workstream_lc.ticket_refs(candidate.record) if candidate.record else []
        shortcut = next((ticket for ticket in tickets if ticket["provider"] == "shortcut"), None)
        if shortcut is not None:
            return (
                f"handoff=shortcut detail=close sc{shortcut['id']} via the Shortcut MCP tools, "
                "then re-run with --ticket-closed"
            )
        stopped = cleanup.stop_sessions(candidate.sessions, caller_id=caller_id)
        if stopped:
            return f"session {stopped} could not be stopped"
        result = finish.finish_worktree(
            Path(candidate.path), branch=candidate.branch, env=env, delete_remote=delete_remote,
            prune_session_ids=session_ids, prune_session_links=links, pipeline_timeout=0.0,
        )
    if result.code != 0:
        return result.reason or f"finish exited {result.code}"
    if not result.removed:
        return "finish did not remove the worktree"
    return ""


def _remove_clean(
    directory: Path, candidate: Candidate, delete_remote: bool, env: LifecycleEnv, caller_id: str
) -> str:
    stopped = cleanup.stop_sessions(candidate.sessions, caller_id=caller_id)
    if stopped:
        return f"session {stopped} could not be stopped"

    session_records = [record for record, _ in candidate.sessions]
    main = git.main_worktree(directory)
    head = candidate.head or (
        git.head_sha(main, f"refs/heads/{candidate.branch}") if candidate.branch else ""
    )
    repo = workstream_lc.repo_of(Path(candidate.path))
    holder: dict[str, Any] = {}

    def prepare() -> None:
        if not session_records:
            return
        workstream_id, payload = close_lc.mark_unrecorded_sessions_pending(
            Path(candidate.path),
            base_worktree=main,
            branch=candidate.branch or head[:12] or "detached",
            head=head,
            repo=repo,
            sessions=session_records,
            env=env,
        )
        holder["id"], holder["payload"] = workstream_id, payload

    def complete() -> None:
        if not holder:
            return
        close_lc.close_pending_entry(
            holder["id"],
            holder["payload"],
            running_check=runtime.running_check(caller_id),
            caller_id=caller_id,
            env=env,
        )

    def discard() -> None:
        if holder.get("id"):
            close_lc.remove_pending_entry(str(holder["id"]), env=env)

    return close_lc.remove_then_complete(
        Path(candidate.path),
        lambda: _remove(directory, candidate, delete_remote),
        prepare=prepare,
        complete=complete,
        discard=discard,
    )


def _close_record_candidate(candidate: Candidate, env: LifecycleEnv, caller_id: str) -> str:
    if Path(candidate.path).exists():
        return f"{candidate.path} exists again; re-run prune"
    host = query.load_host(env.state_root)
    attached = guard.inspect_attachments(
        Path(candidate.path), host, runtime.running_check(), root=env.state_root
    )
    sessions = attached.sessions
    stopped = cleanup.stop_sessions(sessions, caller_id=caller_id)
    if stopped:
        return f"session {stopped} could not be stopped"
    tickets = workstream_lc.ticket_refs(candidate.record) if candidate.record else None
    close_lc.close_sessions(
        [record for record, _ in sessions],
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


def _resume_close_candidate(
    candidate: Candidate, env: LifecycleEnv, caller_id: str, delete_remote: bool = False
) -> str:
    cleanup_state = candidate.cleanup_state
    if cleanup_state is None:
        return "no pending cleanup to resume"
    disposition = close_lc.pending_resume(cleanup_state, Path(candidate.path))
    if disposition.blocked:
        return disposition.blocked
    if Path(candidate.path).exists():
        return f"{candidate.path} exists again; re-run prune"
    handler = cleanup_state.get("handler")
    if handler == "finish":
        failure = probes.delete_branch_at(
            str(cleanup_state.get("base_worktree", "")),
            str(cleanup_state.get("branch", "")),
            str(cleanup_state.get("head", "")),
        )
        if failure:
            return f"worktree removed; branch not deleted: {failure}"
    repo = str(cleanup_state.get("repo") or candidate.repo)
    remote_allowed = handler in ("finish", "sessions")
    if remote_allowed and delete_remote and not bool(cleanup_state.get("delete_remote")):
        try:
            pending = close_lc.PendingCleanup.from_dict({**cleanup_state, "delete_remote": True})
        except ValueError:
            pending = None
        if pending is not None:
            cleanup_state = close_lc.mark_pending(
                candidate.workstream_id, pending, repo=repo, env=env
            )
    if remote_allowed and bool(cleanup_state.get("delete_remote")):
        remote = git.delete_remote_branch(
            str(cleanup_state.get("base_worktree", "")),
            str(cleanup_state.get("branch", "")),
            only_at=str(cleanup_state.get("head", "")),
        )
        if remote:
            return f"branch deleted locally; remote kept: {remote}"
        try:
            pending = close_lc.PendingCleanup.from_dict({**cleanup_state, "delete_remote": False})
        except ValueError:
            pending = None
        if pending is not None:
            cleanup_state = close_lc.mark_pending(
                candidate.workstream_id, pending, repo=repo, env=env
            )
    if handler == "finish":
        raw_ids = {
            str(sid) for sid in cleanup_state.get("session_ids", []) if isinstance(sid, str)
        }
        kept_ids = [
            sid for sid in cleanup_state.get("kept", [])
            if isinstance(sid, str) and sid not in raw_ids
        ]
        records = [
            current for sid in kept_ids
            if (current := query.read_session(sid, env.state_root)) is not None
            and close_lc.owns_saved_session(current, candidate.workstream_id)
        ]
        check = runtime.running_check(caller_id)
        active = [
            str(record.get("id", "")) for record in records
            if check(record) not in (session_lc.NOT_RUNNING, session_lc.REMOVED)
        ]
        if active:
            raise close_lc.PendingSessionsError(active)
        if records:
            record = cleanup_state.get("record")
            close_lc.close_sessions(
                records,
                workstream_ids=[candidate.workstream_id],
                outcome=str(cleanup_state.get("outcome", "finished")),
                tickets=workstream_lc.ticket_refs(record) if isinstance(record, dict) else None,
                running_check=check,
                caller_id=caller_id,
                links={str(entry.get("id", "")): candidate.workstream_id for entry in records},
                env=env,
            )
        close_lc.close_pending_entry(
            candidate.workstream_id,
            cleanup_state,
            running_check=check,
            caller_id=caller_id,
            env=env,
        )
        return ""
    result = close_lc.resume_pending(
        candidate.workstream_id,
        cleanup_state,
        candidate.path,
        running_check=runtime.running_check(caller_id),
        caller_id=caller_id,
        env=env,
        delete_branch=probes.delete_branch_at,
    )
    return result.blocked


def _refresh_candidate(
    directory: Path, candidate: Candidate, env: LifecycleEnv
) -> tuple[Candidate, guard.Attachments | None, list[guard.Guard]]:
    if not candidate.path or candidate.action not in ("finish", "remove-clean", "remove", "force"):
        return candidate, None, []
    path = Path(candidate.path)
    if not path.exists():
        return candidate, None, []
    host = query.load_host(env.state_root)
    attached = guard.inspect_attachments(path, host, runtime.running_check(), root=env.state_root)
    main = git.main_worktree(directory)
    locked = {Path(item).resolve() for item in probes.locked_paths(main)}
    guards = guard.collect_guards(attached, changed=git.changed_paths(path), locked=path.resolve() in locked)
    fresh = replace(
        candidate,
        sessions=attached.sessions,
        guard_items=tuple(guards),
        record=attached.record or candidate.record,
        repo=workstream_lc.repo_of(path) if candidate.action in ("finish", "remove-clean") else candidate.repo,
    )
    return fresh, attached, guards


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
    fresh, attached, guards = _refresh_candidate(directory, candidate, env)
    if fresh.action in ("finish", "remove-clean", "remove") and fresh.path and attached is not None:
        blockers = guard.cleanup_blockers(guards)
        if blockers:
            return guard.guard_summary(blockers)
        if fresh.action == "remove" and (attached.has_workstream or attached.sessions):
            return "Fovea state appeared in the worktree since the report; re-run prune"
        if fresh.action == "remove-clean" and attached.has_workstream:
            return "a workstream record appeared in the worktree since the report; re-run prune"
    try:
        if fresh.action == "finish":
            return _finish_candidate(directory, fresh, args.delete_remote, env, caller_id)
        if fresh.action == "close-record":
            return _close_record_candidate(fresh, env, caller_id)
        if fresh.action == "resume-close":
            return _resume_close_candidate(fresh, env, caller_id, args.delete_remote)
        if fresh.action == "remove-clean":
            return _remove_clean(directory, fresh, args.delete_remote, env, caller_id)
        if fresh.action == "force":
            return _remove(directory, fresh, args.delete_remote, force=True)
        return _remove(directory, fresh, args.delete_remote)
    except (close_lc.PendingSessionsError, git.GitError, RecordError, TelemetryError, OSError, ValueError) as exc:
        return str(exc)


def handle(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    try:
        main = git.main_worktree(directory)
        env = runtime.lifecycle_env(directory)
        candidates = plan(directory, cleanup_mode=args.cleanup, force=args.force, env=env, main=main)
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
    failed_closes: set[str] = set()
    for c in removable:
        if c.workstream_id and c.workstream_id in failed_closes:
            left = "its workstream cleanup failed"
        else:
            left = _run_candidate(directory, c, args, env, caller_id, caller)
        if left and c.action == "close-record":
            failed_closes.add(c.workstream_id)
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
