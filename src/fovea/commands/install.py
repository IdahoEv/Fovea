"""`fovea install` / `fovea uninstall`: OpenCode wrappers and delegation config, Codex and agy
skill pointers, hooks and sandbox allowlisting, the `wm` shim, Claude plugin guidance — never
overwriting a file Fovea didn't write."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from fovea.commands import runtime
from fovea.install import agy, assets, codex, herdr, shims
from fovea.install import opencode as oc
from fovea.install import plan as install_plan
from fovea.record import paths
from fovea.settings.layers import config_root, load_context
from fovea.settings.resolve import resolve


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    inst = subparsers.add_parser("install", help="Write agent wrappers and delegation config, and the wm shim")
    inst.add_argument("--yes", action="store_true", help="Apply OpenCode delegation config changes without asking")
    inst.add_argument("--bin-dir", default=str(Path.home() / ".local" / "bin"), help="Where to write the wm shim")
    inst.add_argument("--agy-dir", default=None, help="agy config dir (default ~/.gemini/config)")
    inst.add_argument(
        "--agy-cli-dir", default=None, help="agy CLI data dir (default ~/.gemini/antigravity-cli)"
    )
    inst.add_argument(
        "--repo", action="append", default=[], metavar="PATH",
        help=(
            "Repo checkout whose git dir joins the sandbox allowlist for this install run (repeatable; "
            "put persistent repos in config install.repos)"
        ),
    )
    inst.add_argument("--dry-run", action="store_true", help="Show what would be written")
    inst.add_argument("--check", action="store_true", help="Only check that entry points avoid version-manager shims")
    uninst = subparsers.add_parser("uninstall", help="Remove exactly what fovea install wrote")
    del uninst


def manifest_path() -> Path:
    return config_root() / "install-manifest.json"


_GIT_COMMON_DIRS = (
    ("info",),
    ("objects",),
    ("objects", "pack"),
    ("objects", "info"),
    ("refs",),
    ("refs", "heads"),
    ("refs", "tags"),
)


def _real_git_layout(root: Path) -> bool:
    for parts in _GIT_COMMON_DIRS:
        node = root
        for part in parts:
            node = node / part
            if node.is_symlink() or not node.is_dir():
                return False
    return not any((root / name).is_symlink() for name in ("HEAD", "config", "info/exclude"))


def _real_git_common_dir(resolved: Path) -> bool:
    """Git's own layout, beyond the three markers a fake repo can forge in seconds.

    The name check is load-bearing: a sensitive directory itself (never `.git`-shaped)
    must not qualify however complete its forged contents are."""
    if resolved.name != ".bare" and not resolved.name.endswith(".git"):
        return False
    # A common dir never redirects; a commondir file belongs to a linked worktree's gitdir.
    if (resolved / "commondir").exists() or (resolved / "commondir").is_symlink():
        return False
    if not _real_git_layout(resolved):
        return False
    try:
        head = (resolved / "HEAD").read_text(encoding="utf-8").strip()
        config = (resolved / "config").read_text(encoding="utf-8")
    except OSError:
        return False
    if head.startswith("ref:"):
        ref = head.partition(":")[2].strip()
        if (
            not ref.startswith("refs/")
            or ".." in ref
            or ref.endswith(("/", ".lock"))
            or any(ch in ref for ch in " ~^:?*[\\")
        ):
            return False
    elif len(head) not in (40, 64) or any(ch not in "0123456789abcdefABCDEF" for ch in head):
        return False
    section = ""
    for raw in config.splitlines():
        line = raw.strip()
        if line.startswith("["):
            section = line.lower()
        elif section == "[core]" and "=" in line:
            key, _, value = line.partition("=")
            if key.strip().lower() == "repositoryformatversion" and value.strip() in ("0", "1"):
                return True
    return False


def _valid_common_dir(candidate: Path) -> Path | None:
    """A canonical git common dir outside home/root, never a symlink redirect.

    A repo's `.git`/`commondir` files are writable by a sandboxed agent, so they must never
    flow unvalidated into sandbox writable roots."""
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return None
    if resolved != candidate:
        return None
    if resolved == Path.home() or str(resolved) == resolved.anchor:
        return None
    return resolved if _real_git_common_dir(resolved) else None


def _worktree_common_dir(place: str | Path) -> Path | None:
    """The common dir a registered repo checkout owns, rejecting redirects to unrelated repos.

    A `.git` directory is its own common dir. A `.git` file must name a gitdir under
    `<common>/worktrees/` whose `gitdir` file points back at this worktree's `.git`."""
    worktree = Path(place).expanduser()
    try:
        worktree = worktree.resolve()
    except (OSError, RuntimeError):
        return None
    if not worktree.is_dir():
        return None
    dot_git = worktree / ".git"
    if dot_git.is_symlink():
        return None
    if dot_git.is_dir():
        return _valid_common_dir(dot_git)
    if not dot_git.is_file():
        return None
    gitdir = paths.git_dir(worktree)
    if gitdir is None:
        return None
    common = _valid_common_dir(paths.common_dir(gitdir))
    if common is None or gitdir.parent != common / "worktrees":
        return None
    try:
        backlink = Path((gitdir / "gitdir").read_text(encoding="utf-8").strip())
    except OSError:
        return None
    if not backlink.is_absolute():
        backlink = gitdir / backlink
    try:
        if backlink.resolve() != dot_git.resolve():
            return None
    except (OSError, RuntimeError):
        return None
    return common


