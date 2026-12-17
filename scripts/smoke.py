"""Smoke-run harness: isolated env, state reset, scratch issues, and a `fovea list` change log.

Run through `scripts/smoke`, which supplies `--checkout`.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml

TEMPLATES_DIR = Path(__file__).resolve().parent / "smoke_templates"
# XDG_DATA_HOME holds OpenCode's session database; its login lives elsewhere and survives a reset.
ISOLATED = (
    ("FOVEA_STATE_DIR", "state"),
    ("XDG_CONFIG_HOME", "config"),
    ("XDG_DATA_HOME", "data"),
    ("CLAUDE_CONFIG_DIR", "claude"),
    ("CODEX_HOME", "codex"),
    # OpenCode finds ~/.agents and ~/.claude skills under its home; keep that empty while HOME stays real.
    ("OPENCODE_TEST_HOME", "home"),
    # `fovea install` writes herdr-app mods under this path, defaulting to the owner's ~/.config/herdr-app.
    ("HERDR_APP_HOME", "herdr-app"),
)
BIN = "bin"
AGY_CONFIG = "gemini/config"
AGY_CLI = "gemini/antigravity-cli"
WATCH_LOG = "watch.log"
INSTRUCTION_FILES = ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md")
CANARY_MAX = 120
AGENT_SESSION_VARS = (
    "CLAUDECODE",
    "CLAUDE_CODE_SESSION_ID",
    "OPENCODE",
    "OPENCODE_SESSION_ID",
    "CODEX_THREAD_ID",
    "HC_TERMINAL_ID",
)

Template = tuple[str, str]
IssueRunner = Callable[[list[str], Path, str], str]
ProbeRunner = Callable[[list[str], Path, dict[str, str]], tuple[int, str]]
DaemonRunner = Callable[[list[str], dict[str, str]], tuple[int, str]]


class SmokeError(Exception):
    pass


@dataclass(frozen=True)
class OwnerSkill:
    id: str
    name: str
    path: str


@dataclass(frozen=True)
class Config:
    root: Path
    repo: Path | None
    checkout: Path

    def require_repo(self) -> Path:
        if self.repo is None:
            raise SmokeError("set FOVEA_SMOKE_REPO to the scratch repo's path")
        if not (self.repo / ".git").exists():
            raise SmokeError(f"{self.repo} is not a git repository")
        return self.repo


def load_config(environ: Mapping[str, str], checkout: Path) -> Config:
    home = Path(environ.get("HOME") or Path.home())
    root = environ.get("FOVEA_SMOKE_ROOT", "").strip()
    repo = environ.get("FOVEA_SMOKE_REPO", "").strip()
    return Config(
        root=Path(root).expanduser() if root else home / "fovea-smoke",
        repo=Path(repo).expanduser() if repo else None,
        checkout=checkout,
    )


def _real_gh_config_dir(environ: Mapping[str, str]) -> str:
    explicit = environ.get("GH_CONFIG_DIR", "").strip()
    if explicit:
        return explicit
    xdg = environ.get("XDG_CONFIG_HOME", "").strip()
    return str((Path(xdg) if xdg else Path(environ.get("HOME") or Path.home()) / ".config") / "gh")


def smoke_env(cfg: Config, environ: Mapping[str, str]) -> list[tuple[str, str]]:
    """Ordered `(name, value)` pairs; PATH is handled by `export_lines` and `apply_env`."""
    pairs = [(name, str(cfg.root / sub)) for name, sub in ISOLATED]
    pairs += [
        # Resolved before isolation, or gh would look for its login under the smoke config dir.
        ("GH_CONFIG_DIR", _real_gh_config_dir(environ)),
        # OpenCode and `fovea install` both prefer this over XDG_CONFIG_HOME, so an inherited one would leak.
        ("OPENCODE_CONFIG_DIR", str(cfg.root / "config" / "opencode")),
        ("OPENCODE_DISABLE_CLAUDE_CODE", "1"),
        # Claude's updater installs under XDG_DATA_HOME and repoints ~/.local/bin/claude; reset would break it.
        ("DISABLE_AUTOUPDATER", "1"),
        ("FOVEA_CHECKOUT", str(cfg.checkout)),
        ("CLAUDE_CODE_PLUGIN_DIRS", str(cfg.checkout)),
        ("FOVEA_SMOKE_ROOT", str(cfg.root)),
    ]
    if cfg.repo is not None:
        pairs.append(("FOVEA_SMOKE_REPO", str(cfg.repo)))
    return pairs


def _path_prefix(cfg: Config) -> list[str]:
    return [str(cfg.root / BIN), str(cfg.checkout / ".venv" / "bin")]


def export_lines(pairs: Sequence[tuple[str, str]], path_prefix: Sequence[str] = ()) -> str:
    lines = [f"export {name}={shlex.quote(value)}" for name, value in pairs]
    if path_prefix:
        prefix = ":".join(shlex.quote(p) for p in path_prefix)
        lines.append(f'export PATH={prefix}:"$PATH"')
    return "\n".join(lines)


def env_script(cfg: Config, environ: Mapping[str, str]) -> str:
    return export_lines(smoke_env(cfg, environ), _path_prefix(cfg))


def apply_env(cfg: Config, environ: Mapping[str, str]) -> dict[str, str]:
    env = {**environ, **dict(smoke_env(cfg, environ))}
    env["PATH"] = os.pathsep.join([*_path_prefix(cfg), environ.get("PATH", "")])
    return env


def wipe_targets(cfg: Config) -> list[Path]:
    root = cfg.root.resolve()
    if root == Path(root.anchor) or root == Path.home().resolve():
        raise SmokeError(f"refusing smoke root {root}: pick a dedicated directory")
    if cfg.checkout.resolve().is_relative_to(root):
        raise SmokeError(f"refusing smoke root {root}: it contains the checkout")
    targets = [root / sub for _, sub in ISOLATED] + [root / BIN, root / AGY_CONFIG, root / AGY_CLI]
    for target in targets:
        if not target.resolve().is_relative_to(root) or target.resolve() == root:
            raise SmokeError(f"refusing to wipe {target}: outside the smoke root")
    return targets


def wipe_state(cfg: Config, trust: Path | None = None) -> None:
    for target in wipe_targets(cfg):
        shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True)
    _seed_claude(cfg, trust)


def _seed_claude(cfg: Config, trust: Path | None = None) -> None:
    """Skip onboarding and trust the main checkout's parent, where its sibling worktrees land."""
    projects = {}
    if cfg.repo is not None:
        parent = trust if trust is not None else cfg.repo.parent
        for p in {parent, parent.resolve()}:
            projects[str(p)] = {"hasTrustDialogAccepted": True}
    state = {"hasCompletedOnboarding": True, "projects": projects}
    (cfg.root / "claude" / ".claude.json").write_text(json.dumps(state, indent=2), encoding="utf-8")


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    if res.returncode != 0:
        raise SmokeError(f"git {' '.join(args)} failed in {repo}: {res.stderr.strip()}")
    return res.stdout.strip()


