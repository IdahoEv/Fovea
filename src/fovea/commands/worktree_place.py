"""Where a new worktree goes, what its directory is called, and which included files it gets."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from fovea.adapters.worktree import git
from fovea.commands.settings_resolver import SettingsResolver
from fovea.contracts import NamingContext
from fovea.lifecycle import workstream as workstream_lc
from fovea.record import paths, query
from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import explain_key
from fovea.ui.names import surface_name

_NAMING_KEYS = ("naming.worktree.template", "naming.worktree.form", "naming.branch.template", "naming.base")


def _settings(main: Path) -> SettingsContext:
    # The base branch is left out: a repo Fovea doesn't use may have none to read.
    return SettingsResolver().settings_for(main, include_base=False)


def _custom_naming(ctx: SettingsContext) -> bool:
    winners = (explain_key(key, ctx)[0] for key in _NAMING_KEYS)
    return any(winner is not None and winner.layer != "D" for winner in winners)


def fovea_used(main: Path) -> bool:
    ctx = _settings(main)
    if any(layer.code in ("R", "P") for layer in ctx.layers) or _custom_naming(ctx):
        return True
    repo = workstream_lc.repo_of(main)
    if any(entry.get("repo") == repo for entry in query.list_index()):
        return True
    return any(paths.workstream_path(wt.path).is_file() for wt in git.list_worktrees(main, git_dirs=False))


def _loose(text: str) -> str:
    return re.sub(r"[\s_/-]", "-", text)


def _strip_affixes(branch: str, ctx: SettingsContext) -> str:
    """The `{desc}` part of a branch that already follows the template, so it isn't decorated twice."""
    for key in ("naming.worktree.template", "naming.branch.template", "naming.base"):
        winner = explain_key(key, ctx)[0]
        if winner is None or winner.layer == "D":
            continue
        parts = re.split(r"\{desc(?::\w+)?\}", str(winner.value), maxsplit=1)
        if len(parts) != 2:
            return branch
        prefix, suffix = parts
        wrapped = (
            len(branch) > len(prefix + suffix)
            and _loose(branch).startswith(_loose(prefix))
            and _loose(branch).endswith(_loose(suffix))
        )
        return branch[len(prefix) : len(branch) - len(suffix)] if wrapped else branch
    return branch


def directory_name(main: Path, branch: str) -> str:
    """The sibling directory for `branch`: rendered from custom naming settings, else the branch itself."""
    ctx = _settings(main)
    plain = branch.replace("/", "-")
    if not _custom_naming(ctx):
        return plain
    rendered = surface_name("worktree", NamingContext(slug=_strip_affixes(branch, ctx)), ctx)
    # A template that drops the branch name would send every branch to one directory.
    if rendered == surface_name("worktree", NamingContext(slug=""), ctx):
        return plain
    return rendered or plain


def copy_included(main: Path, target: Path) -> list[str]:
    done: list[str] = []
    for rel in git.worktree_includes(main):
        if rel.startswith(".claude/worktrees/") or (target / rel).exists():
            continue
        (target / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(main / rel, target / rel, follow_symlinks=False)
        done.append(f"copy: {rel}")
    return done