def _configured_repos() -> tuple[list[str], str]:
    """Repos the owner listed in `install.repos` (user layer only), or a config problem."""
    ctx = load_context()
    user = next((layer for layer in ctx.layers if layer.code == "U"), None)
    if user is None:
        return [], ""
    if user.parse_error:
        return [], (
            f"cannot read install.repos from {user.file}: {user.parse_error}; "
            "keeping existing allowlist grants"
        )
    if "install.repos" in user.values:
        raw = user.values["install.repos"]
        if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
            return [], (
                f"install.repos in {user.file} must be a list of paths; "
                "keeping existing allowlist grants"
            )
    value = resolve("install.repos", ctx, [])
    if not isinstance(value, list):
        return [], f"install.repos in {user.file} must be a list of paths; keeping existing allowlist grants"
    return [item for item in value if isinstance(item, str)], ""


def _safe_state_root() -> tuple[Path | None, str]:
    raw = paths.state_root_source()
    try:
        resolved = raw.resolve()
    except (OSError, RuntimeError):
        return None, f"cannot resolve state root {raw}"
    if resolved != raw.absolute():
        return None, f"state root {raw} is a symlink"
    home = Path.home().resolve()
    if resolved == home or str(resolved) == resolved.anchor or home.is_relative_to(resolved):
        return None, f"state root {raw} is home, root, or an ancestor of home"
    return resolved, ""


def _repo_git_dirs(clone: Path, repos: Sequence[str | Path]) -> tuple[list[str], list[str]]:
    dirs: set[str] = set()
    rejected: list[str] = []
    for place in (clone, *repos):
        common = _worktree_common_dir(place)
        if common is not None:
            dirs.add(str(common))
        elif place != clone:
            rejected.append(str(place))
    return sorted(dirs), list(dict.fromkeys(rejected))


def _confirm(changes: list[str]) -> bool:
    if not sys.stdin.isatty():
        return False
    print("Fovea setup needs these config changes:")
    for change in changes:
        print(f"  {change}")
    return input("Apply them? [y/N] ").strip().lower() in ("y", "yes")


def _guidance(clone: Path) -> None:
    state = paths.state_root()
    print()
    print("Claude Code: load the plugin from this clone by adding to ~/.claude/settings.json:")
    print(f'  "env": {{"CLAUDE_CODE_PLUGIN_DIRS": "{clone}"}}')
    print(f"  (or try it once with `claude --plugin-dir={clone}`). Commands appear as /fovea:<name>.")
    print('Claude Code statusline: add to ~/.claude/settings.json:')
    print('  "statusLine": {"type": "command", "command": "fovea statusline", "refreshInterval": 5}')
    print("agy statusline: set in ~/.gemini/antigravity-cli/settings.json:")
    print('  "statusLine": {"type": "command", "command": "fovea statusline --tool agy", "enabled": true}')
    print("Codex statusline: needs Codex 0.171.0 or later; start a new Codex session to see it.")
    print("  If Codex draws none, set ui.herdr.codex-statusline: both to keep the herdr footer.")
    print(f"Sandbox allowlist: Codex writable_roots and agy permission grants cover state root {state}")
    print(f"  and the git dirs of this clone and repos in install.repos ({config_root() / 'config.yaml'}) or --repo.")
    print("  agy launches also need `--add-dir` for those paths (terminal sandbox).")
    print("  Rerun `fovea install` after changing install.repos; it reconciles grants to that list,")
    print("  and --repo entries apply only to the run that passes them.")


def _warn(warnings: list[str]) -> None:
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)