def _default_branch(repo: Path) -> str:
    res = subprocess.run(
        ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    if res.returncode == 0 and "/" in res.stdout:
        return res.stdout.strip().split("/", 1)[1]
    bare = next((entry.path for entry in _worktree_entries(repo) if entry.bare), None)
    if bare is not None:
        res = subprocess.run(
            ["git", "symbolic-ref", "--short", "HEAD"], cwd=bare, capture_output=True, text=True
        )
        if res.returncode == 0:
            return res.stdout.strip()
    for name in ("main", "master"):
        if (
            subprocess.run(
                ["git", "rev-parse", "--verify", "-q", name], cwd=repo, capture_output=True
            ).returncode
            == 0
        ):
            return name
    raise SmokeError(f"cannot tell the default branch of {repo}")


def _worktrees(repo: Path) -> list[Path]:
    lines = _git(repo, "worktree", "list", "--porcelain").splitlines()
    return [
        Path(line.removeprefix("worktree ")).resolve()
        for line in lines
        if line.startswith("worktree ")
    ]


@dataclass(frozen=True)
class _Worktree:
    path: Path
    branch: str
    bare: bool


def _worktree_entries(repo: Path) -> list[_Worktree]:
    entries: list[_Worktree] = []
    path, branch, bare = None, "", False
    for line in [*_git(repo, "worktree", "list", "--porcelain").splitlines(), ""]:
        if line.startswith("worktree "):
            path = Path(line.removeprefix("worktree ")).resolve()
        elif line.startswith("branch "):
            branch = line.removeprefix("branch refs/heads/")
        elif line == "bare":
            bare = True
        elif not line and path is not None:
            entries.append(_Worktree(path, branch, bare))
            path, branch, bare = None, "", False
    return entries


@dataclass(frozen=True)
class Layout:
    """The scratch repo's shape. `main` is the default-branch checkout, which reset always keeps."""

    kind: str  # "plain" | "bare"
    repo: Path
    main: Path

    @property
    def work_dir(self) -> Path:
        return self.repo if self.kind == "plain" else self.main


def resolve_layout(repo: Path) -> Layout:
    """Accept a plain clone, or a bare layout (`<repo>/.git` bare with `<repo>/<default>` beside the other
    worktrees) named by its root or its default-branch checkout. Refuse anything else up front."""
    entries = _worktree_entries(repo)
    bare = [e for e in entries if e.bare]
    if not bare:
        return Layout("plain", repo, Path(_git(repo, "rev-parse", "--show-toplevel")).resolve())
    default = _default_branch(repo)
    main = next((e.path for e in entries if not e.bare and e.branch == default), None)
    if main is None:
        raise SmokeError(
            f"refusing scratch repo {repo}: its bare repository has no {default} checkout"
        )
    expected = bare[0].path / default
    if main != expected:
        raise SmokeError(
            f"refusing scratch repo {repo}: its {default} checkout must be at {expected}"
        )
    if repo.resolve() not in {bare[0].path, main}:
        raise SmokeError(
            f"refusing scratch repo {repo}: point FOVEA_SMOKE_REPO at {bare[0].path} or {main}"
        )
    return Layout("bare", repo, main)


def refuse_checkout_repo(repo: Path, checkout: Path) -> None:
    # Ancestry, not equality: `clean_scratch` force-removes whole worktree directories.
    here = checkout.resolve()
    if any(here.is_relative_to(w) for w in _worktrees(repo)):
        raise SmokeError(f"refusing scratch repo {repo}: it holds this checkout")


def refuse_repo_in_wipe_targets(cfg: Config, repo: Path) -> None:
    here = repo.resolve()
    for target in wipe_targets(cfg):
        if here.is_relative_to(target.resolve()):
            raise SmokeError(f"refusing scratch repo {repo}: reset would wipe it with {target}")


def inherited_instructions(repo: Path) -> list[Path]:
    """Instruction files Claude would load from above any of the scratch repo's worktrees.

    A bare layout's root is not a checkout, so its own CLAUDE.md is inherited by every worktree under it.
    Under $HOME this includes ~/.claude/CLAUDE.md: once CLAUDE_CONFIG_DIR moves, Claude no longer treats it
    as user memory but still finds it walking up from the working directory."""
    found: list[Path] = []
    for entry in _worktree_entries(repo):
        start = entry.path if entry.bare else entry.path.parent
        for d in [start, *start.parents]:
            for name in INSTRUCTION_FILES:
                candidate = d / name
                if candidate.is_file() and candidate not in found:
                    found.append(candidate)
    return found


def refuse_inherited_instructions(repo: Path) -> None:
    found = inherited_instructions(repo)
    if found:
        listed = ", ".join(str(p) for p in found)
        raise SmokeError(
            f"refusing scratch repo {repo}: agents there would load {listed}; move it outside $HOME"
        )


def clean_scratch(repo: Path) -> list[str]:
    """Remove every worktree but the default-branch checkout and every local branch but the default."""
    removed: list[str] = []
    main = resolve_layout(repo).main
    for entry in _worktree_entries(repo):
        if not entry.bare and entry.path != main:
            _git(repo, "worktree", "remove", "--force", str(entry.path))
            removed.append(f"worktree {entry.path}")
    _git(repo, "worktree", "prune")
    default = _default_branch(repo)
    if _git(main, "branch", "--show-current") != default:
        _git(main, "switch", "-q", default)
    for branch in _git(repo, "branch", "--format=%(refname:short)").split():
        if branch != default:
            _git(repo, "branch", "-D", branch)
            removed.append(f"branch {branch}")
    return removed


@dataclass(frozen=True)
class DaemonState:
    pid: int | None
    sessions: int
    config: Path | None


def _daemon_cli(argv: list[str], env: dict[str, str]) -> tuple[int, str]:
    res = subprocess.run(
        argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60
    )
    return res.returncode, res.stdout + res.stderr


def daemon_state(env: dict[str, str], run: DaemonRunner | None = None) -> DaemonState | None:
    """The running daemon for the env's CLAUDE_CONFIG_DIR, or None; `status` exits 1 when there is none."""
    code, out = (run or _daemon_cli)(["claude", "daemon", "status"], env)
    if code != 0:
        return None
    pid = re.search(r"^pid:\s*(\d+)", out, re.MULTILINE)
    workers = re.search(r"^\s*bg workers:\s*(\d+) running", out, re.MULTILINE)
    config = re.search(r"^config:\s*(.+)$", out, re.MULTILINE)
    return DaemonState(
        pid=int(pid.group(1)) if pid else None,
        sessions=int(workers.group(1)) if workers else 0,
        config=Path(config.group(1).strip()) if config else None,
    )


def stop_claude_daemon(
    cfg: Config, environ: Mapping[str, str], run: DaemonRunner | None = None
) -> None:
    """Stop only the smoke profile's daemon; its background sessions go with it. Runs before anything is wiped."""
    env = apply_env(cfg, environ)
    try:
        state = daemon_state(env, run)
        code, out = (run or _daemon_cli)(["claude", "daemon", "stop", "--any"], env)
    except FileNotFoundError:
        print("claude not on PATH; no smoke daemon to stop")
        return
    if code != 0:
        raise SmokeError(f"claude daemon stop --any failed: {out.strip()}")
    if "no daemon running" in out:
        print("no smoke Claude daemon running")
    elif state is not None and state.pid is not None:
        print(f"stopped smoke Claude daemon PID {state.pid} ({state.sessions} background sessions)")
    else:
        print("stopped smoke Claude daemon")


def stale_daemon(
    cfg: Config, environ: Mapping[str, str], run: DaemonRunner | None = None
) -> DaemonState | None:
    """A smoke daemon running from before the last reset: alive, but the config reset wiped is still gone."""
    env = apply_env(cfg, environ)
    try:
        state = daemon_state(env, run)
    except FileNotFoundError:
        return None
    if state is None:
        return None
    config = state.config or cfg.root / "claude" / "daemon.json"
    return None if config.exists() else state


def validate_scratch(cfg: Config) -> tuple[Path, Layout]:
    repo = cfg.require_repo()
    layout = resolve_layout(repo)
    refuse_checkout_repo(repo, cfg.checkout)
    refuse_repo_in_wipe_targets(cfg, repo)
    refuse_inherited_instructions(repo)
    return repo, layout


def reset(cfg: Config) -> None:
    repo, layout = validate_scratch(cfg)
    stop_claude_daemon(cfg, os.environ)
    with _seed_lock(cfg):
        wipe_state(cfg, trust=layout.main.parent)
    env = apply_env(cfg, os.environ)
    fovea = cfg.checkout / ".venv" / "bin" / "fovea"
    res = subprocess.run(
        [
            str(fovea),
            "install",
            "--yes",
            "--bin-dir",
            str(cfg.root / BIN),
            "--agy-dir",
            str(cfg.root / AGY_CONFIG),
            "--agy-cli-dir",
            str(cfg.root / AGY_CLI),
            "--repo",
            str(layout.main),
        ],
        env=env,
    )
    if res.returncode != 0:
        raise SmokeError(f"fovea install exited {res.returncode}")
    for name in clean_scratch(repo):
        print(f"removed {name}")
    print(f'reset {cfg.root}; open new shells with: eval "$(scripts/smoke env)"')


def load_templates(directory: Path = TEMPLATES_DIR) -> list[Template]:
    """Each template is markdown whose first line is `# <issue title>`."""
    templates = []
    for path in sorted(directory.glob("*.md")):
        first, _, body = path.read_text(encoding="utf-8").partition("\n")
        templates.append((first.removeprefix("#").strip(), body.strip() + "\n"))
    return templates


SEED_CURSOR = "state/seed-cursor"
# Outside wipe_targets so a reset cannot delete the held lock or race a seed's cursor write.
SEED_LOCK = ".seed-cursor.lock"


@contextmanager
def _seed_lock(cfg: Config) -> Iterator[None]:
    path = cfg.root / SEED_LOCK
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _read_seed_cursor(cfg: Config, pool_size: int) -> int:
    if pool_size < 1:
        return 0
    try:
        value = int((cfg.root / SEED_CURSOR).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0
    return value % pool_size


def _write_seed_cursor(cfg: Config, value: int) -> None:
    path = cfg.root / SEED_CURSOR
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{value}\n", encoding="utf-8")


def issue_specs(
    n: int, templates: Sequence[Template], stamp: str, start: int = 0
) -> list[Template]:
    """`{run}` becomes the run stamp and issue ordinal, so no earlier or sibling ticket can supply the code."""
    if n < 1:
        raise SmokeError(f"issue count must be positive, got {n}")
    if not templates:
        raise SmokeError("no issue templates")
    return [
        (
            f"{templates[(start + i) % len(templates)][0]} [smoke {stamp}.{i + 1}]",
            templates[(start + i) % len(templates)][1].replace("{run}", f"{stamp}_{i + 1}"),
        )
        for i in range(n)
    ]


def _gh_issue(argv: list[str], cwd: Path, body: str) -> str:
    res = subprocess.run(argv, cwd=cwd, input=body, capture_output=True, text=True)
    if res.returncode != 0:
        raise SmokeError(f"gh issue create failed: {res.stderr.strip()}")
    return res.stdout.strip()


def seed(
    cfg: Config,
    n: int,
    run: IssueRunner = _gh_issue,
    templates: Sequence[Template] | None = None,
    stamp: str | None = None,
    emit: Callable[[str], object] = print,
) -> None:
    """Emit each URL as soon as its issue exists, so a mid-run failure still shows what was created."""
    _, layout = validate_scratch(cfg)
    cwd = layout.work_dir
    pool = load_templates() if templates is None else templates
    run_stamp = stamp or f"{time.strftime('%H%M%S')}-{uuid.uuid4().hex}"
    with _seed_lock(cfg):
        start = _read_seed_cursor(cfg, len(pool))
        specs = issue_specs(n, pool, run_stamp, start=start)
        for offset, (title, body) in enumerate(specs, start=1):
            url = run(["gh", "issue", "create", "--title", title, "--body-file", "-"], cwd, body)
            _write_seed_cursor(cfg, (start + offset) % len(pool))
            emit(url)


def _restore_checkout(main: Path, branch: str, head: str, default: str) -> None:
    if branch == default:
        return
    if branch:
        _git(main, "switch", "-q", branch)
    else:
        _git(main, "switch", "-q", "--detach", head)


def _target_tracked(main: Path, default: str, name: str) -> bool:
    if _git(main, "ls-tree", "-d", "--name-only", default, "--", name).strip():
        return True
    return bool(_git(main, "ls-files", "--", name).strip())


def _restore_index(backup: Path, index_path: Path) -> None:
    lock = index_path.with_name(index_path.name + ".lock")
    try:
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    except FileExistsError:
        return
    try:
        with os.fdopen(fd, "wb") as out, backup.open("rb") as src:
            shutil.copyfileobj(src, out)
        os.replace(lock, index_path)
    except BaseException:
        lock.unlink(missing_ok=True)
        raise


def rollback(cfg: Config, emit: Callable[[str], object] = print) -> None:
    _, layout = validate_scratch(cfg)
    main = layout.main
    default = _default_branch(layout.repo)
    original = _git(main, "branch", "--show-current")
    original_head = "" if original else _git(main, "rev-parse", "--verify", "HEAD")
    swapped = original != default
    if swapped:
        targets = [
            name
            for name in ("smoke", "tests")
            if _git(main, "ls-tree", "-d", "--name-only", default, "--", name).strip()
        ]
        if targets:
            _git(main, "switch", "-q", default)
    else:
        targets = ["smoke", "tests"]
    present: list[str] = []
    tracked: list[str] = []
    for name in targets:
        is_tracked = _target_tracked(main, default, name)
        if is_tracked or (main / name).exists():
            present.append(name)
            if is_tracked:
                tracked.append(name)
    if not present:
        emit("nothing to roll back: neither smoke/ nor tests/ exists")
        return
    local = [name for name in present if (main / name).exists()]
    index_rel = Path(_git(main, "rev-parse", "--git-path", "index"))
    index_path = index_rel if index_rel.is_absolute() else main / index_rel
    index_lock = index_path.with_name(index_path.name + ".lock")
    try:
        if index_lock.exists():
            raise SmokeError(f"cannot roll back while {index_lock} exists")
        if not tracked:
            for name in local:
                shutil.rmtree(main / name)
            emit(f"removed untracked {', '.join(f'{name}/' for name in local)}; nothing to commit")
            return
        with tempfile.TemporaryDirectory() as backup:
            backup_dir = Path(backup)
            moved: list[str] = []
            committed = False
            completed = False
            try:
                if index_path.exists():
                    shutil.copyfile(index_path, backup_dir / "index")
                for name in local:
                    shutil.move(main / name, backup_dir / name)
                    moved.append(name)
                for name in tracked:
                    if (main / name).exists() or _git(main, "ls-files", "--", name).strip():
                        _git(main, "add", "-A", "--", name)
                _git(main, "commit", "-q", "-m", "Remove seeded smoke scenarios", "--", *tracked)
                committed = True
                _git(main, "push", "origin", default)
                completed = True
            finally:
                if not completed:
                    if committed:
                        try:
                            _git(main, "reset", "--soft", "HEAD~1")
                        except SmokeError:
                            pass
                    if (backup_dir / "index").exists():
                        try:
                            _restore_index(backup_dir / "index", index_path)
                        except OSError:
                            pass
                    for name in moved:
                        target = main / name
                        if target.exists():
                            shutil.rmtree(target)
                        shutil.move(backup_dir / name, target)
        emit(f"rolled back {', '.join(f'{name}/' for name in present)}")
    except BaseException:
        if swapped:
            _restore_checkout(main, original, original_head, default)
        raise


SCAN_IGNORED = ("cache/",)


def scan(directory: Path) -> dict[str, int]:
    if not directory.is_dir():
        return {}
    found = {}
    for p in directory.rglob("*"):
        try:
            st = p.stat()
        except FileNotFoundError:
            continue  # Fovea's atomic writes rename temp files away mid-scan.
        name = p.relative_to(directory).as_posix()
        # `fovea list` refreshes cache/ itself; watching it would log each refresh as a state change.
        if stat.S_ISREG(st.st_mode) and not name.startswith(SCAN_IGNORED):
            found[name] = st.st_mtime_ns
    return found


def changed_files(before: Mapping[str, int], after: Mapping[str, int]) -> list[str]:
    return sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))


