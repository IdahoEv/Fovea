"""Smoke-run harness: isolated env, state reset, scratch issues, and a `fovea list` change log.

Run through `scripts/smoke`, which supplies `--checkout`.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

TEMPLATES_DIR = Path(__file__).resolve().parent / "smoke_templates"
ISOLATED = (("XDG_STATE_HOME", "state"), ("XDG_CONFIG_HOME", "config"), ("CLAUDE_CONFIG_DIR", "claude"))
BIN = "bin"
WATCH_LOG = "watch.log"

Template = tuple[str, str]
IssueRunner = Callable[[list[str], Path, str], str]


class SmokeError(Exception):
    pass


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
    targets = [root / sub for _, sub in ISOLATED] + [root / BIN]
    for target in targets:
        if not target.resolve().is_relative_to(root) or target.resolve() == root:
            raise SmokeError(f"refusing to wipe {target}: outside the smoke root")
    return targets


def wipe_state(cfg: Config) -> None:
    for target in wipe_targets(cfg):
        shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True)
    _seed_claude(cfg)


def _seed_claude(cfg: Config) -> None:
    """Skip onboarding and trust the scratch repo's parent, where its sibling worktrees land."""
    projects = {}
    if cfg.repo is not None:
        for p in {cfg.repo.parent, cfg.repo.parent.resolve()}:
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
        ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], cwd=repo, capture_output=True, text=True
    )
    if res.returncode == 0 and "/" in res.stdout:
        return res.stdout.strip().split("/", 1)[1]
    for name in ("main", "master"):
        if subprocess.run(["git", "rev-parse", "--verify", "-q", name], cwd=repo, capture_output=True).returncode == 0:
            return name
    raise SmokeError(f"cannot tell the default branch of {repo}")


def _worktrees(repo: Path) -> list[Path]:
    lines = _git(repo, "worktree", "list", "--porcelain").splitlines()
    return [Path(line.removeprefix("worktree ")).resolve() for line in lines if line.startswith("worktree ")]


def refuse_checkout_repo(repo: Path, checkout: Path) -> None:
    if checkout.resolve() in _worktrees(repo):
        raise SmokeError(f"refusing scratch repo {repo}: it holds this checkout")


def clean_scratch(repo: Path) -> list[str]:
    """Remove every worktree but the main one and every local branch but the default; return what went."""
    removed: list[str] = []
    main = Path(_git(repo, "rev-parse", "--show-toplevel")).resolve()
    for path in _worktrees(repo):
        if path != main:
            _git(repo, "worktree", "remove", "--force", str(path))
            removed.append(f"worktree {path}")
    _git(repo, "worktree", "prune")
    default = _default_branch(repo)
    if _git(repo, "branch", "--show-current") != default:
        _git(repo, "switch", "-q", default)
    for branch in _git(repo, "branch", "--format=%(refname:short)").split():
        if branch != default:
            _git(repo, "branch", "-D", branch)
            removed.append(f"branch {branch}")
    return removed


def reset(cfg: Config) -> None:
    repo = cfg.require_repo()
    refuse_checkout_repo(repo, cfg.checkout)
    wipe_state(cfg)
    env = apply_env(cfg, os.environ)
    fovea = cfg.checkout / ".venv" / "bin" / "fovea"
    res = subprocess.run([str(fovea), "install", "--yes", "--bin-dir", str(cfg.root / BIN)], env=env)
    if res.returncode != 0:
        raise SmokeError(f"fovea install exited {res.returncode}")
    for name in clean_scratch(repo):
        print(f"removed {name}")
    print(f"reset {cfg.root}; open new shells with: eval \"$(scripts/smoke env)\"")


def load_templates(directory: Path = TEMPLATES_DIR) -> list[Template]:
    """Each template is markdown whose first line is `# <issue title>`."""
    templates = []
    for path in sorted(directory.glob("*.md")):
        first, _, body = path.read_text(encoding="utf-8").partition("\n")
        templates.append((first.removeprefix("#").strip(), body.strip() + "\n"))
    return templates


def issue_specs(n: int, templates: Sequence[Template], stamp: str) -> list[Template]:
    if not templates:
        raise SmokeError("no issue templates")
    return [
        (f"{templates[i % len(templates)][0]} [smoke {stamp}.{i + 1}]", templates[i % len(templates)][1])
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
    repo = cfg.require_repo()
    specs = issue_specs(n, load_templates() if templates is None else templates, stamp or time.strftime("%H%M%S"))
    for title, body in specs:
        emit(run(["gh", "issue", "create", "--title", title, "--body-file", "-"], repo, body))


def scan(directory: Path) -> dict[str, int]:
    if not directory.is_dir():
        return {}
    found = {}
    for p in directory.rglob("*"):
        try:
            st = p.stat()
        except FileNotFoundError:
            continue  # Fovea's atomic writes rename temp files away mid-scan.
        if stat.S_ISREG(st.st_mode):
            found[p.relative_to(directory).as_posix()] = st.st_mtime_ns
    return found


def changed_files(before: Mapping[str, int], after: Mapping[str, int]) -> list[str]:
    return sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))


def append_entry(log: Path, stamp: str, files: Sequence[str], output: str) -> None:
    with log.open("a", encoding="utf-8") as fh:
        fh.write(f"=== {stamp} {' '.join(files)}\n{output.rstrip(chr(10))}\n\n")


def watch(cfg: Config, interval: float) -> None:
    env = apply_env(cfg, os.environ)
    state = cfg.root / "state" / "fovea"
    log = cfg.root / WATCH_LOG
    log.parent.mkdir(parents=True, exist_ok=True)
    print(f"watching {state}; logging to {log} (Ctrl-C to stop)")
    before = scan(state)
    try:
        while True:
            time.sleep(interval)
            after = scan(state)
            files = changed_files(before, after)
            before = after
            if files:
                res = subprocess.run(["fovea", "list"], env=env, capture_output=True, text=True)
                append_entry(log, datetime.now().isoformat(timespec="seconds"), files, res.stdout + res.stderr)
    except KeyboardInterrupt:
        pass


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="scripts/smoke", description=__doc__.splitlines()[0])
    p.add_argument("--checkout", required=True, type=Path, help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("reset", help="Wipe smoke state, reinstall Fovea, clean the scratch repo")
    sub.add_parser("env", help='Print exports for eval "$(scripts/smoke env)"')
    s = sub.add_parser("seed", help="Open N scratch issues from templates")
    s.add_argument("n", type=int)
    w = sub.add_parser("watch", help="Log `fovea list` on every state change")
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
        elif args.command == "watch":
            watch(cfg, args.interval)
    except SmokeError as exc:
        print(f"smoke: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