def handle_install(args: argparse.Namespace) -> int:
    clone = assets.clone_root()
    search_path = shims.installed_search_path(os.environ)
    shim_warnings = shims.shim_warnings(search_path, clone)
    _warn(shim_warnings)
    if args.check:
        return 1 if shim_warnings else 0
    interpreter, fallback_warning = shims.wm_interpreter(search_path, sys.executable)
    _warn([fallback_warning] if fallback_warning else [])
    opencode_dir = oc.config_dir().expanduser().resolve()
    configured_repos, config_problem = _configured_repos()
    if config_problem:
        _warn([config_problem])
    repo_git_dirs, rejected_repos = _repo_git_dirs(clone, [*configured_repos, *args.repo])
    state_root, state_root_problem = _safe_state_root()
    if state_root_problem:
        _warn([f"refusing sandbox allowlist: {state_root_problem}; use a real state directory and rerun"])
    _warn([
        f"not allowlisted: {path} (not a repo checkout root Fovea can verify)" for path in rejected_repos
    ])
    actions = install_plan.plan(
        clone=clone,
        opencode_dir=opencode_dir,
        codex_dir=codex.config_dir(),
        agy_dir=agy.config_dir(args.agy_dir),
        bin_dir=Path(args.bin_dir).expanduser().resolve(),
        interpreter=interpreter,
        herdr_dir=herdr.config_dir(),
        state_root=state_root,
        claude_settings_path=Path.home() / ".claude" / "settings.json",
        repo_git_dirs=repo_git_dirs,
        agy_cli_dir=agy.cli_dir(args.agy_cli_dir),
        reconcile_repos=not config_problem,
    )
    if args.dry_run:
        for action in actions:
            detail = action.target or (f"{action.key} = {action.value!r}" if action.key else "")
            print(f"{action.kind:8} {action.path}" + (f"  -> {detail}" if detail else ""))
        return 0
    manifest = install_plan.load_manifest(manifest_path())
    clash_list = install_plan.clashes(actions, manifest)
    if clash_list:
        for clash in clash_list:
            print(f"clash: {clash}", file=sys.stderr)
        print("Nothing written. Move or delete the files above (for example a dotfiles copy) and rerun.", file=sys.stderr)
        return 1
    config_changes = [f"{a.key} = {a.value!r}" for a in actions if a.kind == "config"]
    allowlist_actions = [a for a in actions if a.kind in ("toml-roots", "json-roots")]
    config_changes += install_plan.allowlist_pending(allowlist_actions, manifest)
    config_changes += install_plan.statusline_pending(
        [a for a in actions if a.kind == "toml-statusline"], manifest
    )
    approve = bool(args.yes) or (bool(config_changes) and _confirm(config_changes))
    outcome = install_plan.apply(actions, manifest_path(), approve_config=approve)
    for path in outcome.written:
        print(f"wrote: {path}")
    for pending in outcome.config_pending:
        print(f"not applied (needs approval): {pending}")
    if outcome.config_pending:
        print("Review commands on OpenCode stay unavailable until these are set; rerun with --yes to apply.")
    for pending in outcome.allowlist_pending:
        print(f"not applied (needs approval): {pending}")
    if outcome.allowlist_pending:
        print("Sandboxed Codex/agy runs stay blocked until the allowlist is set; rerun with --yes to apply.")
    for pending in outcome.allowlist_unusable:
        print(f"not editable: {pending}")
    if approve and outcome.allowlist_unusable:
        print("Sandboxed Codex/agy runs stay blocked until those files are fixed by hand.")
    for pending in outcome.statusline_pending:
        print(f"not applied (needs approval): {pending}")
    for pending in outcome.statusline_unusable:
        print(f"Codex statusline not set: {pending}")
    for pending in outcome.hooks_pending:
        print(f"not registered: {pending}")
    if outcome.hooks_changed:
        print("Codex runs new hooks only once trusted: open Codex and approve them with /hooks.")
    _guidance(clone)
    if state_root_problem and not args.dry_run:
        return 1
    return 1 if approve and outcome.allowlist_unusable else 0


def handle_uninstall(args: argparse.Namespace) -> int:
    del args
    path = manifest_path()
    if not path.is_file():
        return runtime.fail(f"no install manifest at {path}; nothing to remove")
    outcome = install_plan.uninstall(path)
    for removed in outcome.written:
        print(f"removed: {removed}")
    for skipped in outcome.skipped:
        print(f"kept: {skipped}")
    if outcome.hooks_changed:
        print("Codex trusts hooks by position and some of yours moved: approve them with /hooks.")
    return 0 if not outcome.skipped else 1