def append_entry(log: Path, stamp: str, files: Sequence[str], output: str) -> None:
    entry = f"=== {stamp} {' '.join(files)}\n{output.rstrip(chr(10))}\n\n"
    with log.open("a", encoding="utf-8") as fh:
        fh.write(entry)
    print(entry, end="", flush=True)


def watch(cfg: Config, interval: float) -> None:
    env = apply_env(cfg, os.environ)
    state = cfg.root / "state"
    log = cfg.root / WATCH_LOG
    log.parent.mkdir(parents=True, exist_ok=True)
    print(f"watching {state}; logging to {log} and here (Ctrl-C to stop)")
    before = scan(state)
    try:
        while True:
            time.sleep(interval)
            after = scan(state)
            files = changed_files(before, after)
            before = after
            if files:
                res = subprocess.run(["fovea", "list"], env=env, capture_output=True, text=True)
                append_entry(
                    log,
                    datetime.now().isoformat(timespec="seconds"),
                    files,
                    res.stdout + res.stderr,
                )
    except KeyboardInterrupt:
        pass


def canary(path: Path) -> str | None:
    """The longest line of the user's own CLAUDE.md: text no other instruction source would contain."""
    try:
        lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
    except (OSError, UnicodeDecodeError):
        return None
    longest = max(lines, key=len, default="")
    return longest[:CANARY_MAX] or None


