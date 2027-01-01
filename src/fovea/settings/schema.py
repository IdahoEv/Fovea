"""Schema definitions, allowed layers, and migration messages for M1 settings."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from fovea.settings.cycles import CYCLE_KEY_RE, validate_cycle

VALID_LAYERS = ("D", "U", "R", "P", "W")
VALID_SURFACES = ("branch", "worktree", "session", "pr", "commit")
VALID_FORMS = ("kebab", "words", "Title", "snake")
VALID_REVIEW_SOURCES = ("local", "github", "human")
VALID_REVIEW_TRIGGERS = ("open", "push", "request")
VALID_REVIEW_SPLITS = ("lens", "model")
VALID_RUNNER_LAUNCHERS = ("claude", "codex", "opencode", "agy")
VALID_MERGE_CONDITIONS = ("checks", "approval", "clean")
VALID_COLORS = ("red", "green", "blue", "yellow", "magenta", "cyan", "orange", "purple")
VALID_TRACKER_PROVIDERS = ("github", "shortcut", "github-mcp")
VALID_FORGE_PROVIDERS = ("github",)
VALID_SYNC_METHODS = ("merge", "rebase")
VALID_MERGE_METHODS = ("merge", "squash", "rebase")
VALID_CHAIN_MODES = ("count", "all", "first", "last")
VALID_STATUSLINE_PLACEMENTS = ("native", "herdr-footer", "both")

RENAMED_KEYS: dict[str, str] = {
    "provider": "tracker.provider",
    "openpr_provider": "forge.provider",
    "shortcut_in_progress_state": "tracker.shortcut.in_progress_state",
    "launcher": "launch.launcher",
    "sync_method": "git.sync_method",
    "merge_method": "git.merge_method",
    "prune_force_delete": "git.prune_force_delete",
    "design_gate": "workflow.design_gate",
    "color": "project.color",
    "review_max_rounds": "reviews.local.max_rounds",
    "base": "naming.base",
    "row.form": "naming.session.form",
    "row.template": "naming.session.template",
    "naming.row.form": "naming.session.form",
    "naming.row.template": "naming.session.template",
    " naming.row.key.template": "naming.session.key.template",
    "naming.row.key.template": "naming.session.key.template",
    "naming.row.key.ticket_separator": "naming.session.key.ticket_separator",
    "chain.mode": "naming.chain.mode",
    "chain.sep": "naming.key.ticket_separator",
    "key.template": "naming.key.template",
    "key.ticket_separator": "naming.key.ticket_separator",
}

REMOVED_KEYS: frozenset[str] = frozenset(
    {
        "aliases",
        "commit.key_prefix",
        "naming.commit.key_prefix",
        "provider.form",
        "naming.provider.form",
        "desc.source",
        "desc.form",
        "naming.desc.source",
        "naming.desc.form",
        "label_noise",
    }
)

DEFERRED_KEY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^prompts\.[^.]+\.enabled$"),
    re.compile(r"^mem_.*$"),
    re.compile(r"^memory(?:\..+)?$"),
    re.compile(r"^launch\.(?:bg_permission_mode|memory_guard.*|mem_.*)$"),
    re.compile(r"^bg_permission_mode$"),
    re.compile(r"^hooks(?:\..+)?$"),
    re.compile(r"^models(?:\..+)?$"),
    re.compile(r"^unattended(?:\..+)?$"),
    re.compile(r"^review\.retrieval_budget$"),
    re.compile(r"^workflow\.steps$"),
    re.compile(r"^telemetry\.(?:classifier.*|typing_speed.*|retention.*|ticket_type_mapping.*)$"),
)


@dataclass(frozen=True)
class KeySpec:
    pattern: re.Pattern[str]
    allowed_layers: frozenset[str]
    kind: str  # "bool" | "int" | "int_ge_1" | "percent" | "str" | "str_list" | "enum" | "dismissed_checks" | "worktree_sync" | "template_spec"
    enum_values: tuple[str, ...] = ()
    is_map_leaf: bool = True


def _layers(chars: str) -> frozenset[str]:
    return frozenset({"D", *chars})


KEY_SPECS: tuple[KeySpec, ...] = (
    KeySpec(re.compile(r"^reviews\.([A-Za-z0-9_-]+)\.source$"), _layers("URPW"), "enum", VALID_REVIEW_SOURCES),
    KeySpec(re.compile(r"^reviews\.([A-Za-z0-9_-]+)\.reviewer$"), _layers("URPW"), "str"),
    KeySpec(re.compile(r"^reviews\.([A-Za-z0-9_-]+)\.trigger$"), _layers("URPW"), "enum", VALID_REVIEW_TRIGGERS),
    KeySpec(re.compile(r"^reviews\.([A-Za-z0-9_-]+)\.enabled$"), _layers("URPW"), "bool"),
    KeySpec(re.compile(r"^reviews\.([A-Za-z0-9_-]+)\.required$"), _layers("URPW"), "bool"),
    KeySpec(re.compile(r"^reviews\.([A-Za-z0-9_-]+)\.max_rounds$"), _layers("URPW"), "int_ge_1"),
    KeySpec(re.compile(r"^reviews\.([A-Za-z0-9_-]+)\.request$"), _layers("URPW"), "bool"),
    KeySpec(re.compile(r"^reviews\.([A-Za-z0-9_-]+)\.confirm_commits$"), _layers("URPW"), "bool"),
    KeySpec(re.compile(r"^reviews\.([A-Za-z0-9_-]+)\.unattended$"), _layers("URPW"), "bool"),
    KeySpec(re.compile(r"^reviews\.([A-Za-z0-9_-]+)\.runners$"), _layers("UP"), "str_list"),
    KeySpec(re.compile(r"^reviews\.([A-Za-z0-9_-]+)\.pick$"), _layers("URPW"), "int_ge_1"),
    KeySpec(re.compile(r"^reviews\.([A-Za-z0-9_-]+)\.split$"), _layers("URPW"), "enum", VALID_REVIEW_SPLITS),
    KeySpec(re.compile(r"^reviews\.([A-Za-z0-9_-]+)\.require$"), _layers("URPW"), "str_list"),
    KeySpec(re.compile(r"^runners\.([A-Za-z0-9_-]+)\.launcher$"), _layers("UP"), "enum", VALID_RUNNER_LAUNCHERS),
    KeySpec(re.compile(r"^runners\.([A-Za-z0-9_-]+)\.model$"), _layers("UP"), "str"),
    KeySpec(re.compile(r"^runners\.([A-Za-z0-9_-]+)\.family$"), _layers("UP"), "str"),
    KeySpec(re.compile(r"^review\.independent$"), _layers("URPW"), "bool"),
    KeySpec(re.compile(r"^warnings\.dismissed_checks$"), _layers("P"), "dismissed_checks"),
    KeySpec(re.compile(r"^merge\.conditions\.(checks|approval|clean)\.required$"), _layers("URPW"), "bool"),
    KeySpec(re.compile(r"^workflow\.user_merges$"), _layers("URPW"), "bool"),
    KeySpec(re.compile(r"^workflow\.design_gate$"), _layers("URPW"), "str"),
    KeySpec(re.compile(r"^workflow\.attempt_limit$"), _layers("URPW"), "int_ge_1"),
    KeySpec(re.compile(r"^sessions\.sweep_interval$"), _layers("URPW"), "int_ge_1"),
    KeySpec(re.compile(r"^commits\.pause_outside_ticket$"), _layers("URPW"), "bool"),
    KeySpec(re.compile(r"^safety\.keep_tests$"), _layers("URPW"), "bool"),
    KeySpec(re.compile(r"^safety\.protect_default_branch$"), _layers("URPW"), "bool"),
    KeySpec(re.compile(r"^safety\.honest_reporting$"), _layers("URPW"), "bool"),
    KeySpec(re.compile(r"^attribution\.ai_disclosure$"), _layers("URPW"), "bool"),
    KeySpec(re.compile(r"^tests\.(fast|full)$"), _layers("URPW"), "str"),
    KeySpec(re.compile(r"^tests\.file_pattern$"), _layers("URP"), "str"),
    KeySpec(re.compile(r"^pick\.max_chains$"), _layers("URP"), "int_ge_1"),
    KeySpec(re.compile(r"^groom\.sibling_threshold$"), _layers("URP"), "int_ge_1"),
    KeySpec(re.compile(r"^pr\.risk\.(high|low)$"), _layers("URP"), "str_list"),
    KeySpec(re.compile(r"^tracker\.provider$"), _layers("URPW"), "enum", VALID_TRACKER_PROVIDERS),
    KeySpec(re.compile(r"^tracker\.shortcut\.in_progress_state$"), _layers("URP"), "str"),
    KeySpec(re.compile(r"^forge\.provider$"), _layers("URP"), "enum", VALID_FORGE_PROVIDERS),
    KeySpec(re.compile(r"^launch\.launcher$"), _layers("UPW"), "str"),
    KeySpec(re.compile(r"^git\.sync_method$"), _layers("URPW"), "enum", VALID_SYNC_METHODS),
    KeySpec(re.compile(r"^git\.merge_method$"), _layers("URPW"), "enum", VALID_MERGE_METHODS),
    KeySpec(re.compile(r"^git\.prune_force_delete$"), _layers("UP"), "bool"),
    KeySpec(re.compile(r"^worktree\.sync\.(.+)$"), _layers("URP"), "worktree_sync"),
    KeySpec(re.compile(r"^project\.color$"), _layers("URP"), "enum", VALID_COLORS),
    KeySpec(re.compile(r"^naming\.base$"), _layers("URPW"), "str"),
    KeySpec(
        re.compile(r"^naming\.(branch|worktree|session|pr|commit)\.form$"),
        _layers("URPW"),
        "enum",
        VALID_FORMS,
    ),
    KeySpec(
        re.compile(r"^naming\.(branch|worktree|session|pr|commit)\.template$"),
        _layers("URPW"),
        "str",
    ),
    KeySpec(re.compile(r"^naming\.key\.template$"), _layers("URPW"), "str"),
    KeySpec(re.compile(r"^naming\.key\.ticket_separator$"), _layers("URPW"), "str"),
    KeySpec(
        re.compile(r"^naming\.(branch|worktree|session|pr|commit)\.key\.template$"),
        _layers("URPW"),
        "str",
    ),
    KeySpec(
        re.compile(r"^naming\.(branch|worktree|session|pr|commit)\.key\.ticket_separator$"),
        _layers("URPW"),
        "str",
    ),
    KeySpec(re.compile(r"^naming\.chain\.mode$"), _layers("URPW"), "enum", VALID_CHAIN_MODES),
    KeySpec(
        re.compile(r"^naming\.(branch|worktree|session|pr|commit)\.chain\.mode$"),
        _layers("URPW"),
        "enum",
        VALID_CHAIN_MODES,
    ),
    KeySpec(re.compile(r"^naming\.provider\.([A-Za-z0-9_-]+)\.(brief|full)$"), _layers("URP"), "str"),
    KeySpec(re.compile(r"^ui\.templates\.([A-Za-z0-9_-]+)$"), _layers("URP"), "template_spec"),
    KeySpec(re.compile(r"^ui\.width\.([A-Za-z0-9_-]+)$"), _layers("UP"), "int_ge_1"),
    KeySpec(re.compile(r"^ui\.currency$"), _layers("UP"), "str"),
    KeySpec(re.compile(r"^ui\.quota_warning\.([A-Za-z0-9_-]+)$"), _layers("UPW"), "percent"),
    KeySpec(re.compile(r"^ui\.herdr\.footer$"), _layers("UP"), "bool"),
    KeySpec(re.compile(r"^ui\.herdr\.(claude|agy)-statusline$"), _layers("UP"), "enum", VALID_STATUSLINE_PLACEMENTS),
    KeySpec(re.compile(r"^ui\.herdr\.codex-statusline$"), _layers("UP"), "enum", ("native", "both")),
    KeySpec(re.compile(r"^hosts\.([A-Za-z0-9_-]+)\.(command|path)$"), _layers("U"), "str"),
    KeySpec(re.compile(r"^hosts\.([A-Za-z0-9_-]+)\.timeout$"), _layers("U"), "int_ge_1"),
    KeySpec(re.compile(r"^install\.repos$"), _layers("U"), "str_list"),
    KeySpec(CYCLE_KEY_RE, _layers("URP"), "cycle"),
    KeySpec(re.compile(r"^iterate\.labels$"), _layers("URPW"), "str_list"),
    KeySpec(re.compile(r"^iterate\.verify$"), _layers("URPW"), "str"),
    KeySpec(re.compile(r"^iterate\.auto_review$"), _layers("URPW"), "bool"),
    KeySpec(re.compile(r"^iterate\.review_cycle$"), _layers("URPW"), "cycle"),
    KeySpec(re.compile(r"^telemetry\.enabled$"), _layers("URP"), "bool"),
    KeySpec(re.compile(r"^telemetry\.log_path$"), _layers("UP"), "str"),
    KeySpec(re.compile(r"^telemetry\.pool$"), _layers("UP"), "str"),
)


def match_key_spec(key: str) -> KeySpec | None:
    for spec in KEY_SPECS:
        if spec.pattern.match(key):
            return spec
    return None


def is_removed_key(key: str) -> bool:
    return key in REMOVED_KEYS or key.startswith("aliases.")


def is_deferred_key(key: str) -> bool:
    return any(pat.match(key) for pat in DEFERRED_KEY_PATTERNS)


def validate_value_type(spec: KeySpec, value: Any, *, allow_custom: bool = False) -> str | None:
    kind = spec.kind
    if kind == "bool":
        if not isinstance(value, bool):
            return f"expected boolean, got {type(value).__name__}"
        return None
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            return f"expected integer, got {type(value).__name__}"
        return None
    if kind == "int_ge_1":
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            return f"expected integer >= 1, got {value!r}"
        return None
    if kind == "percent":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not (0 < value <= 100):
            return f"expected percentage in (0, 100], got {value!r}"
        return None
    if kind == "str":
        if not isinstance(value, str):
            return f"expected string, got {type(value).__name__}"
        return None
    if kind == "str_list":
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            return "expected list of strings"
        return None
    if kind == "enum":
        if not isinstance(value, str) or value not in spec.enum_values:
            allowed = ", ".join(spec.enum_values)
            return f"expected one of [{allowed}], got {value!r}"
        return None
    if kind == "dismissed_checks":
        if not isinstance(value, list):
            return "expected list of {setting, user, repo} objects"
        for item in value:
            if not isinstance(item, dict):
                return "expected list of {setting, user, repo} objects"
            if set(item.keys()) != {"setting", "user", "repo"}:
                return "each dismissed check must have keys {setting, user, repo}"
            if not isinstance(item["setting"], str):
                return "dismissed check 'setting' must be a string"
            if not isinstance(item["user"], bool) or not isinstance(item["repo"], bool):
                return "dismissed check 'user' and 'repo' must be booleans"
        return None
    if kind == "worktree_sync":
        if isinstance(value, str) and value in ("link", "copy", "off"):
            return None
        if isinstance(value, dict):
            allowed_keys = {"copy", "exclude"}
            if not set(value.keys()).issubset(allowed_keys) or "copy" not in value:
                return "worktree.sync mapping must be 'link', 'copy', 'off', or {copy, exclude}"
            if not isinstance(value.get("copy"), bool):
                return "worktree.sync 'copy' must be a boolean"
            excl = value.get("exclude", [])
            if not isinstance(excl, list) or not all(isinstance(x, str) for x in excl):
                return "worktree.sync 'exclude' must be a list of strings"
            return None
        return "worktree.sync value must be 'link', 'copy', 'off', or {copy, exclude}"
    if kind == "template_spec":
        if isinstance(value, (str, list, dict)):
            return None
        return "ui.templates entry must be a string, list, or mapping"
    if kind == "cycle":
        return validate_cycle(value, allow_custom=allow_custom)
    return None
