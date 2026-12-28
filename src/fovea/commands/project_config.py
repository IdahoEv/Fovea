"""`fovea project-config`: resolve repo/overlay config files and scaffold the personal project overlay."""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from fovea.adapters.worktree import git
from fovea.commands import runtime
from fovea.install import assets
from fovea.record import paths
from fovea.settings.layers import project_dir

KINDS = ("agents", "commands", "skills")


class ProjectConfigError(Exception):
    pass


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("project-config", help="Find, list, and scaffold per-project config files")
    sub = p.add_subparsers(dest="project_config_cmd", required=True)
    find = sub.add_parser("find", help="Print <path><TAB><repo|overlay> for a project config file")
    find.add_argument("name")
    find.add_argument("--dir", default=".")
    lst = sub.add_parser("list", help="List personal overlay agent, command, and skill files")
    lst.add_argument("kind", nargs="?", choices=KINDS)
    lst.add_argument("--dir", default=".")
    init = sub.add_parser("init", help="Scaffold missing overlay templates and asset directories")
    init.add_argument("--dir", default=".")


def _checkout_root(directory: Path) -> str:
    top = git.toplevel(directory)
    if top:
        return top
    if not git.is_bare(directory):
        return ""
    return git.main_worktree(directory)


def _overlay_from_top(top: str) -> Path | None:
    if not top:
        return None
    gitdir = paths.git_dir(top)
    if gitdir is None:
        return None
    return project_dir(paths.repo_slug(gitdir))


def _overlay_root(directory: Path) -> Path | None:
    return _overlay_from_top(_checkout_root(directory))


def _safe_name(name: str) -> Path:
    rel = Path(name)
    if not name or rel.is_absolute() or ".." in rel.parts:
        raise ProjectConfigError(f"invalid config name: {name!r}")
    return rel


def find_doc(directory: Path, name: str) -> tuple[Path, str] | None:
    rel = _safe_name(name)
    top = _checkout_root(directory)
    if top:
        root = Path(top).resolve()
        candidate = Path(top) / ".claude" / rel
        if candidate.is_file() and candidate.resolve().is_relative_to(root):
            return candidate, "repo"
    overlay = _overlay_from_top(top)
    if overlay is not None:
        for candidate in (overlay / rel, overlay / "claude" / rel):
            if candidate.is_file():
                return candidate, "overlay"
    return None


def _bases(overlay: Path) -> list[Path]:
    bases = [overlay]
    legacy = overlay / "claude"
    if legacy.is_dir():
        bases.append(legacy)
    return bases


def list_overlay_files(overlay: Path, kind: str = "") -> list[Path]:
    out: list[Path] = []
    for chosen in ([kind] if kind else list(KINDS)):
        found: list[Path] = []
        for base in _bases(overlay):
            folder = base / chosen
            if not folder.is_dir():
                continue
            if chosen == "agents":
                found += [
                    p for p in folder.rglob("*.md")
                    if p.is_file() and not any(part.startswith(".") for part in p.relative_to(folder).parts)
                ]
            elif chosen == "commands":
                found += [p for p in folder.glob("*.md") if p.is_file() and not p.name.startswith(".")]
            else:
                top = sorted(p for p in folder.glob("*.md") if p.is_file() and not p.name.startswith("."))
                nested = sorted(
                    p for p in folder.glob("*/SKILL.md")
                    if p.is_file() and not p.parent.name.startswith(".")
                )
                found += [*top, *nested]
        if chosen == "skills":
            out += found
        else:
            out += sorted(found)
    return out


def init_overlay(directory: Path) -> list[tuple[str, Path]]:
    top_str = _checkout_root(directory)
    if not top_str:
        raise ProjectConfigError("not inside a git repo")
    overlay = _overlay_from_top(top_str)
    if overlay is None:
        raise ProjectConfigError("no parseable 'origin' remote — can't key the overlay")
    top = Path(top_str).resolve()
    target = overlay.resolve(strict=False)
    if target == top or top in target.parents:
        raise ProjectConfigError("overlay path is inside the repository checkout")
    for kind in KINDS:
        (overlay / kind).mkdir(parents=True, exist_ok=True)
    results: list[tuple[str, Path]] = []
    templates = assets.asset("assets", "prompts", "templates")
    if templates.is_dir():
        for template in sorted(templates.iterdir()):
            if not template.is_file():
                continue
            dest = overlay / template.name
            existing = next(
                (
                    base / template.name
                    for base in _bases(overlay)
                    if (base / template.name).exists() or (base / template.name).is_symlink()
                ),
                None,
            )
            if existing is not None:
                results.append(("exists", existing))
            else:
                shutil.copy2(template, dest)
                results.append(("created", dest))
    return results


def handle(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    try:
        if args.project_config_cmd == "find":
            found = find_doc(directory, args.name)
            if found is None:
                return 1
            path, source = found
            print(f"{path}\t{source}")
            return 0
        if args.project_config_cmd == "list":
            overlay = _overlay_root(directory)
            if overlay is not None:
                for path in list_overlay_files(overlay, args.kind or ""):
                    print(path)
            return 0
        for status, path in init_overlay(directory):
            print(f"{status:<8} {path}")
        return 0
    except ProjectConfigError as exc:
        return runtime.fail(str(exc))