def _sanitize_frontmatter(text: str) -> str:
    """Rewrite values OpenCode's fallback parser turns into block scalars."""
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or stripped == "" or re.match(r"^\s", line):
            lines.append(line)
            continue
        match = re.match(r"^([a-zA-Z_][a-zA-Z0-9_]*)\s*:\s*(.*)$", line)
        if match is None:
            lines.append(line)
            continue
        value = match.group(2).strip()
        if not value or value in {">", "|"} or value.startswith(("'", '"')):
            lines.append(line)
            continue
        try:
            if isinstance(yaml.safe_load(line), dict):
                lines.append(line)
                continue
        except yaml.YAMLError:
            pass
        if ":" not in value and not re.match(r"^[\[{].*[\]}]\s*\S", value):
            lines.append(line)
            continue
        lines.append(f"{match.group(1)}: |-")
        lines.append(f"  {value}")
    return "\n".join(lines)


def _frontmatter(path: Path) -> dict[str, object] | None:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    match = re.match(r"^---\r?\n(.*?)\r?\n---(?:\r?\n|$)", text, re.S)
    if match is None:
        return None
    raw = match.group(1)
    try:
        meta = yaml.safe_load(raw)
    except yaml.YAMLError:
        try:
            meta = yaml.safe_load(_sanitize_frontmatter(raw))
        except yaml.YAMLError:
            return None
    return meta if isinstance(meta, dict) else None


