"""`fovea worktree prune` (`wm prune`): remove worktrees and local branches whose PR provably landed.

Dry run unless `--yes`. A worktree is kept when it is the main checkout or the base's, detached, locked, dirty,
home to a session that is not provably stopped, or lacks the merge proof `fovea finish` requires."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

from fovea.adapters.worktree import git
from fovea.adapters.worktree import landing as probes
from fovea.commands import landing as collect_landing
from fovea.commands import runtime
from fovea.contracts import WorktreeFacts
from fovea.lifecycle import landing as landing_lc
from fovea.lifecycle import session as session_lc
from fovea.record import paths, query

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


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("prune", help="Remove worktrees and branches whose PR has landed (dry run without --yes)")
    p.add_argument("--yes", action="store_true", help="Remove what the report lists")
    p.add_argument("--delete-remote", action="store_true", help="Also delete each pruned branch on origin")
    p.add_argument("--dir", default=".")


def _inside(record: dict[str, object], folder: Path) -> bool:
    cwd = record.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return False
    try:
        return Path(cwd).resolve().is_relative_to(folder.resolve())
    except OSError:
        return False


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


def _pending_branches(trees: tuple[WorktreeFacts, ...]) -> set[str]:
    """Branches of this repository that `fovea finish` still has to remove and log as closed."""
    here = {Path(tree.path).resolve() for tree in trees}
    found = [query.cleanup_of(entry) for entry in query.list_index()]
    return {str(c["branch"]) for c in found if c and Path(str(c["base_worktree"])).resolve() in here}


def classify(
    tree: WorktreeFacts, base: str, locked: set[str], check: session_lc.RunningCheck, pending: set[str]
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
    if tree.path in locked:
        return Candidate(name, tree.path, skip="locked")
    if _active_session(tree.path, check):
        return Candidate(name, tree.path, skip="active session")
    changed = git.changed_paths(tree.path)
    if changed is None:
        return Candidate(name, tree.path, skip="dirty: git cannot read the worktree's status")
    if changed:
        return Candidate(name, tree.path, skip=f"dirty: {len(changed)} uncommitted or untracked path(s)")
    return _proof(Path(tree.path), tree.branch, tree.path)


def _proof(worktree: Path, branch: str, path: str) -> Candidate:
    facts = collect_landing.collect(worktree, branch)
    verdict = landing_lc.verdict(facts)
    if verdict != landing_lc.READY:
        return Candidate(branch, path, facts.head, skip=SKIP_REASONS[verdict])
    detail = f"PR #{facts.pr.number} merged" if facts.pr else "merged"
    return Candidate(branch, path, facts.head, detail=detail)


def plan(directory: Path) -> list[Candidate]:
    base = git.default_branch(directory)
    trees = git.list_worktrees(directory, git_dirs=False)
    main = git.main_worktree(directory)
    locked = probes.locked_paths(main or directory)
    check = runtime.running_check()
    pending = _pending_branches(trees)
    found = [classify(tree, base, locked, check, pending) for tree in trees]
    held = {tree.branch for tree in trees}
    for branch in git.local_branches(directory):
        if branch != base and branch not in held:
            proof = Candidate(branch, skip=PENDING_SKIP) if branch in pending else _proof(Path(main or directory), branch, "")
            found.append(proof)
    return found


def _remove(directory: Path, candidate: Candidate, delete_remote: bool) -> str:
    """Re-prove, then remove; "" on success, else why it was left."""
    main = git.main_worktree(directory)
    if candidate.path:
        again = _proof(Path(candidate.path), candidate.branch, candidate.path)
        if again.skip or again.head != candidate.head:
            return again.skip or "the branch moved since the report"
        if git.current_branch(Path(candidate.path)) != candidate.branch:
            return "the worktree's branch changed since the report"
        if _active_session(candidate.path, runtime.running_check()):
            return "active session"
        try:
            git.remove_worktree(main, candidate.path)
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


def handle(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    try:
        candidates = plan(directory)
    except git.GitError as exc:
        return runtime.fail(str(exc))
    removable = [c for c in candidates if not c.skip]
    for c in candidates:
        where = c.path or "(no worktree)"
        if c.skip:
            print(f"SKIP    {c.branch}  {where}: {c.skip}")
        elif not args.yes:
            print(f"REMOVE  {c.branch}  {where}  ({c.detail})")
    if not args.yes:
        print(f"dry run: {len(removable)} removable, {len(candidates) - len(removable)} kept; pass --yes to remove")
        return 0
    failed = 0
    for c in removable:
        left = _remove(directory, c, args.delete_remote)
        if left:
            failed += 1
            print(f"KEPT    {c.branch}  {c.path or '(no worktree)'}: {left}")
        else:
            print(f"REMOVED {c.branch}  {c.path or '(no worktree)'}")
    return 1 if failed else 0
