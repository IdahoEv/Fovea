"""`fovea drop <id>`: throw a workstream, worktree or session away after one summary and one confirmation."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any

from fovea.adapters.forge import github as forge
from fovea.adapters.telemetry.jsonl import JsonlSink
from fovea.adapters.worktree import git
from fovea.adapters.worktree import landing as probes
from fovea.commands import runtime, targets
from fovea.commands.session import ensure_stopped
from fovea.contracts import PrFacts
from fovea.lifecycle import close as close_lc
from fovea.lifecycle import drop as drop_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.record.query import WorkstreamEntry
from fovea.record.schema import RecordError
from fovea.telemetry.events import TelemetryError
from fovea.ui import triage

REFUSED = 3
INCOMPLETE = 4
SHOWN = 10
MAX_ASKS = 5


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser(
        "drop", help="Throw a workstream, worktree or session away: one summary, one confirmation"
    )
    p.add_argument(
        "id", help="ws-<id>, ticket ID/key, <tool>-<native_id>, or a worktree branch or path"
    )
    p.add_argument(
        "--confirm", default="", metavar="DIGEST", help="The digest of a summary you have approved"
    )
    p.add_argument("--unattended", action="store_true", help="Refuse instead of asking")
    runtime.add_session_args(p)


@dataclass(frozen=True)
class Facts:
    kind: str  # "workstream" | "worktree" | "session"
    key: str
    name: str = ""
    path: str = ""
    branch: str = ""
    main: str = ""
    repo: str = ""
    record: dict[str, Any] | None = None
    record_text: str = ""
    index: dict[str, Any] | None = None
    problem: str = ""
    resumed: bool = False
    changed: list[str] | None = field(default_factory=list)
    unpushed: list[str] | None = field(default_factory=list)
    sessions: tuple[tuple[dict[str, Any], str], ...] = ()
    pr: PrFacts | None = None
    pr_known: bool = True
    remote_branch: bool | None = False
    pending_cleanup: dict[str, Any] | None = None
    links: tuple[tuple[str, str], ...] = ()


def _stopped(record: dict[str, Any], state: str) -> bool:
    return state in (session_lc.NOT_RUNNING, session_lc.REMOVED) or (
        record.get("state") == "ended" and state != session_lc.RUNNING
    )


def _needs_stop(record: dict[str, Any], state: str) -> bool:
    return not _stopped(record, state)


def _inside(record: dict[str, Any], folder: Path) -> bool:
    cwd = record.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return False
    try:
        return Path(cwd).resolve().is_relative_to(folder)
    except OSError:
        return False


def _folder_sessions(
    folder: Path | None, workstream_id: str, check: session_lc.RunningCheck, env: LifecycleEnv
) -> tuple[tuple[dict[str, Any], str], ...]:
    found = [
        s
        for s in query.list_sessions(env.state_root)
        if (workstream_id and s.get("workstream_id") == workstream_id)
        or (folder is not None and _inside(s, folder))
    ]
    return tuple((s, check(s)) for s in sorted(found, key=lambda s: str(s.get("id", ""))))


def _read_record_text(path: Path) -> str:
    try:
        return paths.workstream_path(path).read_text(encoding="utf-8")
    except OSError:
        return ""


def _pr_of(repo: str, branch: str, cwd: str) -> tuple[PrFacts | None, bool]:
    if not branch:
        return None, False
    try:
        return forge.find_pr(repo, branch, cwd=cwd or None), True
    except (forge.ForgeError, OSError, subprocess.SubprocessError, ValueError):
        return None, False


def _worktree_facts(
    kind: str,
    key: str,
    name: str,
    path: Path,
    entry: WorkstreamEntry | None,
    check: session_lc.RunningCheck,
    env: LifecycleEnv,
) -> Facts:
    folder = path.resolve()
    found = next((w for w in git.list_worktrees(path) if Path(w.path).resolve() == folder), None)
    record = entry.record if entry is not None and entry.status == "ok" else None
    branch = (
        found.branch
        if found is not None and found.branch
        else str(record.get("branch") or "")
        if record
        else ""
    )
    main = git.main_worktree(path)
    repo = git.repo_slug(path)
    pr, pr_known = _pr_of(repo, branch, str(path))
    ws_id = entry.id if entry is not None else ""
    return Facts(
        kind=kind,
        key=key,
        name=name,
        path=str(path),
        branch=branch,
        main=main,
        repo=repo,
        record=record,
        record_text=_read_record_text(path),
        index=query.read_index(ws_id, env.state_root) if ws_id else None,
        problem=entry.reason if entry is not None and entry.status == "unreadable" else "",
        changed=git.changed_paths(path),
        unpushed=git.unpushed_commits(path),
        sessions=_folder_sessions(folder, ws_id, check, env),
        pr=pr,
        pr_known=pr_known,
        remote_branch=git.remote_branch_present(path, branch) if branch else None,
    )


def _resumed_facts(
    entry: WorkstreamEntry, saved: drop_lc.Saved, check: session_lc.RunningCheck, env: LifecycleEnv
) -> Facts:
    context: dict[str, Any] = saved["context"] if isinstance(saved.get("context"), dict) else {}
    record = saved["record"] if isinstance(saved.get("record"), dict) else None
    branch = str(context.get("branch", ""))
    main = str(context.get("main", ""))
    repo = str(context.get("repo", ""))
    reachable = bool(main) and Path(main).is_dir()
    pr, pr_known = _pr_of(repo, branch, main) if reachable else (None, False)
    unpushed = (
        git.unpushed_commits(main, ref=branch)
        if reachable and branch and git.branch_exists(main, branch)
        else []
    )
    sessions = list(_folder_sessions(None, entry.id, check, env))
    raw_saved = saved.get("sessions")
    saved_sessions: list[Any] = raw_saved if isinstance(raw_saved, list) else []
    kept = context.get("kept")
    session_ids = context.get("session_ids")
    persisted = [
        str(item.get("id", "")) for item in saved_sessions if isinstance(item, dict)
    ]
    context_ids: list[str] = []
    for values in (kept, session_ids):
        if isinstance(values, (list, tuple)):
            context_ids.extend(str(sid) for sid in values if isinstance(sid, str))
    persisted.extend(context_ids)
    seen = {str(session.get("id", "")) for session, _ in sessions}
    for sid in dict.fromkeys(persisted):
        if not sid or sid in seen:
            continue
        current = query.read_session(sid, env.state_root)
        if current is not None:
            owner = str(current.get("workstream_id") or "")
            if owner and owner != entry.id:
                continue
            sessions.append((current, check(current)))
            seen.add(sid)
    sessions.sort(key=lambda pair: str(pair[0].get("id", "")))
    raw_links = context.get("session_links")
    links = {
        str(key): str(value)
        for key, value in (raw_links.items() if isinstance(raw_links, dict) else ())
    }
    for sid in context_ids:
        if sid:
            links.setdefault(sid, entry.id)
    return Facts(
        kind="workstream",
        key=entry.id,
        name=str(context.get("name", entry.id)),
        path=entry.path,
        branch=branch,
        main=main,
        repo=repo,
        record=record,
        index=saved.get("index"),
        resumed=True,
        changed=[],
        unpushed=unpushed,
        sessions=tuple(sessions),
        pr=pr,
        pr_known=pr_known,
        remote_branch=git.remote_branch_present(main, branch)
        if main and branch and Path(main).is_dir()
        else None,
        links=tuple(links.items()),
    )


def _finished_copy(entry: WorkstreamEntry, env: LifecycleEnv) -> drop_lc.Saved | None:
    """A finished workstream awaiting cleanup carries what a saved drop copy would."""
    if entry.cleanup is None:
        return None
    context: dict[str, Any] = {
        "branch": entry.cleanup["branch"],
        "main": entry.cleanup["base_worktree"],
        "repo": entry.cleanup.get("repo", ""),
        "name": _workstream_name(entry),
    }
    for key in ("kept", "session_ids", "session_links"):
        if entry.cleanup.get(key):
            context[key] = entry.cleanup[key]
    return {
        "record": entry.cleanup["record"],
        "index": query.read_index(entry.id, env.state_root),
        "context": context,
    }


def _workstream_name(entry: WorkstreamEntry) -> str:
    if entry.record is None:
        return entry.id
    return f"{entry.id} ({workstream_lc.closed_title(entry.record)})"


def worktree_facts(path: Path, env: LifecycleEnv, check: session_lc.RunningCheck) -> Facts:
    return _worktree_facts("worktree", f"wt-{path.name}", path.name, path, None, check, env)


def gather_facts(kind: str, obj: Any, env: LifecycleEnv, check: session_lc.RunningCheck) -> Facts:
    if kind == "session":
        return Facts(
            kind="session",
            key=str(obj["id"]),
            name=str(obj["id"]),
            sessions=((obj, check(obj)),),
            remote_branch=False,
            pr_known=False,
        )
    if isinstance(obj, WorkstreamEntry):
        if obj.status == "gone":
            saved = drop_lc.load(obj.id, env) or _finished_copy(obj, env)
            if saved is not None:
                facts = _resumed_facts(obj, saved, check, env)
                return replace(facts, pending_cleanup=obj.cleanup) if obj.cleanup is not None else facts
            sessions = _folder_sessions(None, obj.id, check, env)
            record, session_repo = close_lc.stale_record(
                obj.path, obj.id, [session for session, _ in sessions], root=env.state_root
            )
            return Facts(
                kind="workstream",
                key=obj.id,
                name=obj.id,
                path=obj.path,
                repo=obj.repo or session_repo,
                record=record,
                problem=obj.reason,
                index=query.read_index(obj.id, env.state_root),
                changed=[],
                unpushed=[],
                sessions=sessions,
                remote_branch=None,
                pr_known=False,
            )
        return _worktree_facts(
            "workstream", obj.id, _workstream_name(obj), Path(obj.path), obj, check, env
        )
    path = Path(str(obj.path))
    return _worktree_facts("worktree", f"wt-{path.name}", path.name, path, None, check, env)


def digest(facts: Facts) -> str:
    material = {
        "kind": facts.kind,
        "key": facts.key,
        "name": facts.name,
        "path": facts.path,
        "branch": facts.branch,
        "problem": facts.problem,
        "changed": facts.changed,
        "unpushed": facts.unpushed,
        "sessions": [[s.get("id"), state, s.get("state")] for s, state in facts.sessions],
        "pr": [facts.pr.number, facts.pr.state] if facts.pr else None,
        "pr_known": facts.pr_known,
        "remote_branch": facts.remote_branch,
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()[:12]


def _listed(items: list[str]) -> list[str]:
    lines = [f"    {item}" for item in items[:SHOWN]]
    if len(items) > SHOWN:
        lines.append(f"    (+{len(items) - SHOWN} more)")
    return lines


def _session_line(record: dict[str, Any], state: str) -> str:
    sid = record.get("id", "")
    if _stopped(record, state):
        return f"    {sid}: not running; its record is destroyed"
    if state == session_lc.RUNNING:
        return f"    {sid}: RUNNING; it is stopped first, and if that fails you stop it before the drop goes on"
    return f"    {sid}: possibly running (can't tell); it is stopped if possible, otherwise you must stop it"


def render(facts: Facts) -> str:
    if facts.kind == "session":
        record, state = facts.sessions[0]
        return "\n".join(
            [
                f"Drop session {facts.key}",
                _session_line(record, state),
                "  Its folder is left alone.",
            ]
        )
    lines = [f"Drop {facts.kind} {facts.name}", f"  worktree: {facts.path}"]
    if facts.branch:
        lines.append(
            f"  branch: {facts.branch} (local" + (", remote" if facts.remote_branch else "") + ")"
        )
    removes = (
        ["worktree"]
        + (["local branch"] if facts.branch else [])
        + (["remote branch"] if facts.remote_branch else [])
    )
    lines.append(f"  removes: {', '.join(removes)}, and its records and alerts")
    if facts.pr is not None and facts.pr.state.lower() == "open":
        lines.append(f"  closes PR #{facts.pr.number} without merging")
    if facts.resumed:
        lines.append("  resuming an earlier drop: the worktree is already removed")
    if facts.problem:
        lines.append(f"  could not verify: workstream record unreadable ({facts.problem})")
    if facts.changed is None:
        lines.append("  could not verify: git cannot read the worktree's status")
    elif facts.changed:
        lines.append(f"  uncommitted or untracked files ({len(facts.changed)}):")
        lines.extend(_listed(facts.changed))
    if facts.unpushed is None:
        lines.append("  could not verify: unpushed commits")
    elif facts.unpushed:
        lines.append(f"  unpushed commits ({len(facts.unpushed)}):")
        lines.extend(_listed(facts.unpushed))
    if facts.branch and not facts.pr_known:
        lines.append("  could not verify: whether the branch has an open PR")
    if facts.sessions:
        lines.append(f"  sessions in this folder ({len(facts.sessions)}):")
        lines.extend(_session_line(s, state) for s, state in facts.sessions)
    lines.append("  Deleted local work may be unrecoverable. The ticket stays open.")
    return "\n".join(lines)


def _ask() -> bool:
    print("Drop it? [y/N]: ", end="", file=sys.stderr, flush=True)
    try:
        answer = sys.stdin.readline()
    except (EOFError, KeyboardInterrupt, OSError):
        print(file=sys.stderr)
        return False
    return answer.strip().lower() in ("y", "yes")


def _confirmed(facts: Facts, gather: Callable[[], Facts], args: argparse.Namespace) -> Facts | None:
    """The facts that were approved, or None when nothing was; nothing has changed either way."""
    for _ in range(MAX_ASKS):
        seen = digest(facts)
        print(render(facts))
        if getattr(args, "noninteractive", False):
            if not args.confirm:
                print(f"refused: nothing changed; --confirm {seen} is required")
                return None
            if args.confirm == seen:
                return facts
            print(
                f"refused: nothing changed; the summary above replaces the one you approved. --confirm {seen}"
            )
            return None
        if args.unattended or (not args.confirm and not sys.stdin.isatty()):
            print(
                f"refused: nothing changed; this process cannot ask. To approve this summary: --confirm {seen}"
            )
            return None
        if args.confirm:
            if args.confirm == seen:
                return facts
            print(
                f"refused: nothing changed; the summary above replaces the one you approved. --confirm {seen}"
            )
            return None
        if not _ask():
            print("not dropped")
            return None
        fresh = gather()
        if digest(fresh) == seen:
            return fresh
        print("What would be dropped changed while you were deciding.")
        facts = fresh
    print("refused: nothing changed; the facts keep changing")
    return None


@dataclass
class Step:
    label: str
    left: str
    run: Callable[[], str]


def _destroy_session(record: dict[str, Any], env: LifecycleEnv, caller_id: str) -> str:
    tickets = None
    workstream_id = record.get("workstream_id")
    cwd = record.get("cwd")
    if isinstance(workstream_id, str) and workstream_id:
        entry = query.read_index(workstream_id, env.state_root)
        indexed = str(entry.get("path", "")) if isinstance(entry, dict) else ""
        candidates = [p for p in (indexed, str(cwd) if isinstance(cwd, str) else "") if p]
        for path in candidates:
            top, _ = close_lc.stale_record(path, workstream_id, [record], root=env.state_root)
            if isinstance(top, dict):
                tickets = workstream_lc.ticket_refs(top)
                break
    close_lc.close_sessions(
        [record],
        outcome="dropped",
        tickets=tickets,
        running_check=runtime.running_check(caller_id),
        caller_id=caller_id,
        env=env,
    )
    return ""


def _destroy_sessions(facts: Facts, env: LifecycleEnv, caller_id: str) -> str:
    tickets = workstream_lc.ticket_refs(facts.record) if facts.record else None
    close_lc.close_sessions(
        [record for record, _ in facts.sessions],
        workstream_ids=[facts.key] if facts.kind == "workstream" else [],
        outcome="dropped",
        tickets=tickets,
        running_check=runtime.running_check(caller_id),
        caller_id=caller_id,
        links=dict(facts.links),
        env=env,
    )
    return ""


def _stop(record: dict[str, Any], caller_id: str, env: LifecycleEnv) -> str:
    current = query.read_session(str(record["id"]), env.state_root) or record
    rc = ensure_stopped(current, caller_id=caller_id)
    return "" if rc == 0 else f"{record['id']} is still running"


def _close_pr(facts: Facts) -> str:
    if facts.pr is None or facts.pr.state.lower() != "open":
        return ""
    try:
        forge.close_pr(facts.repo, facts.pr.number, cwd=facts.main or None)
    except (forge.ForgeError, subprocess.SubprocessError) as exc:
        return str(exc)
    return ""


def _remove_worktree(facts: Facts, env: LifecycleEnv) -> str:
    if not Path(facts.path).is_dir():
        return ""
    try:
        git.remove_worktree(facts.main, facts.path, force=True)
    except git.GitError as exc:
        return str(exc)
    paths.clear_worktree_state(facts.path, env.state_root)
    return ""


def _finish_records(facts: Facts, env: LifecycleEnv) -> str:
    if facts.kind != "workstream":
        return ""
    pr_state = "refreshed" if facts.pr_known else "stale"
    try:
        close_lc.close_workstream(facts.key, facts.record, repo=facts.repo, env=env, pr_state=pr_state)
    except (RecordError, OSError, TelemetryError) as exc:
        return str(exc)
    return ""


def _save(facts: Facts, env: LifecycleEnv) -> str:
    if facts.resumed:
        return ""
    try:
        drop_lc.save(
            facts.key,
            index=facts.index,
            record=facts.record,
            record_text=facts.record_text,
            context={
                "branch": facts.branch,
                "main": facts.main,
                "repo": facts.repo,
                "name": facts.name,
            },
            sessions=[s for s, _ in facts.sessions],
            env=env,
        )
    except OSError as exc:
        return str(exc)
    return ""


def _close_pending(facts: Facts, env: LifecycleEnv, caller_id: str) -> str:
    cleanup_state = facts.pending_cleanup
    if cleanup_state is None:
        return ""
    try:
        result = close_lc.resume_pending(
            facts.key,
            cleanup_state,
            facts.path,
            running_check=runtime.running_check(caller_id),
            caller_id=caller_id,
            env=env,
            delete_branch=probes.delete_branch_at,
        )
    except (RecordError, OSError, TelemetryError) as exc:
        return str(exc)
    return result.blocked


def _steps(facts: Facts, env: LifecycleEnv, caller_id: str) -> list[Step]:
    if facts.kind == "session":
        record, _ = facts.sessions[0]
        return [
            Step(
                "stop the session",
                f"session {facts.key} may still be running",
                lambda: _stop(record, caller_id, env),
            ),
            Step(
                "destroy its record",
                f"record of {facts.key}",
                lambda: _destroy_session(record, env, caller_id),
            ),
        ]
    steps: list[Step] = []
    if facts.kind == "workstream" and facts.pending_cleanup is not None:
        disposition = close_lc.pending_resume(facts.pending_cleanup, Path(facts.path))
        steps.append(Step(
            "check the pending cleanup",
            f"the pending cleanup entry {facts.key}",
            lambda: disposition.blocked,
        ))
    steps.append(Step("save the records", "", lambda: _save(facts, env)))
    for record, state in facts.sessions:
        if _needs_stop(record, state):
            steps.append(
                Step(
                    f"stop {record['id']}",
                    f"session {record['id']} may still be running",
                    partial(_stop, record, caller_id, env),
                )
            )
    steps.extend(
        [
            Step(
                "destroy session records",
                "session records in this folder",
                lambda: _destroy_sessions(facts, env, caller_id),
            ),
            Step(
                "close the PR",
                f"PR #{facts.pr.number} is still open" if facts.pr else "",
                lambda: _close_pr(facts),
            ),
            Step(
                "delete the remote branch",
                f"remote branch {facts.branch}",
                lambda: (
                    git.delete_remote_branch(facts.main, facts.branch)
                    if facts.branch and facts.main
                    else ""
                ),
            ),
            Step("remove the worktree", f"worktree {facts.path}", lambda: _remove_worktree(facts, env)),
            Step(
                "delete the local branch",
                f"local branch {facts.branch}",
                lambda: (
                    git.delete_local_branch(facts.main, facts.branch)
                    if facts.branch and facts.main
                    else ""
                ),
            ),
            Step(
                "close the workstream",
                f"the workstream entry {facts.key}",
                lambda: (
                    _close_pending(facts, env, caller_id)
                    if facts.pending_cleanup is not None
                    else _finish_records(facts, env)
                ),
            ),
        ]
    )
    return steps


def _execute(facts: Facts, env: LifecycleEnv, caller_id: str) -> int:
    steps = _steps(facts, env, caller_id)
    for index, step in enumerate(steps):
        try:
            problem = step.run()
        except (
            git.GitError,
            RecordError,
            OSError,
            TelemetryError,
            ValueError,
            session_lc.CallingSessionError,
        ) as exc:
            problem = str(exc)
        if problem:
            leftovers = [s.left for s in steps[index:] if s.left]
            print(f"error: could not {step.label}: {problem}", file=sys.stderr)
            print("left in place: " + "; ".join(leftovers), file=sys.stderr)
            if facts.kind == "worktree" and index > 0:
                drop_lc.discard(facts.key, env)
                print(
                    f"Finish the leftovers by hand; {facts.key} is not a listed entry to retry.",
                    file=sys.stderr,
                )
                return INCOMPLETE
            kept = (
                f"{facts.key} stays listed; its records are saved at {paths.drop_copy_path(facts.key, env.state_root)}"
                if facts.kind != "session"
                else f"{facts.key} stays listed"
            )
            print(f"{kept}. Fix the cause and run `fovea drop {facts.key}` again.", file=sys.stderr)
            return INCOMPLETE
    if facts.kind != "session":
        try:
            drop_lc.discard(facts.key, env)
        except OSError as exc:
            print(
                f"warning: could not remove the saved copy of {facts.key}: {exc}", file=sys.stderr
            )
    print(f"dropped: {facts.key}")
    return 0


def _other_host(ident: str, args: argparse.Namespace) -> int | None:
    local = JsonlSink(paths.telemetry_dir()).host_id()
    for snapshot in triage.latest_per_host(query.list_cache_hosts()):
        host_id = str(snapshot.get("host_id", ""))
        if not host_id or host_id == local:
            continue
        host, _ = triage.host_state(snapshot)
        try:
            found = targets.resolve(ident, host, {}, args)
        except ValueError:
            found = None
        if found is not None:
            print(
                f"{ident} belongs to host {triage.remote_name(snapshot)}; nothing was changed here."
            )
            print(f"Run it there: fovea drop {ident}")
            return REFUSED
    return None


def worktree_match(ident: str, directory: str) -> Any | None:
    try:
        trees = git.list_worktrees(directory)
    except git.GitError:
        return None
    for tree in trees:
        if ident in (tree.branch, tree.path) and not tree.is_main:
            return tree
    return None


def _worktree_target(host: query.HostState, tree: Any) -> tuple[str, Any]:
    folder = Path(str(tree.path)).resolve()
    indexed = next((w for w in host.workstreams if Path(w.path).resolve() == folder), None)
    return ("workstream", indexed) if indexed is not None else ("worktree", tree)


def handle(args: argparse.Namespace) -> int:
    try:
        return _drop(args)
    except (RecordError, OSError, ValueError, git.GitError, session_lc.CallingSessionError) as exc:
        return runtime.fail(str(exc))


def _drop(args: argparse.Namespace) -> int:
    env = runtime.lifecycle_env(args.dir)
    caller_id = str(args.session or runtime.env_caller_session_id())
    check = runtime.running_check(caller_id)
    host = query.load_host(env.state_root)
    target: tuple[str, Any] | None = targets.resolve(args.id, host, {}, args)
    if target is None:
        match = worktree_match(args.id, args.dir)
        if match is not None:
            target = _worktree_target(host, match)
        else:
            moved = _other_host(args.id, args)
            return (
                moved
                if moved is not None
                else runtime.fail(f"no workstream, worktree or session found for {args.id}")
            )
    kind, obj = target
    if kind == "session" and obj.get("role") == "lead":
        return runtime.fail(
            f"{obj['id']} leads {obj.get('workstream_id')}; drop that workstream instead", REFUSED
        )
    if kind == "workstream" and obj.status == "unreadable" and not obj.path:
        return runtime.fail(f"{obj.id}: {obj.reason}; nothing here can be positively identified")

    def gather() -> Facts:
        return gather_facts(kind, obj, env, check)

    facts = gather()
    if (
        caller_id
        and any(s.get("id") == caller_id for s, _ in facts.sessions)
        and facts.kind != "session"
    ):
        return runtime.fail(
            f"the calling session {caller_id} is inside the folder being dropped; run the drop from outside it",
            REFUSED,
        )
    if (
        facts.path
        and facts.kind != "session"
        and facts.main
        and Path(facts.path).resolve() == Path(facts.main).resolve()
    ):
        return runtime.fail("refusing to drop the main checkout", REFUSED)
    approved = _confirmed(facts, gather, args)
    if approved is None:
        return REFUSED
    return _execute(approved, env, caller_id)