def _boolish(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value == 1:
            return True
        if value == 0:
            return False
        return None
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "yes", "on", "1"}:
            return True
        if normalized in {"false", "no", "off", "0"}:
            return False
    return None


def _parse_skill(skill_id: str, relative: str, path: Path) -> OwnerSkill | None:
    """Parse an OpenCode skill entry; None when OpenCode would not advertise it."""
    meta = _frontmatter(path)
    if meta is None:
        return None
    description = meta.get("description")
    if not isinstance(description, str):
        return None
    if "name" in meta and not isinstance(meta["name"], str):
        return None
    raw_name = meta.get("name")
    metadata = meta.get("metadata")
    autoinvoke = (
        _boolish(metadata.get("opencode/autoinvoke")) if isinstance(metadata, dict) else None
    )
    if autoinvoke is None:
        disable = _boolish(meta.get("disable-model-invocation"))
        autoinvoke = False if disable is True else None
    if autoinvoke is False:
        return None
    return OwnerSkill(skill_id, raw_name if raw_name is not None else skill_id, relative)


def _skill_candidates(root: Path) -> list[OwnerSkill]:
    """Skills OpenCode discovers and advertises under a skills root, in probe order."""
    found: list[tuple[str, str, Path]] = []
    ignored = {"node_modules", "venv", "__pycache__"}

    def walk(directory: Path, depth: int) -> None:
        try:
            entries = sorted(directory.iterdir(), key=lambda entry: entry.name)
        except OSError:
            return
        for entry in entries:
            if entry.name.startswith(".") or entry.name in ignored:
                continue
            if entry.is_file():
                if depth == 0 and entry.suffix == ".md":
                    found.append((entry.stem, entry.name, entry))
                continue
            skill = entry / "SKILL.md"
            if skill.is_file():
                relative = entry.relative_to(root).as_posix()
                found.append((entry.name, relative, skill))
            elif depth < 5:
                walk(entry, depth + 1)

    walk(root, 0)
    candidates: list[OwnerSkill] = []
    for skill_id, relative, path in sorted(found, key=lambda item: (item[0], item[1])):
        parsed = _parse_skill(skill_id, relative, path)
        if parsed is not None:
            candidates.append(parsed)
    return candidates


