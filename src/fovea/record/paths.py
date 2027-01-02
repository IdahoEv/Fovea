"""State-root, record, and git-dir path resolution in pure stdlib (no git subprocess)."""

from __future__ import annotations

import hashlib
import os
import shutil
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from fovea.remote_url import repo_key

WORKSTREAM_FILENAME = ".workstream.json"
PENDING_LAUNCH_FILENAME = "fovea-pending-launch.json"
LAST_GOOD_FILENAME = "fovea-workstream.json"
REVIEW_REPORT_FILENAME = "review-report.json"
PR_DRAFT_FILENAME = "pr-draft.json"
SYNC_STATE_FILENAME = "fovea-sync-state.json"


def _resolved(path: Path) -> Path:
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return path.absolute()


def state_root_source(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    explicit = source.get("FOVEA_STATE_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    xdg = source.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state"
    return base / "fovea"


def state_root(env: Mapping[str, str] | None = None) -> Path:
    # Resolve here so runtime writes and the install allowlist name the same directory.
    return _resolved(state_root_source(env))


def reject_symlinked_state_path(path: Path, root: Path | None = None) -> None:
    """Refuse a state-root path with a symlinked ancestor, which redirects writes outside the root."""
    anchor = root or state_root()
    try:
        relative = path.relative_to(anchor)
    except ValueError:
        return
    node = anchor
    for part in relative.parts[:-1]:
        node = node / part
        if node.is_symlink():
            raise OSError(f"{node} is a symlink")


def sessions_dir(root: Path | None = None) -> Path:
    return (root or state_root()) / "sessions"


def session_path(session_id: str, root: Path | None = None) -> Path:
    if not session_id or "/" in session_id or session_id.startswith("."):
        raise ValueError(f"invalid session id: {session_id!r}")
    return sessions_dir(root) / f"{session_id}.json"


def open_dir(root: Path | None = None) -> Path:
    return (root or state_root()) / "open"


def index_path(workstream_id: str, root: Path | None = None) -> Path:
    if not workstream_id or "/" in workstream_id or workstream_id.startswith("."):
        raise ValueError(f"invalid workstream id: {workstream_id!r}")
    return open_dir(root) / f"{workstream_id}.json"


def telemetry_dir(root: Path | None = None) -> Path:
    return (root or state_root()) / "telemetry"


def telemetry_host_path(root: Path | None = None) -> Path:
    return telemetry_dir(root) / "host.json"


def telemetry_log_dir(root: Path | None = None) -> Path:
    return telemetry_dir(root) / "log"


def telemetry_log_path(when: datetime, log_dir: Path | None = None) -> Path:
    return (log_dir or telemetry_log_dir()) / f"{when:%Y-%m}.jsonl"


def worktree_digest(worktree: str | Path) -> str:
    """The one hash keying per-worktree state dirs and locks alike."""
    return hashlib.sha256(str(Path(worktree).resolve()).encode("utf-8")).hexdigest()[:16]


def worktree_state_dir(worktree: str | Path, root: Path | None = None) -> Path:
    """Per-worktree scratch state, keyed by a hash of the resolved worktree path."""
    return (root or state_root()) / "worktrees" / worktree_digest(worktree)


def review_dir_name(key: str) -> str:
    """The folder in a worktree state dir holding one review loop's findings and ledger."""
    return f"review-{key}"


def clear_worktree_state(worktree: str | Path, root: Path | None = None) -> None:
    """Remove per-worktree scratch state when its worktree is removed or a path is reused."""
    target = worktree_state_dir(worktree, root)
    reject_symlinked_state_path(target, root)
    if target.is_symlink() or target.is_file():
        target.unlink(missing_ok=True)
    elif target.is_dir():
        shutil.rmtree(target, ignore_errors=True)


def projects_path(root: Path | None = None) -> Path:
    return (root or state_root()) / "projects.json"


def _component(value: str, what: str) -> str:
    if not value or "/" in value or "\\" in value or value.startswith("."):
        raise ValueError(f"invalid {what}: {value!r}")
    return value


def readings_path(session_id: str, root: Path | None = None) -> Path:
    return (root or state_root()) / "readings" / f"{_component(session_id, 'session id')}.json"


def cache_host_path(host_id: str, root: Path | None = None) -> Path:
    return (root or state_root()) / "cache" / "hosts" / f"{_component(host_id, 'host id')}.json"


def host_name_path(root: Path | None = None) -> Path:
    return (root or state_root()) / "cache" / "host-name.json"


def drop_copy_path(workstream_id: str, root: Path | None = None) -> Path:
    return (root or state_root()) / "drops" / f"{_component(workstream_id, 'workstream id')}.json"


def host_bindings_path(root: Path | None = None) -> Path:
    return (root or state_root()) / "host-bindings.json"


def hidden_path(root: Path | None = None) -> Path:
    return (root or state_root()) / "hidden.json"


def cache_pr_path(owner: str, repo: str, number: int, root: Path | None = None) -> Path:
    name = f"{_component(owner, 'owner')}__{_component(repo, 'repo')}__{number}.json"
    return (root or state_root()) / "cache" / "prs" / name


def cache_issue_path(owner: str, repo: str, number: int, root: Path | None = None) -> Path:
    name = f"{_component(owner, 'owner')}__{_component(repo, 'repo')}__{number}.json"
    return (root or state_root()) / "cache" / "issues" / name


def sweep_marker_path(root: Path | None = None) -> Path:
    return (root or state_root()) / "cache" / "sweep.json"


def find_worktree_root(start: str | Path) -> Path | None:
    current = Path(start).resolve()
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def in_worktree(cwd: str | Path, worktree: Path) -> bool:
    """Whether `worktree` is the innermost one holding `cwd`, so a nested worktree's sessions stay its own."""
    return find_worktree_root(cwd) == worktree.resolve()


def git_dir(worktree: str | Path) -> Path | None:
    """Resolve `<worktree>/.git` (a directory, or a `gitdir:` file for linked worktrees)."""
    dot_git = Path(worktree) / ".git"
    if dot_git.is_dir():
        return dot_git.resolve()
    if dot_git.is_file():
        try:
            text = dot_git.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        if text.startswith("gitdir:"):
            target = Path(text.removeprefix("gitdir:").strip())
            if not target.is_absolute():
                target = Path(worktree) / target
            return target.resolve()
    return None


def common_dir(gitdir: Path) -> Path:
    commondir_file = gitdir / "commondir"
    if commondir_file.is_file():
        try:
            rel = commondir_file.read_text(encoding="utf-8").strip()
        except OSError:
            return gitdir
        target = Path(rel)
        return (target if target.is_absolute() else gitdir / target).resolve()
    return gitdir


def current_branch(gitdir: Path) -> str:
    try:
        head = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return head.removeprefix("ref: refs/heads/") if head.startswith("ref: refs/heads/") else ""


def rebasing_branch(gitdir: Path) -> str:
    """The branch a rebase in progress will land on, or "" when no rebase is running."""
    for state in ("rebase-merge", "rebase-apply"):
        try:
            head = (gitdir / state / "head-name").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if head.startswith("refs/heads/"):
            return head.removeprefix("refs/heads/")
    return ""


def workstream_path(worktree: str | Path) -> Path:
    return Path(worktree) / WORKSTREAM_FILENAME


def pending_launch_path(worktree: str | Path, root: Path | None = None) -> Path:
    return worktree_state_dir(worktree, root) / PENDING_LAUNCH_FILENAME


def last_good_path(worktree: str | Path, root: Path | None = None) -> Path:
    return worktree_state_dir(worktree, root) / LAST_GOOD_FILENAME


def review_report_path(worktree: str | Path, root: Path | None = None) -> Path:
    return worktree_state_dir(worktree, root) / REVIEW_REPORT_FILENAME


def pr_draft_path(worktree: str | Path, root: Path | None = None) -> Path:
    return worktree_state_dir(worktree, root) / PR_DRAFT_FILENAME


def sync_state_path(worktree: str | Path, root: Path | None = None) -> Path:
    return worktree_state_dir(worktree, root) / SYNC_STATE_FILENAME


def info_exclude_path(gitdir: Path) -> Path:
    return common_dir(gitdir) / "info" / "exclude"


def repo_slug(gitdir: Path, remote: str = "origin") -> str:
    """`owner/name` from the remote URL in the git config, else the repository directory name."""
    common = common_dir(gitdir)
    try:
        lines = (common / "config").read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    in_remote = False
    for raw in lines:
        line = raw.strip()
        if line.startswith("["):
            in_remote = line == f'[remote "{remote}"]'
        elif in_remote and line.startswith("url") and "=" in line:
            key = repo_key(line.split("=", 1)[1].strip())
            if key:
                return key
    parent = common.parent if common.name in (".git", ".bare") else common
    return parent.name.removesuffix(".git")
