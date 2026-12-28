"""YAML loading with line-number provenance and five-layer file discovery."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fovea.settings.schema import match_key_spec

# Functions import YAML themselves: loading it slows the start of commands that read no settings.
if TYPE_CHECKING:
    import yaml


@dataclass(frozen=True)
class LayerData:
    code: str  # "D" | "U" | "R" | "R_base" | "P" | "W" | "flag"
    file: str
    values: dict[str, Any] = field(default_factory=dict)
    lines: dict[str, int] = field(default_factory=dict)
    parse_error: str = ""
    parse_error_line: int = 1


@dataclass(frozen=True)
class SettingsContext:
    layers: tuple[LayerData, ...]  # ordered weakest to strongest: D, U, R, P, W, flag
    base_repo_layer: LayerData | None = None
    calling_tool: str = ""
    platform: str = sys.platform


_NON_FLATTEN_KINDS = ("worktree_sync", "template_spec", "cycle")


def _flatten_yaml_node(
    node: yaml.Node,
    loader: yaml.SafeLoader,
    prefix: str,
    values: dict[str, Any],
    lines: dict[str, int],
) -> None:
    import yaml

    if isinstance(node, yaml.MappingNode):
        # Stop flattening if prefix itself matches a leaf KeySpec that accepts a dict or list
        # (such as worktree.sync.<path>, ui.templates.<screen>, or cycles.<name>)
        if prefix:
            spec = match_key_spec(prefix)
            if spec is not None and spec.kind in _NON_FLATTEN_KINDS:
                values[prefix] = loader.construct_object(node, deep=True)
                lines[prefix] = node.start_mark.line + 1
                return
        if not node.value and prefix:
            values[prefix] = {}
            lines[prefix] = node.start_mark.line + 1
            return
        for key_node, val_node in node.value:
            k = str(loader.construct_object(key_node, deep=False))
            dotted = f"{prefix}.{k}" if prefix else k
            line_no = key_node.start_mark.line + 1
            if isinstance(val_node, yaml.MappingNode):
                spec = match_key_spec(dotted)
                if spec is not None and spec.kind in _NON_FLATTEN_KINDS:
                    values[dotted] = loader.construct_object(val_node, deep=True)
                    lines[dotted] = line_no
                elif not val_node.value:
                    values[dotted] = {}
                    lines[dotted] = line_no
                else:
                    _flatten_yaml_node(val_node, loader, dotted, values, lines)
            else:
                values[dotted] = loader.construct_object(val_node, deep=True)
                lines[dotted] = line_no
    elif prefix:
        values[prefix] = loader.construct_object(node, deep=True)
        lines[prefix] = node.start_mark.line + 1


def _parse(file_path: str, code: str, loader: yaml.SafeLoader) -> LayerData:
    import yaml

    root = loader.get_single_node()
    if root is None:
        return LayerData(code=code, file=file_path)
    if not isinstance(root, yaml.MappingNode):
        return LayerData(
            code=code,
            file=file_path,
            parse_error="top-level YAML document must be a mapping",
            parse_error_line=root.start_mark.line + 1,
        )
    values: dict[str, Any] = {}
    lines: dict[str, int] = {}
    _flatten_yaml_node(root, loader, "", values, lines)
    return LayerData(code=code, file=file_path, values=values, lines=lines)


def load_yaml_with_lines(text: str, file_path: str, code: str) -> LayerData:
    """Parse YAML text into flattened dotted keys while recording 1-based line numbers."""
    import yaml

    fast = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    if fast is not yaml.SafeLoader:
        try:
            return _parse(file_path, code, fast(text))
        except yaml.YAMLError:
            # libyaml words and places some errors differently, so the Python loader reports them all.
            pass
    try:
        return _parse(file_path, code, yaml.SafeLoader(text))
    except yaml.constructor.ConstructorError:
        raise
    except yaml.MarkedYAMLError as exc:
        line_no = (exc.problem_mark.line + 1) if exc.problem_mark is not None else 1
        return LayerData(
            code=code,
            file=file_path,
            parse_error=str(exc.problem or exc),
            parse_error_line=line_no,
        )
    except yaml.YAMLError as exc:
        return LayerData(code=code, file=file_path, parse_error=str(exc), parse_error_line=1)


def flatten_dict_layer(
    data: dict[str, Any],
    file_path: str,
    code: str,
    default_line: int = 1,
) -> LayerData:
    values: dict[str, Any] = {}
    lines: dict[str, int] = {}

    def _walk(mapping: dict[str, Any], prefix: str) -> None:
        for k, v in mapping.items():
            dotted = f"{prefix}.{k}" if prefix else str(k)
            spec = match_key_spec(dotted)
            if isinstance(v, dict) and not (
                spec is not None and spec.kind in _NON_FLATTEN_KINDS
            ):
                if not v:
                    values[dotted] = {}
                    lines[dotted] = default_line
                else:
                    _walk(v, dotted)
            else:
                values[dotted] = v
                lines[dotted] = default_line

    _walk(data, "")
    return LayerData(code=code, file=file_path, values=values, lines=lines)


def default_config_path() -> Path:
    pkg_dir = Path(__file__).resolve().parent.parent
    return pkg_dir.parent.parent / "assets" / "defaults" / "config.yaml"


def config_root(xdg_config_home: str | Path | None = None) -> Path:
    if xdg_config_home is not None:
        return Path(xdg_config_home) / "fovea"
    env = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(env) if env else (Path.home() / ".config")
    return base / "fovea"


def project_dir(repo_slug: str, xdg_config_home: str | Path | None = None) -> Path | None:
    if "/" not in repo_slug:
        return None
    owner, repo = repo_slug.split("/", 1)
    return config_root(xdg_config_home) / "projects" / owner / repo


def load_file_layer(path: Path, code: str) -> LayerData | None:
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return LayerData(code=code, file=str(path), parse_error=f"cannot read file: {exc}")
    return load_yaml_with_lines(text, str(path), code)


LoadLayer = Callable[[Path, str], LayerData | None]


def load_context(
    *,
    worktree: str | Path | None = None,
    repo_slug: str = "",
    workstream_settings: dict[str, Any] | None = None,
    workstream_file: str = ".workstream.json",
    workstream_error: str = "",
    base_repo_yaml: str | None = None,
    base_repo_file: str = ".fovea/config.yaml (base branch)",
    flags: dict[str, Any] | None = None,
    xdg_config_home: str | Path | None = None,
    defaults_path: Path | None = None,
    calling_tool: str = "",
    platform: str = sys.platform,
    load_layer: LoadLayer = load_file_layer,
) -> SettingsContext:
    layers: list[LayerData] = []
    d_path = defaults_path or default_config_path()
    d_layer = load_layer(d_path, "D")
    if d_layer is not None:
        layers.append(d_layer)

    cfg_root = config_root(xdg_config_home)
    u_layer = load_layer(cfg_root / "config.yaml", "U")
    if u_layer is not None:
        layers.append(u_layer)

    if worktree is not None:
        r_path = Path(worktree) / ".fovea" / "config.yaml"
        r_layer = load_layer(r_path, "R")
        if r_layer is not None:
            layers.append(r_layer)

    p_dir = project_dir(repo_slug, xdg_config_home)
    if p_dir is not None:
        p_layer = load_layer(p_dir / "config.yaml", "P")
        if p_layer is not None:
            layers.append(p_layer)

    if workstream_error:
        layers.append(LayerData(code="W", file=workstream_file, parse_error=workstream_error))
    elif workstream_settings:
        layers.append(flatten_dict_layer(workstream_settings, workstream_file, "W"))

    if flags:
        layers.append(flatten_dict_layer(flags, "<command flag>", "flag"))

    base_layer: LayerData | None = None
    if base_repo_yaml is not None:
        base_layer = load_yaml_with_lines(base_repo_yaml, base_repo_file, "R_base")

    return SettingsContext(
        layers=tuple(layers),
        base_repo_layer=base_layer,
        calling_tool=calling_tool,
        platform=platform,
    )