def agents_skill(home: Path, exclude: Collection[str] = ()) -> OwnerSkill | None:
    """Owner skill in ~/.agents/skills to probe for, skipping names Fovea provides."""
    root = home / ".agents" / "skills"
    if not root.is_dir():
        return None
    for skill in _skill_candidates(root):
        if skill.id in exclude or skill.name in exclude:
            continue
        return skill
    return None


def _fovea_skill_names(checkout: Path) -> set[str]:
    """Skill names `fovea install` exposes to OpenCode, which would collide with owner skills."""
    skills = checkout / "assets" / "skills"
    try:
        entries = list(skills.iterdir())
    except OSError:
        return set()
    names: set[str] = set()
    for entry in entries:
        path = entry / "SKILL.md"
        if not path.is_file():
            continue
        names.add(entry.name)
        meta = _frontmatter(path)
        if meta is not None and isinstance(meta.get("name"), str):
            names.add(meta["name"])
    return names


def verdict(output: str) -> bool | None:
    """The last YES or NO the agent printed; agents trail status lines after the answer."""
    for line in reversed(output.splitlines()):
        found = re.search(r"\b(YES|NO)\b", line.upper())
        if found:
            return found.group(1) == "YES"
    return None


def _probe(
    argv: list[str], cwd: Path, env: dict[str, str], timeout: float = 300
) -> tuple[int, str]:
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        # A timed-out probe must not orphan the children it spawned (e.g. the
        # --standalone OpenCode server); kill the whole process group.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            # A descendant outside the group (daemonized) still holds the pipes;
            # abandon them rather than hang past the timeout forever.
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        return 1, ""
    return proc.returncode, stdout


