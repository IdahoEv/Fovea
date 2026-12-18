"""Settings resolution for one command: each file, base branch and folder is read at most once."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from fovea.adapters.worktree import git
from fovea.lifecycle.context import settings_for as folder_settings
from fovea.record import paths
from fovea.settings.layers import (
    LayerData,
    SettingsContext,
    load_context,
    load_file_layer,
    load_yaml_with_lines,
)

REPO_CONFIG = ".fovea/config.yaml"


class SettingsResolver:
    """Create one per command. It must not outlive the command, because files and refs change."""

    def __init__(
        self,
        *,
        calling_tool: str = "",
        repo_slug: str = "",
        xdg_config_home: str | Path | None = None,
        base_ref: str = "",
        base_config_path: str | None = None,
    ) -> None:
        self._calling_tool = calling_tool
        self._repo_slug = repo_slug
        self._xdg_config_home = xdg_config_home
        self._base_ref = base_ref
        self._base_config_path = base_config_path
        self._layers: dict[tuple[Path, str], LayerData | None] = {}
        self._bases: dict[tuple[Path, str], LayerData | None | git.BaseRefError] = {}
        self._default_branches: dict[Path, str] = {}
        self._contexts: dict[tuple[Path | None, bool], SettingsContext] = {}

    def settings_for(
        self, cwd: str | Path, *, worktree: Path | None = None, include_base: bool = True
    ) -> SettingsContext:
        """Without `include_base` no git runs and base-branch requirements are missing, so the result must
        not decide whether work is ready or allowed to merge."""
        # A deleted worktree sits inside its project's bare repository, whose settings are not its own.
        wt = worktree or (paths.find_worktree_root(cwd) if Path(cwd).exists() else None)
        key = (wt, include_base)
        if key not in self._contexts:
            if include_base:
                ctx = replace(self.settings_for(cwd, worktree=wt, include_base=False), base_repo_layer=self._base(wt))
            else:
                ctx = self._without_base(cwd, wt)
            self._contexts[key] = ctx
        return self._contexts[key]

    def display(self, folder: str | Path) -> SettingsContext | None:
        """What to draw `folder` with, or None when its settings can't be read."""
        try:
            return self.settings_for(folder or ".", include_base=False)
        except Exception:
            return None

    def default_branch(self, repo: str | Path) -> str:
        """`repo` is the repository's common directory."""
        key = Path(repo).resolve()
        if key not in self._default_branches:
            self._default_branches[key] = git.default_branch(repo)
        return self._default_branches[key]

    def _without_base(self, cwd: str | Path, wt: Path | None) -> SettingsContext:
        if wt is None:
            return load_context(
                repo_slug=self._repo_slug, xdg_config_home=self._xdg_config_home, calling_tool=self._calling_tool,
                load_layer=self._layer,
            )
        return folder_settings(
            cwd, calling_tool=self._calling_tool, repo_slug=self._repo_slug, xdg_config_home=self._xdg_config_home,
            worktree=wt, load_layer=self._layer,
        )

    def _layer(self, path: Path, code: str) -> LayerData | None:
        key = (path.resolve(), code)
        if key not in self._layers:
            self._layers[key] = load_file_layer(path, code)
        return self._layers[key]

    def _base(self, wt: Path | None) -> LayerData | None:
        if self._base_config_path:
            path = Path(self._base_config_path)
            if not path.is_file():
                raise FileNotFoundError(f"--base-config file not found: {path}")
            return load_yaml_with_lines(path.read_text(encoding="utf-8"), f"{path} (base branch)", "R_base")
        gitdir = paths.git_dir(wt) if wt is not None else None
        common = paths.common_dir(gitdir) if gitdir is not None else None
        if wt is None or common is None or not (common / "objects").is_dir():
            return None
        key = (common, self._base_ref)
        if key not in self._bases:
            self._bases[key] = self._read_base(common)
        found = self._bases[key]
        if isinstance(found, git.BaseRefError):
            raise found
        return found

    def _read_base(self, common: Path) -> LayerData | None | git.BaseRefError:
        try:
            ref = self._base_ref or git.branch_ref(common, self.default_branch(common))
        except git.BaseRefError as exc:
            return exc
        text = git.show_file(common, ref, REPO_CONFIG)
        return None if text is None else load_yaml_with_lines(text, f"{ref}:{REPO_CONFIG} (base branch)", "R_base")
