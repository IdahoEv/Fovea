"""`fovea install` / `fovea uninstall`: OpenCode wrappers and delegation config, Codex and agy
skill pointers, hooks and sandbox allowlisting, the `wm` shim, Claude plugin guidance — never
overwriting a file Fovea didn't write."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from fovea.commands import runtime
from fovea.install import agy, assets, codex, herdr, shims
from fovea.install import opencode as oc
from fovea.install import plan as install_plan
from fovea.record import paths, query


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    inst = subparsers.add_parser("install", help="Write agent wrappers and delegation config, and the wm shim")
    inst.add_argument("--yes", action="store_true", help="Apply OpenCode delegation config changes without asking")
    inst.add_argument("--bin-dir", default=str(Path.home() / ".local" / "bin"), help="Where to write the wm shim")
    inst.add_argument("--agy-dir", default=None, help="agy config dir (default ~/.gemini/config)")
    inst.add_argument("--dry-run", action="store_true", help="Show what would be written")
    inst.add_argument("--check", action="store_true", help="Only check that entry points avoid version-manager shims")
    uninst = subparsers.add_parser("uninstall", help="Remove exactly what fovea install wrote")
    del uninst


def manifest_path() -> Path:
    return paths.state_root() / "install-manifest.json"


def _repo_git_dirs(state: Path, clone: Path) -> list[str]:
    dirs = {str(k) for k in query.read_projects(state).get("projects", {}) if Path(str(k)).is_dir()}
    for entry in query.list_index(state):
        place = entry.get("path")
        gitdir = paths.git_dir(place) if isinstance(place, str) and place else None
        if gitdir is not None:
            dirs.add(str(paths.common_dir(gitdir)))
    clone_gitdir = paths.git_dir(clone)
    if clone_gitdir is not None:
        dirs.add(str(paths.common_dir(clone_gitdir)))
    return sorted(dirs)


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
    print(f"Sandbox allowlist: Codex writable_roots and agy permission grants cover state root {state}")
    print("  and each known repo's git dir. agy launches also need `--add-dir` for those paths (terminal sandbox).")
    print("  Rerun `fovea install` after Fovea registers a new repo so its git dir joins the allowlist.")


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
    actions = install_plan.plan(
        clone=clone,
        opencode_dir=opencode_dir,
        codex_dir=codex.config_dir(),
        agy_dir=agy.config_dir(args.agy_dir),
        bin_dir=Path(args.bin_dir).expanduser().resolve(),
        interpreter=interpreter,
        herdr_dir=herdr.config_dir(),
        state_root=paths.state_root(),
        repo_git_dirs=_repo_git_dirs(paths.state_root(), clone),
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
    config_changes += [f"{a.path} [{a.key}] += {a.value!r}" for a in actions if a.kind in ("toml-roots", "json-roots")]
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
    for pending in outcome.hooks_pending:
        print(f"not registered: {pending}")
    if outcome.hooks_changed:
        print("Codex runs new hooks only once trusted: open Codex and approve them with /hooks.")
    _guidance(clone)
    return 0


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