def _probe_agents(
    cfg: Config,
    question: str,
    run: ProbeRunner,
    environ: Mapping[str, str] | None,
) -> dict[str, bool | None]:
    """Ask each agent a yes/no question in the scratch repo under the smoke env.

    Without the plugin dir, so the probe's own session never lands in the smoke state."""
    repo = cfg.require_repo()
    cwd = resolve_layout(repo).work_dir
    env = apply_env(cfg, os.environ if environ is None else environ)
    for name in (*AGENT_SESSION_VARS, "CLAUDE_CODE_PLUGIN_DIRS"):
        env.pop(name, None)
    # OpenCode discovers project skills under $PWD, not the process cwd.
    env["PWD"] = str(cwd)
    probes = {
        "claude": ["claude", "-p", question, "--model", "haiku"],
        "opencode": ["opencode", "run", "--standalone", question],
    }
    results: dict[str, bool | None] = {}
    for agent, argv in probes.items():
        code, output = run(argv, cwd, env)
        results[agent] = verdict(output) if code == 0 else None
    return results


def check(
    cfg: Config, line: str, run: ProbeRunner = _probe, environ: Mapping[str, str] | None = None
) -> dict[str, bool | None]:
    question = (
        "Without using any tools, answer from your system prompt and instructions only: "
        f"do they contain this exact text? {line!r} Reply YES or NO only."
    )
    return _probe_agents(cfg, question, run, environ)


