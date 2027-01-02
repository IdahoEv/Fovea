"""Non-destructive install/uninstall: plan owned files, detect clashes, record a manifest, reverse it."""

from __future__ import annotations

import copy
import functools
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import yaml

from fovea.install import (
    agy,
    assets,
    codex,
    codex_statusline,
    codex_title,
    codex_toml,
    herdr,
    hookfile,
    sandbox,
    shims,
)
from fovea.install import opencode as oc

MANIFEST_VERSION = 0
ABSENT = {"__fovea_absent__": True}
# Each edits part of Codex's `config.toml`: its editor, and what the edit gives the user.
TOML_EDITS: dict[str, tuple[ModuleType, str]] = {
    "toml-statusline": (codex_statusline, "Fovea's statusline"),
    "toml-title": (codex_title, "the thread ID in the terminal title"),
}


@dataclass(frozen=True)
class Action:
    kind: str  # "file" | "symlink" | "config" | "hook" | "toml-roots" | "json-roots" | "toml-statusline" | "toml-title"
    path: str
    content: str = ""
    target: str = ""
    key: str = ""
    value: Any = None
    mode: int = 0o644
    reconcile: bool = True


@dataclass
class Outcome:
    written: list[str] = field(default_factory=list)
    clashes: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    config_pending: list[str] = field(default_factory=list)
    allowlist_pending: list[str] = field(default_factory=list)
    allowlist_unusable: list[str] = field(default_factory=list)
    hooks_pending: list[str] = field(default_factory=list)
    toml_pending: list[str] = field(default_factory=list)
    toml_unusable: list[str] = field(default_factory=list)
    hooks_changed: bool = False


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _description(name: str, spec: dict[str, Any], clone: Path) -> str:
    text = (clone / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if match:
        frontmatter = yaml.safe_load(match.group(1))
        if isinstance(frontmatter, dict):
            description = frontmatter.get("description")
            if isinstance(description, str):
                return description
    return str(spec.get("description", name))


WRAPPERS = {codex.BACKEND: codex.wrapper_text, agy.BACKEND: agy.wrapper_text}


def _skill_wrappers(
    registry: dict[str, dict[str, Any]], agent: str, skills_root: Path, clone: Path
) -> list[Action]:
    wrapper = WRAPPERS[agent]
    names = sorted(
        n
        for n in registry
        if agent in registry[n].get("agents_m1b", []) and (clone / "skills" / n / "SKILL.md").is_file()
    )
    return [
        Action("file", str(skills_root / name / "SKILL.md"),
               content=wrapper(name, clone, _description(name, registry[name], clone)))
        for name in names
    ]


def plan(
    *,
    clone: Path,
    opencode_dir: Path,
    codex_dir: Path,
    agy_dir: Path,
    bin_dir: Path,
    interpreter: str,
    herdr_dir: Path | None = None,
    state_root: Path | None = None,
    repo_git_dirs: Sequence[str] = (),
    agy_cli_dir: Path | None = None,
    claude_settings_path: Path | None = None,
    reconcile_repos: bool = True,
) -> list[Action]:
    actions: list[Action] = []
    registry = assets.commands()
    for name in assets.M1A_OPENCODE_COMMANDS:
        spec = registry[name]
        if "opencode" not in spec.get("agents", []):
            continue
        actions.append(
            Action("file", str(opencode_dir / "commands" / f"{name}.md"),
                   content=oc.wrapper_text(name, clone, _description(name, spec, clone)))
        )
    for skill_dir in sorted((clone / "assets" / "skills").iterdir()):
        if (skill_dir / "SKILL.md").is_file():
            actions.append(Action("symlink", str(opencode_dir / "skills" / skill_dir.name), target=str(skill_dir)))
    actions += _skill_wrappers(registry, codex.BACKEND, codex.skills_dir(codex_dir), clone)
    actions += _skill_wrappers(registry, agy.BACKEND, agy.skills_dir(agy_dir), clone)
    actions.append(Action("file", str(agy.hooks_path(agy_dir)), content=agy.hooks_text()))
    actions += [
        Action("hook", str(codex.hooks_path(codex_dir)), key=event, value=command)
        for event, command in codex.hook_commands().items()
    ]
    actions.append(Action("file", str(bin_dir / "wm"), content=shims.wm_text(interpreter), mode=0o755))
    if herdr_dir is not None:
        actions += [Action("file", str(path), content=text) for path, text in herdr.mod_files(clone, herdr_dir)]
    config_path = oc.config_file(opencode_dir)
    current = oc.read_config(opencode_dir) if config_path.is_file() else {}
    gaps = oc.delegation_gaps(current)
    if any(g.startswith("experimental.subagent_depth") for g in gaps):
        actions.append(Action("config", str(config_path), key="experimental.subagent_depth", value=oc.MIN_SUBAGENT_DEPTH))
    if any(oc.WORKFLOW_MANAGER in g for g in gaps):
        agents_key = "agent" if isinstance(current.get("agent"), dict) and "agents" not in current else "agents"
        actions.append(
            Action("config", str(config_path), key=f"{agents_key}.{oc.WORKFLOW_MANAGER}", value=oc.WORKFLOW_MANAGER_CONFIG)
        )
    if state_root is not None:
        # The statusline server reads Fovea's state, so a refused state root leaves it unwired too.
        actions.append(
            Action(
                "toml-statusline", str(codex.config_path(codex_dir)),
                key=codex_statusline.KEY, value=codex_statusline.SELECTION,
            )
        )
        actions.append(
            Action("toml-title", str(codex.config_path(codex_dir)), key=codex_title.KEY, value=codex_title.ITEM)
        )
        roots = [str(Path(state_root).expanduser().resolve()), *repo_git_dirs]
        actions.append(
            Action(
                "toml-roots", str(codex.config_path(codex_dir)),
                key="sandbox_workspace_write.writable_roots", value=roots, reconcile=reconcile_repos,
            )
        )
        grants = [*(f"write_file({root}/**)" for root in roots), *agy.command_grants()]
        actions.append(
            Action(
                "json-roots", str(agy.settings_path(agy_cli_dir or agy_dir)),
                key="permissions.allow", value=grants, reconcile=reconcile_repos,
            )
        )
        actions.append(
            Action(
                "json-roots", str(agy.config_path(agy_dir)),
                key="userSettings.globalPermissionGrants.allow", value=grants, reconcile=reconcile_repos,
            )
        )
    if claude_settings_path is not None:
        actions.append(
            Action(
                "json-roots", str(claude_settings_path),
                key="sandbox.excludedCommands", value=["fovea run-reviewer"], reconcile=False,
            )
        )
    return actions


def load_manifest(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"schema_version": MANIFEST_VERSION, "entries": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ValueError(f"{path}: malformed install manifest")
    return data


def _write_atomic(path: Path, text: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _owned(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(e["path"]) + ("#" + e["key"] if e.get("key") else ""): e for e in manifest["entries"]}


def _get(data: dict[str, Any], dotted: str) -> Any:
    node: Any = data
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return ABSENT
        node = node[part]
    return node


def _set(data: dict[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    node = data
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    if value == ABSENT:
        node.pop(parts[-1], None)
    else:
        node[parts[-1]] = value


@functools.cache
def _as_prefix(path: str) -> str:
    text = str(Path(path))
    return text if text.endswith(os.sep) else text + os.sep


def _paths_overlap(first: str, second: str) -> bool:
    # String prefixes, not `Path.is_relative_to`: every planned path is compared with every other.
    a, b = _as_prefix(first), _as_prefix(second)
    return a.startswith(b) or b.startswith(a)


def clashes(actions: list[Action], manifest: dict[str, Any]) -> list[str]:
    owned = _owned(manifest)
    found: list[str] = []
    seen: set[str] = set()
    merged = ("config", "hook", "toml-roots", "json-roots", *TOML_EDITS)
    planned = [a.path for a in actions if a.kind not in merged]
    config_paths = {a.path for a in actions if a.kind in merged}
    for action in actions:
        path = Path(action.path)
        if action.kind in merged:
            for other in planned:
                if _paths_overlap(action.path, other):
                    found.append(
                        f"{action.path} overlaps planned path {other}; install paths must not nest"
                    )
                    break
            continue
        if action.path in seen:
            found.append(f"{action.path} is planned more than once; Codex and agy config dirs overlap")
            continue
        conflict = next(
            (
                other
                for other in (*planned, *config_paths)
                if _paths_overlap(action.path, other)
                and (other != action.path or other in config_paths)
            ),
            None,
        )
        if conflict is not None:
            found.append(
                f"{action.path} overlaps planned path {conflict}; install paths must not nest"
            )
            continue
        seen.add(action.path)
        entry = owned.get(action.path)
        link = _symlink_ancestor(path)
        if link is not None:
            found.append(f"{link} is a symlink; cannot write {action.path}")
            continue
        blocked = _blocked_ancestor(path)
        if blocked is not None:
            found.append(f"{blocked} is not a directory; cannot write {action.path}")
            continue
        if action.kind == "symlink":
            if path.is_symlink() and os.readlink(path) == action.target:
                continue
            if entry is not None and entry.get("kind") == "symlink" and path.is_symlink():
                continue
            if path.exists() or path.is_symlink():
                found.append(f"{action.path} exists and was not written by Fovea")
            continue
        if path.is_dir():
            found.append(f"{action.path} is a directory, not a file Fovea wrote")
            continue
        if not path.exists():
            continue
        on_disk = path.read_text(encoding="utf-8", errors="replace")
        if entry is None or entry.get("sha256") != sha256(on_disk):
            found.append(f"{action.path} exists and was not written by Fovea")
    return found


def _symlink_ancestor(path: Path) -> Path | None:
    """The closest symlinked ancestor, which would redirect writes or removals outside the tree."""
    for parent in path.parents:
        if parent.is_symlink():
            return parent
    return None


def _blocked_ancestor(path: Path) -> Path | None:
    """The nearest existing ancestor that is not a directory."""
    for parent in path.parents:
        if parent.exists() or parent.is_symlink():
            return None if parent.is_dir() else parent
    return None


def _missing_dirs(paths: list[Path]) -> list[str]:
    """Ancestors that do not exist yet, shallow first so uninstall removes them deepest first."""
    missing: set[Path] = set()
    for path in paths:
        for parent in path.parents:
            if parent.exists():
                break
            missing.add(parent)
    return [str(p) for p in sorted(missing, key=lambda p: len(p.parts))]


def _apply_hooks(
    actions: list[Action], entries: list[dict[str, Any]], owned: dict[str, dict[str, Any]], outcome: Outcome
) -> None:
    if not actions:
        return
    path = Path(actions[0].path)
    existed = path.exists()
    try:
        data = hookfile.load(path)
    except hookfile.UnusableHooksFile as exc:
        outcome.hooks_pending = [
            f"{path} {a.key}: {a.value} (file {exc}; edit by hand)" for a in _unregistered(path, actions)
        ]
        return
    changed: list[str] = []
    for action in actions:
        key = f"{action.path}#{action.key}"
        entry = owned.get(key)
        result = hookfile.add(data, action.key, action.value, entry["value"] if entry else None)
        # A handler we did not add stays the user's, so uninstall leaves it.
        if result == "present":
            continue
        if entry is None:
            entry = {"kind": "hook", "path": action.path, "key": action.key}
            entries.append(entry)
            owned[key] = entry
        entry["value"] = action.value
        if not existed:
            entry["created_file"] = True
        changed.append(f"{action.path} [{action.key}]")
    if changed:
        mode = path.stat().st_mode & 0o777 if existed else 0o644
        _write_atomic(path, json.dumps(data, indent=2) + "\n", mode)
        outcome.written += changed
        outcome.hooks_changed = True


def _unregistered(path: Path, actions: list[Action]) -> list[Action]:
    try:
        data = hookfile.read(path)
    except hookfile.UnusableHooksFile:
        return actions
    return [a for a in actions if not hookfile.contains(data, a.key, a.value)]


def _remove_hook(entry: dict[str, Any], path: Path, outcome: Outcome) -> bool:
    """False when the entry must stay in the manifest for a later retry."""
    try:
        data = hookfile.load(path)
    except hookfile.UnusableHooksFile as exc:
        outcome.skipped.append(f"{path} [{entry['key']}] file {exc}; edit by hand")
        return False
    result = hookfile.remove(data, entry["key"], entry["value"])
    if result == "absent":
        return True
    outcome.hooks_changed |= result == "shifted"
    if entry.get("created_file") and data == {"hooks": {}}:
        path.unlink()
    else:
        _write_atomic(path, json.dumps(data, indent=2) + "\n", path.stat().st_mode & 0o777)
    outcome.written.append(f"{path} [{entry['key']}]")
    return True


_FOVEA_CMD_GRANT_RE = re.compile(r"^command\(fovea ([a-z][a-z0-9-]*)\)$")


def _grant_rejection(value: str) -> str | None:
    """Why one agy grant cannot be interpolated safely, else None."""
    if value.startswith("command("):
        match = _FOVEA_CMD_GRANT_RE.match(value)
        if match is None or match.group(1) not in agy.ROUTINE_FOVEA_COMMANDS:
            return f"{value!r} is not an allowed routine fovea command grant"
        return None
    if not (value.startswith("write_file(") and value.endswith("/**)")):
        return f"{value!r} is not a write_file or command grant Fovea can check"
    root = value[len("write_file(") : -len("/**)")]
    if any(ch in root for ch in "*?[]()") or any(ch.isspace() for ch in root):
        return f"root {root!r} contains characters that cannot be granted safely"
    return None


def _grant_present(text: str, dotted: str, value: str) -> bool:
    try:
        _new, added, _parents = sandbox.json_list_add(text, dotted, [value])
    except sandbox.UnusableAllowlistFile:
        return False
    return not added


def _allowlist_values(text: str, action: Action) -> tuple[list[str], list[str], list[str]]:
    """Planned values, values safe to add, and rejection messages for absent ungrantable values."""
    values = [str(v) for v in action.value]
    if action.kind != "json-roots" or action.key == "sandbox.excludedCommands":
        return values, values, []
    desired: list[str] = []
    addable: list[str] = []
    rejected: list[str] = []
    for value in values:
        reason = _grant_rejection(value)
        if reason is None:
            desired.append(value)
            addable.append(value)
        elif _grant_present(text, action.key, value):
            desired.append(value)
        else:
            rejected.append(f"{action.path} [{action.key}] {value}: {reason}; edit by hand")
    return desired, addable, rejected


def _allowlist_entry_key(action: Action) -> str:
    return f"{action.path}#{action.key}"


def _allowlist_transform(
    text: str, action: Action, entry: dict[str, Any] | None, desired: list[str], addable: list[str]
) -> tuple[str, list[str], list[str], bool]:
    """Apply additions and reconcile stale manifest-owned values in one in-memory edit."""
    old_added = [str(v) for v in (entry or {}).get("added", [])]
    desired_set = set(desired)
    stale = [v for v in old_added if v not in desired_set] if action.reconcile else []
    old_section = bool((entry or {}).get("created_section"))
    old_parents = [str(p) for p in (entry or {}).get("created_parents", [])]
    work = text
    if stale:
        if action.kind == "toml-roots":
            work = sandbox.codex_roots_remove(work, stale, old_section)
        else:
            work = sandbox.json_list_remove(work, action.key, stale, old_parents)
    if action.kind == "toml-roots":
        new_text, added, created_section = sandbox.codex_roots_add(work, addable)
        return new_text, added, [], old_section or created_section
    new_text, added, created_parents = sandbox.json_list_add(work, action.key, addable)
    parents = [*old_parents, *(p for p in created_parents if p not in old_parents)]
    return new_text, added, parents, False


def _allowlist_pending_key(action: Action) -> str:
    return f"{action.path} [{action.key}] += {json.dumps(action.value)}"


def _allowlist_change_key(action: Action, added: list[str], stale: list[str], rejected: list[str]) -> str:
    parts: list[str] = []
    if added:
        parts.append(f"+= {json.dumps(added)}")
    if stale:
        parts.append(f"-= {json.dumps(stale)}")
    if rejected and not parts:
        parts.append(f"+= {json.dumps(action.value)}")
    return f"{action.path} [{action.key}] " + ", ".join(parts)


def allowlist_pending(actions: list[Action], manifest: dict[str, Any]) -> list[str]:
    """Allowlist actions that would write, including removals of stale manifest-owned grants."""
    owned = _owned(manifest)
    pending: list[str] = []
    for action in actions:
        path = Path(action.path)
        try:
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
        except (OSError, ValueError):
            pending.append(_allowlist_pending_key(action))
            continue
        desired, addable, rejected = _allowlist_values(text, action)
        entry = owned.get(_allowlist_entry_key(action))
        try:
            new_text, added, _parents, _section = _allowlist_transform(text, action, entry, desired, addable)
        except sandbox.UnusableAllowlistFile:
            pending.append(_allowlist_pending_key(action))
            continue
        desired_set = set(desired)
        old_added = [str(v) for v in (entry or {}).get("added", [])]
        stale = [v for v in old_added if v not in desired_set] if action.reconcile else []
        if new_text != text or stale or rejected:
            pending.append(_allowlist_change_key(action, added, stale, rejected))
    return pending


def _apply_allowlist(
    actions: list[Action], entries: list[dict[str, Any]], owned: dict[str, dict[str, Any]], outcome: Outcome, approve: bool
) -> None:
    if not actions:
        return
    if not approve:
        manifest = {"entries": entries}
        outcome.allowlist_pending = allowlist_pending(actions, manifest)
        return
    for action in actions:
        path = Path(action.path)
        existed = path.is_file()
        try:
            text = path.read_text(encoding="utf-8") if existed else ""
        except (OSError, ValueError) as exc:
            outcome.allowlist_unusable.append(f"{action.path} [{action.key}]: could not read ({exc}); edit by hand")
            continue
        desired, addable, rejected = _allowlist_values(text, action)
        outcome.allowlist_unusable.extend(rejected)
        entry = owned.get(_allowlist_entry_key(action))
        try:
            new_text, added, created_parents, created_section = _allowlist_transform(
                text, action, entry, desired, addable
            )
        except sandbox.UnusableAllowlistFile as exc:
            outcome.allowlist_unusable.append(f"{action.path} [{action.key}]: {exc}; edit by hand")
            continue
        changed_text = new_text != text
        old_added = [str(v) for v in (entry or {}).get("added", [])]
        desired_set = set(desired)
        stale = [v for v in old_added if v not in desired_set] if action.reconcile else []
        if changed_text:
            link = _symlink_ancestor(path)
            if link is not None or path.is_symlink():
                where = f"{path} is a symlink" if path.is_symlink() else f"{link} is a symlink ancestor"
                outcome.allowlist_unusable.append(f"{action.path} [{action.key}]: {where}; edit by hand")
                continue
            mode = path.stat().st_mode & 0o777 if existed else 0o644
            try:
                _write_atomic(path, new_text, mode)
            except OSError as exc:
                outcome.allowlist_unusable.append(
                    f"{action.path} [{action.key}]: could not write ({exc}); rerun install"
                )
                continue
            outcome.written.append(_allowlist_change_key(action, added, stale, []).strip())
        owned_added = [v for v in old_added if (v in desired_set or not action.reconcile)]
        for value in added:
            if value not in owned_added:
                owned_added.append(value)
        if entry is None:
            if not owned_added and not created_parents and not created_section:
                continue
            entry = {
                "kind": action.kind,
                "path": action.path,
                "key": action.key,
                "added": owned_added,
                "created_parents": created_parents,
                "created_section": created_section,
                "created_file": not existed,
            }
            entries.append(entry)
            owned[_allowlist_entry_key(action)] = entry
        else:
            entry["added"] = owned_added
            entry["created_parents"] = created_parents
            entry["created_section"] = created_section


def _toml_edit(action: Action, entry: dict[str, Any] | None) -> tuple[str, codex_toml.Edit]:
    path = Path(action.path)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    edit = TOML_EDITS[action.kind][0].add(text, (entry or {}).get("added", []))
    link = path if path.is_symlink() else _symlink_ancestor(path)
    if edit.added and link is not None:
        raise sandbox.UnusableAllowlistFile(f"{link} is a symlink")
    return text, edit


def toml_pending(actions: list[Action], manifest: dict[str, Any]) -> list[str]:
    owned = _owned(manifest)
    pending: list[str] = []
    for action in actions:
        try:
            _text, edit = _toml_edit(action, owned.get(_allowlist_entry_key(action)))
        except (OSError, ValueError, sandbox.UnusableAllowlistFile):
            continue  # apply reports why; there is nothing to approve
        if edit.added:
            pending.append(f"{action.path} [{action.key}] = {TOML_EDITS[action.kind][1]}")
    return pending


def _apply_toml_edits(
    actions: list[Action], entries: list[dict[str, Any]], owned: dict[str, dict[str, Any]], outcome: Outcome, approve: bool
) -> None:
    for action in actions:
        path = Path(action.path)
        entry = owned.get(_allowlist_entry_key(action))
        existed = path.is_file()
        try:
            text, edit = _toml_edit(action, entry)
            if edit.added and approve:
                _write_atomic(path, edit.text, path.stat().st_mode & 0o777 if existed else 0o644)
        except (OSError, ValueError, sandbox.UnusableAllowlistFile) as exc:
            outcome.toml_unusable.append(f"{action.path} [{action.key}]: {exc}")
            continue
        if not edit.added:
            continue
        if not approve:
            outcome.toml_pending.append(f"{action.path} [{action.key}] = {TOML_EDITS[action.kind][1]}")
            continue
        if entry is None:
            entry = {"kind": action.kind, "path": action.path, "key": action.key, "added": [],
                     "created_tui": False, "created_file": not existed}
            entries.append(entry)
            owned[_allowlist_entry_key(action)] = entry
        entry["added"] = sorted({*entry["added"], *edit.added})
        entry["created_tui"] = entry["created_tui"] or edit.created_tui
        if edit.text != text:
            outcome.written.append(f"{action.path} [{action.key}]")


def _remove_toml_edit(entry: dict[str, Any], path: Path, outcome: Outcome) -> bool:
    """False when the entry must stay in the manifest for a later retry."""
    try:
        text = path.read_text(encoding="utf-8")
        edit = TOML_EDITS[entry["kind"]][0].remove(text, entry["added"], bool(entry.get("created_tui")))
    except (OSError, ValueError, sandbox.UnusableAllowlistFile) as exc:
        outcome.skipped.append(f"{path} [{entry['key']}]: {exc}; edit by hand")
        return False
    if edit.text != text:
        if entry.get("created_file") and not edit.text.strip():
            path.unlink()
        else:
            _write_atomic(path, edit.text, path.stat().st_mode & 0o777)
        outcome.written.append(f"{path} [{entry['key']}]")
    outcome.skipped.extend(f"{path} [{key}] changed since install; left in place" for key in edit.kept)
    return True


def _remove_allowlist(entry: dict[str, Any], path: Path, outcome: Outcome) -> bool:
    """False when the entry must stay in the manifest for a later retry."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        outcome.skipped.append(f"{path} [{entry['key']}]: could not read ({exc}); edit by hand")
        return False
    added = [str(v) for v in entry.get("added", [])]
    try:
        if entry["kind"] == "toml-roots":
            new_text = sandbox.codex_roots_remove(text, added, bool(entry.get("created_section")))
        else:
            new_text = sandbox.json_list_remove(text, entry["key"], added, list(entry.get("created_parents", [])))
    except sandbox.UnusableAllowlistFile as exc:
        outcome.skipped.append(f"{path} [{entry['key']}]: {exc}; edit by hand")
        return False
    if new_text != text:
        if entry.get("created_file") and _allowlist_result_empty(new_text, entry["kind"]):
            path.unlink()
        else:
            _write_atomic(path, new_text, path.stat().st_mode & 0o777)
        outcome.written.append(f"{path} [{entry['key']}]")
    return True


def _allowlist_result_empty(text: str, kind: str) -> bool:
    if kind == "toml-roots":
        return not text.strip()
    try:
        parsed: Any = json.loads(text)
    except ValueError:
        return False
    return bool(parsed == {})


def apply(actions: list[Action], manifest_path: Path, *, approve_config: bool) -> Outcome:
    manifest = load_manifest(manifest_path)
    outcome = Outcome(clashes=clashes(actions, manifest))
    if outcome.clashes:
        return outcome
    owned = _owned(manifest)
    entries: list[dict[str, Any]] = list(manifest["entries"])
    for directory in _missing_dirs([Path(a.path) for a in actions if a.kind != "config"]):
        if directory not in owned:
            entry: dict[str, Any] = {"kind": "dir", "path": directory}
            entries.append(entry)
            owned[directory] = entry
    config_actions = [a for a in actions if a.kind == "config"]
    config_data: dict[str, Any] | None = None
    if config_actions and approve_config:
        config_path = Path(config_actions[0].path)
        text = config_path.read_text(encoding="utf-8") if config_path.is_file() else ""
        try:
            config_data = json.loads(text) if text.strip() else {"$schema": "https://opencode.ai/config.json"}
            config_actions_pending = ""
            probe = copy.deepcopy(config_data)
            for action in config_actions:
                _set(probe, action.key, action.value)
        except ValueError:
            config_actions_pending = "file is not plain JSON (comments or syntax); edit by hand"
        except (AttributeError, TypeError):
            config_actions_pending = "file has an unexpected structure; edit by hand"
    else:
        config_actions_pending = ""
    for action in actions:
        path = Path(action.path)
        if action.kind == "file":
            _write_atomic(path, action.content, action.mode)
            if action.path not in owned:
                entries.append({"kind": "file", "path": action.path, "sha256": sha256(action.content)})
            else:
                owned[action.path]["sha256"] = sha256(action.content)
            outcome.written.append(action.path)
        elif action.kind == "symlink":
            if path.is_symlink() and os.readlink(path) == action.target:
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_symlink():
                path.unlink()
            os.symlink(action.target, path)
            if action.path in owned:
                owned[action.path]["target"] = action.target
            else:
                entries.append({"kind": "symlink", "path": action.path, "target": action.target})
            outcome.written.append(action.path)
    _apply_hooks([a for a in actions if a.kind == "hook"], entries, owned, outcome)
    _apply_allowlist(
        [a for a in actions if a.kind in ("toml-roots", "json-roots")], entries, owned, outcome, approve_config
    )
    _apply_toml_edits(
        [a for a in actions if a.kind in TOML_EDITS], entries, owned, outcome, approve_config
    )
    if config_actions:
        config_path = Path(config_actions[0].path)
        if not approve_config:
            outcome.config_pending = [f"{a.key} = {json.dumps(a.value)}" for a in config_actions]
        elif config_actions_pending or not isinstance(config_data, dict):
            note = config_actions_pending or "file is not a JSON object; edit by hand"
            outcome.config_pending = [f"{a.key} = {json.dumps(a.value)} ({note})" for a in config_actions]
        else:
            data = config_data
            for action in config_actions:
                previous = _get(data, action.key)
                parts = action.key.split(".")
                created = [".".join(parts[:i]) for i in range(1, len(parts)) if _get(data, ".".join(parts[:i])) == ABSENT]
                _set(data, action.key, action.value)
                owned_key = f"{action.path}#{action.key}"
                if owned_key in owned:
                    owned[owned_key]["value"] = action.value
                else:
                    entries.append({"kind": "config", "path": action.path, "key": action.key,
                                    "previous": previous, "value": action.value, "created_parents": created})
                outcome.written.append(f"{action.path} [{action.key}]")
            _write_atomic(config_path, json.dumps(data, indent=2) + "\n", 0o644)
    manifest = {"schema_version": MANIFEST_VERSION, "clone": str(assets.clone_root()), "entries": entries}
    _write_atomic(manifest_path, json.dumps(manifest, indent=2) + "\n", 0o644)
    return outcome


def uninstall(manifest_path: Path) -> Outcome:
    manifest = load_manifest(manifest_path)
    outcome = Outcome()
    keep: list[dict[str, Any]] = []
    for entry in reversed(manifest["entries"]):
        path = Path(entry["path"])
        link = _symlink_ancestor(path)
        if link is not None:
            outcome.skipped.append(f"{link} is a symlink; cannot remove {path}")
            keep.append(entry)
            continue
        if entry["kind"] != "symlink" and path.is_symlink():
            outcome.skipped.append(f"{path} is a symlink; left in place")
            keep.append(entry)
            continue
        if entry["kind"] == "file":
            if path.is_dir():
                outcome.skipped.append(f"{path} is a directory; left in place")
                keep.append(entry)
                continue
            if not path.exists():
                continue
            if sha256(path.read_text(encoding="utf-8", errors="replace")) != entry.get("sha256"):
                outcome.skipped.append(f"{path} changed since install; left in place")
                keep.append(entry)
                continue
            path.unlink()
            outcome.written.append(str(path))
        elif entry["kind"] == "symlink":
            if path.is_symlink() and os.readlink(path) == entry.get("target"):
                path.unlink()
                outcome.written.append(str(path))
        elif entry["kind"] == "dir":
            try:
                path.rmdir()
            except OSError:
                # Keep retrying only while a file Fovea left inside may still be removed later.
                if any(Path(kept["path"]).is_relative_to(path) for kept in keep):
                    keep.append(entry)
                continue
            outcome.written.append(str(path))
        elif entry["kind"] in ("toml-roots", "json-roots"):
            if path.is_dir():
                outcome.skipped.append(f"{path} [{entry['key']}] is a directory; left in place")
                keep.append(entry)
            elif path.is_file() and not _remove_allowlist(entry, path, outcome):
                keep.append(entry)
        elif entry["kind"] in TOML_EDITS:
            if path.is_dir():
                outcome.skipped.append(f"{path} [{entry['key']}] is a directory; left in place")
                keep.append(entry)
            elif path.is_file() and not _remove_toml_edit(entry, path, outcome):
                keep.append(entry)
        elif entry["kind"] == "hook":
            if path.is_dir():
                outcome.skipped.append(f"{path} [{entry['key']}] is a directory; left in place")
                keep.append(entry)
            elif path.is_file() and not _remove_hook(entry, path, outcome):
                keep.append(entry)
        elif entry["kind"] == "config":
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            try:
                data = json.loads(text) if text.strip() else {}
            except ValueError:
                data = None
            if not isinstance(data, dict):
                outcome.skipped.append(f"{path} [{entry['key']}] not plain JSON (comments or syntax); edit by hand")
                keep.append(entry)
                continue
            if _get(data, entry["key"]) != entry.get("value"):
                outcome.skipped.append(f"{path} [{entry['key']}] changed since install; left in place")
                keep.append(entry)
                continue
            _set(data, entry["key"], entry.get("previous", ABSENT))
            for parent in reversed(entry.get("created_parents", [])):
                if _get(data, parent) == {}:
                    _set(data, parent, ABSENT)
            _write_atomic(path, json.dumps(data, indent=2) + "\n", 0o644)
            outcome.written.append(f"{path} [{entry['key']}]")
    if keep:
        manifest["entries"] = list(reversed(keep))
        _write_atomic(manifest_path, json.dumps(manifest, indent=2) + "\n", 0o644)
    else:
        manifest_path.unlink(missing_ok=True)
    return outcome
