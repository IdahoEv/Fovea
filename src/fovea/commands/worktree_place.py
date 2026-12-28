"""Where a new worktree goes: whether Fovea lays this repo out, and what the directory is called."""

from __future__ import annotations

from pathlib import Path

from fovea.adapters.worktree import git
from fovea.commands.settings_resolver import SettingsResolver
from fovea.contracts import NamingContext
from fovea.lifecycle import workstream as workstream_lc
from fovea.record import paths, query
from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import explain_key
from fovea.ui.names import surface_name

_NAMING_KEYS = ("naming.worktree.template", "naming.worktree.form", "naming.branch.template")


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


def directory_name(main: Path, branch: str) -> str:
    """The sibling directory for `branch`: rendered from custom naming settings, else the branch itself."""
    ctx = _settings(main)
    rendered = surface_name("worktree", NamingContext(slug=branch), ctx) if _custom_naming(ctx) else ""
    return rendered or branch.replace("/", "-")