def check_skill(
    cfg: Config,
    skill: str | OwnerSkill,
    run: ProbeRunner = _probe,
    environ: Mapping[str, str] | None = None,
) -> dict[str, bool | None]:
    if isinstance(skill, OwnerSkill) and skill.name != skill.id:
        target = f"with ID {skill.id!r} or name {skill.name!r}"
    else:
        name = skill.id if isinstance(skill, OwnerSkill) else skill
        target = f"named {name!r}"
    question = (
        "Without using any tools, answer from your system prompt and instructions only: "
        f"do they list an available skill {target}? Reply YES or NO only."
    )
    return _probe_agents(cfg, question, run, environ)


def run_check(cfg: Config) -> int:
    refuse_inherited_instructions(cfg.require_repo())
    stale = stale_daemon(cfg, os.environ)
    if stale is not None:
        pid = f" PID {stale.pid}" if stale.pid is not None else ""
        print(
            f"smoke Claude daemon{pid} is running from before the last reset; run scripts/smoke reset"
        )
        return 1
    home = Path.home()
    line = canary(home / ".claude" / "CLAUDE.md")
    skill = agents_skill(home, _fovea_skill_names(cfg.checkout))
    if line is None and skill is None:
        print("no ~/.claude/CLAUDE.md or ~/.agents skill to leak; nothing to probe")
        return 0
    clean = True
    failed = "probe failed (logged in?)"
    if line is not None:
        labels = {False: "clean", True: "LOADS ~/.claude/CLAUDE.md", None: failed}
        for agent, leak in check(cfg, line).items():
            print(f"{agent}: {labels[leak]}")
            clean = clean and leak is False
    if skill is not None:
        labels = {False: "clean", True: f"LOADS ~/.agents/skills/{skill.path}", None: failed}
        for agent, leak in check_skill(cfg, skill).items():
            print(f"{agent} (~/.agents/skills/{skill.path}): {labels[leak]}")
            clean = clean and leak is False
    return 0 if clean else 1


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="scripts/smoke", description=__doc__.splitlines()[0])
    p.add_argument("--checkout", required=True, type=Path, help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("reset", help="Wipe smoke state, reinstall Fovea, clean the scratch repo")
    sub.add_parser("env", help='Print exports for eval "$(scripts/smoke env)"')
    s = sub.add_parser("seed", help="Open N scratch issues from templates")
    s.add_argument("n", type=int)
    sub.add_parser(
        "rollback",
        help="Delete smoke/ and tests/ from the scratch repo's default branch and push",
    )
    sub.add_parser(
        "check",
        help="Fail if a smoke-shell agent loads your ~/.claude/CLAUDE.md or ~/.agents skill",
    )
    w = sub.add_parser("watch", help="Log and print `fovea list` on every state change")
    w.add_argument("--interval", type=float, default=1.0)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    cfg = load_config(os.environ, args.checkout.resolve())
    try:
        if args.command == "env":
            print(env_script(cfg, os.environ))
        elif args.command == "reset":
            reset(cfg)
        elif args.command == "seed":
            seed(cfg, args.n)
        elif args.command == "rollback":
            rollback(cfg)
        elif args.command == "check":
            return run_check(cfg)
        elif args.command == "watch":
            watch(cfg, args.interval)
    except SmokeError as exc:
        print(f"smoke: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
