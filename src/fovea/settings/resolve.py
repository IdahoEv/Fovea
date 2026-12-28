"""Settings merging, base-branch check protection, validation, and explanation."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from fovea.contracts import CheckRequirement, ConfigIssue, SettingProvenance
from fovea.settings.cycles import CYCLE_KEYS, extract_review_names, is_cycle_key
from fovea.settings.layers import LayerData, SettingsContext
from fovea.settings.schema import (
    RENAMED_KEYS,
    VALID_MERGE_CONDITIONS,
    is_deferred_key,
    is_removed_key,
    match_key_spec,
    validate_value_type,
)

_REVIEW_KEY_RE = re.compile(r"^reviews\.([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)$")
_COND_KEY_RE = re.compile(r"^merge\.conditions\.(checks|approval|clean)\.required$")
_CYCLE_LAYER_RANK = {"D": 0, "R": 1, "R (base branch)": 1, "U": 2, "P": 3, "W": 4, "flag": 5}


def _is_combined_list_key(key: str) -> bool:
    m = _REVIEW_KEY_RE.match(key)
    return bool(m and m.group(2) == "require")


def _combine_lists(chain: list[SettingProvenance]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for prov in chain:
        if not isinstance(prov.value, list):
            continue
        for item in prov.value:
            if isinstance(item, str) and item not in seen:
                seen.add(item)
                merged.append(item)
    return merged


def _is_required_check_key(key: str) -> bool:
    if _COND_KEY_RE.match(key):
        return True
    m = _REVIEW_KEY_RE.match(key)
    return bool(m and m.group(2) in ("required", "enabled", "source", "reviewer"))


def _base_branch_protected_entries(
    base_layer: LayerData | None,
) -> tuple[dict[str, SettingProvenance], set[str], set[tuple[str, str]]]:
    """Return protected base-branch entries for any review or condition with required: true."""
    protected: dict[str, SettingProvenance] = {}
    protected_reviews: set[str] = set()
    protected_source_reviewer: set[tuple[str, str]] = set()
    if base_layer is None or base_layer.parse_error:
        return protected, protected_reviews, protected_source_reviewer

    for key, val in base_layer.values.items():
        m = _REVIEW_KEY_RE.match(key)
        if m and m.group(2) == "required" and val is True:
            protected_reviews.add(m.group(1))
        mc = _COND_KEY_RE.match(key)
        if mc and val is True:
            protected[key] = SettingProvenance(
                key=key,
                value=True,
                layer="R (base branch)",
                file=base_layer.file,
                line=base_layer.lines.get(key, 1),
            )

    for rname in protected_reviews:
        prefix = f"reviews.{rname}."
        src = str(base_layer.values.get(f"{prefix}source", rname if rname in ("local", "github", "human") else ""))
        rev = str(base_layer.values.get(f"{prefix}reviewer", ""))
        if src:
            protected_source_reviewer.add((src, rev))
        for key, val in base_layer.values.items():
            if key == f"{prefix}runners":
                continue
            if key.startswith(prefix):
                protected[key] = SettingProvenance(
                    key=key,
                    value=val,
                    layer="R (base branch)",
                    file=base_layer.file,
                    line=base_layer.lines.get(key, 1),
                )
        # Ensure defaults for enabled/required if not explicitly written on the entry
        req_key = f"{prefix}required"
        en_key = f"{prefix}enabled"
        if en_key not in protected:
            protected[en_key] = SettingProvenance(
                key=en_key,
                value=True,
                layer="R (base branch)",
                file=base_layer.file,
                line=base_layer.lines.get(req_key, 1),
            )

    return protected, protected_reviews, protected_source_reviewer


def _effective_chain(ctx: SettingsContext) -> dict[str, list[SettingProvenance]]:
    """Build ordered provenance history (weakest to strongest) for every key across active layers."""
    history: dict[str, list[SettingProvenance]] = {}
    protected_entries, protected_reviews, protected_src_rev = _base_branch_protected_entries(
        ctx.base_repo_layer
    )

    # Identify any worktree R review names that collide on (source, reviewer) with a base-branch required review
    r_colliding_reviews: set[str] = set()
    for layer in ctx.layers:
        if layer.code == "R":
            r_review_names = {
                m.group(1)
                for k in layer.values
                if (m := _REVIEW_KEY_RE.match(k)) is not None
            }
            for rname in r_review_names:
                src = str(
                    layer.values.get(
                        f"reviews.{rname}.source",
                        rname if rname in ("local", "github", "human") else "",
                    )
                )
                rev = str(layer.values.get(f"reviews.{rname}.reviewer", ""))
                if (src, rev) in protected_src_rev:
                    r_colliding_reviews.add(rname)

    base_inserted = False

    def _insert_base() -> None:
        nonlocal base_inserted
        if base_inserted:
            return
        base_inserted = True
        for bkey, bprov in protected_entries.items():
            history.setdefault(bkey, []).append(bprov)

    for layer in ctx.layers:
        if layer.parse_error:
            continue
        if layer.code in ("P", "W", "flag") and not base_inserted:
            _insert_base()

        for key, val in layer.values.items():
            if is_removed_key(key) or key in RENAMED_KEYS or is_deferred_key(key):
                continue
            spec = match_key_spec(key)
            if spec is None:
                continue
            if layer.code != "flag" and layer.code not in spec.allowed_layers:
                continue
            if validate_value_type(spec, val, allow_custom=(layer.code in ("U", "P"))) is not None:
                continue

            if layer.code == "R":
                m = _REVIEW_KEY_RE.match(key)
                if m and (m.group(1) in protected_reviews or m.group(1) in r_colliding_reviews):
                    continue
                if key in protected_entries:
                    continue

            if layer.code == "flag" and _is_required_check_key(key) and val is False:
                # Command flags cannot turn off a required check
                cur = history.get(key)
                if cur and cur[-1].value is True:
                    continue

            history.setdefault(key, []).append(
                SettingProvenance(
                    key=key,
                    value=val,
                    layer=layer.code,
                    file=layer.file,
                    line=layer.lines.get(key, 1),
                )
            )

        if layer.code == "R":
            _insert_base()

    if not base_inserted:
        _insert_base()

    # ADR-0017: for cycles.*, U and P beat R (R applies only where neither sets one).
    for key, provs in history.items():
        if is_cycle_key(key) and len(provs) > 1:
            provs.sort(key=lambda p: _CYCLE_LAYER_RANK.get(p.layer, 0))

    # Implicit source default for reviews.local and reviews.github when defined in upper layers
    review_names = {
        m.group(1)
        for k in history
        if (m := _REVIEW_KEY_RE.match(k)) is not None
    }
    for rname in sorted(review_names):
        src_key = f"reviews.{rname}.source"
        if src_key not in history and rname in ("local", "github", "human"):
            first_prov = next(
                history[k][0] for k in history if k.startswith(f"reviews.{rname}.")
            )
            history[src_key] = [
                SettingProvenance(
                    key=src_key,
                    value=rname,
                    layer=first_prov.layer,
                    file=first_prov.file,
                    line=first_prov.line,
                )
            ]

    return history


def resolve_launcher(ctx: SettingsContext, history: dict[str, list[SettingProvenance]] | None = None) -> SettingProvenance:
    chain = (history if history is not None else _effective_chain(ctx)).get("launch.launcher")
    if chain:
        return chain[-1]
    tool = ctx.calling_tool.strip().lower()
    if tool == "claude" and ctx.platform == "darwin":
        val = "bg"
    elif tool == "opencode":
        val = "opencode"
    elif tool == "codex":
        val = "codex"
    elif tool == "agy":
        val = "agy"
    else:
        val = "none"
    source = f"<calling session tool: {tool or 'none'}>"
    return SettingProvenance(key="launch.launcher", value=val, layer="D", file=source, line=0)


def resolve(key: str, ctx: SettingsContext, default: Any = None) -> Any:
    history = _effective_chain(ctx)
    if key == "launch.launcher" and key not in history:
        return resolve_launcher(ctx, history).value
    chain = history.get(key)
    if not chain:
        return default
    if _is_combined_list_key(key):
        return _combine_lists(chain)
    return chain[-1].value


def resolve_all(ctx: SettingsContext) -> dict[str, Any]:
    history = _effective_chain(ctx)
    out = {
        k: _combine_lists(v) if _is_combined_list_key(k) else v[-1].value
        for k, v in history.items()
        if v
    }
    if "launch.launcher" not in out:
        out["launch.launcher"] = resolve_launcher(ctx, history).value
    return out


def explain_key(key: str, ctx: SettingsContext) -> tuple[SettingProvenance | None, tuple[SettingProvenance, ...]]:
    """Return (winning_provenance, overridden_provenances_strongest_first) for a dotted key."""
    history = _effective_chain(ctx)
    if key == "launch.launcher" and key not in history:
        return resolve_launcher(ctx, history), ()
    chain = history.get(key)
    if not chain:
        return None, ()
    winner = chain[-1]
    if _is_combined_list_key(key):
        winner = replace(winner, value=_combine_lists(chain))
    overridden = tuple(reversed(chain[:-1]))
    return winner, overridden


def explain_checks(ctx: SettingsContext) -> tuple[CheckRequirement, ...]:
    """Return all required checks (and any check required at a lower layer and waived in P/W/R)."""
    history = _effective_chain(ctx)
    reqs: list[CheckRequirement] = []

    review_names = sorted(
        {m.group(1) for k in history if (m := _REVIEW_KEY_RE.match(k)) is not None}
    )
    for rname in review_names:
        req_key = f"reviews.{rname}.required"
        en_key = f"reviews.{rname}.enabled"
        req_chain = history.get(req_key, [])
        en_chain = history.get(en_key, [])
        req_provs = [p for p in req_chain if p.value is True]
        if not req_provs:
            continue
        winner_req = req_chain[-1]
        strongest_true = req_provs[-1]
        is_enabled = bool(en_chain[-1].value) if en_chain else True
        waived_layer = ""
        waived_file = ""
        waived_line = 0
        if winner_req.value is False:
            waived_layer = winner_req.layer
            waived_file = winner_req.file
            waived_line = winner_req.line
        reqs.append(
            CheckRequirement(
                check_key=req_key,
                kind="review",
                name=rname,
                required=bool(winner_req.value),
                enabled=is_enabled,
                source_layer=strongest_true.layer,
                source_file=strongest_true.file,
                source_line=strongest_true.line,
                base_branch_enforced=(strongest_true.layer == "R (base branch)"),
                waived_by_layer=waived_layer,
                waived_by_file=waived_file,
                waived_by_line=waived_line,
            )
        )

    for cond in VALID_MERGE_CONDITIONS:
        req_key = f"merge.conditions.{cond}.required"
        req_chain = history.get(req_key, [])
        req_provs = [p for p in req_chain if p.value is True]
        if not req_provs:
            continue
        winner_req = req_chain[-1]
        strongest_true = req_provs[-1]
        waived_layer = ""
        waived_file = ""
        waived_line = 0
        if winner_req.value is False:
            waived_layer = winner_req.layer
            waived_file = winner_req.file
            waived_line = winner_req.line
        reqs.append(
            CheckRequirement(
                check_key=req_key,
                kind="condition",
                name=cond,
                required=bool(winner_req.value),
                enabled=True,
                source_layer=strongest_true.layer,
                source_file=strongest_true.file,
                source_line=strongest_true.line,
                base_branch_enforced=(strongest_true.layer == "R (base branch)"),
                waived_by_layer=waived_layer,
                waived_by_file=waived_file,
                waived_by_line=waived_line,
            )
        )

    return tuple(reqs)


def validate_context(ctx: SettingsContext) -> tuple[ConfigIssue, ...]:
    """Validate all active layers in ctx and return errors and warnings."""
    issues: list[ConfigIssue] = []

    all_layers: list[LayerData] = list(ctx.layers)
    if ctx.base_repo_layer is not None:
        all_layers.append(ctx.base_repo_layer)

    for layer in all_layers:
        layer_code = "R" if layer.code == "R_base" else layer.code
        if layer.parse_error:
            issues.append(
                ConfigIssue(
                    severity="error",
                    layer=layer.code,
                    file=layer.file,
                    line=layer.parse_error_line,
                    key="<yaml>",
                    message=f"YAML parse error: {layer.parse_error}",
                )
            )
            continue

        for key, val in layer.values.items():
            line_no = layer.lines.get(key, 1)
            if key in RENAMED_KEYS:
                target = RENAMED_KEYS[key]
                issues.append(
                    ConfigIssue(
                        severity="error",
                        layer=layer.code,
                        file=layer.file,
                        line=line_no,
                        key=key,
                        message=f"{key} is no longer supported in v0; use {target}",
                    )
                )
                continue
            if is_removed_key(key):
                issues.append(
                    ConfigIssue(
                        severity="warning",
                        layer=layer.code,
                        file=layer.file,
                        line=line_no,
                        key=key,
                        message=f"{key} was removed in v0 and has no effect",
                    )
                )
                continue
            if is_deferred_key(key):
                issues.append(
                    ConfigIssue(
                        severity="error",
                        layer=layer.code,
                        file=layer.file,
                        line=line_no,
                        key=key,
                        message=f"{key} is deferred to a later milestone and is not accepted in M1",
                    )
                )
                continue
            spec = match_key_spec(key)
            if spec is None:
                issues.append(
                    ConfigIssue(
                        severity="error",
                        layer=layer.code,
                        file=layer.file,
                        line=line_no,
                        key=key,
                        message=f"unknown setting key: {key}",
                    )
                )
                continue
            if layer_code != "flag" and layer_code not in spec.allowed_layers:
                allowed = ", ".join(sorted(spec.allowed_layers - {"D"}))
                issues.append(
                    ConfigIssue(
                        severity="error",
                        layer=layer.code,
                        file=layer.file,
                        line=line_no,
                        key=key,
                        message=f"{key} is not allowed in layer {layer_code} (allowed: {allowed})",
                    )
                )
                continue
            type_err = validate_value_type(spec, val, allow_custom=(layer_code in ("U", "P")))
            if type_err is not None:
                issues.append(
                    ConfigIssue(
                        severity="error",
                        layer=layer.code,
                        file=layer.file,
                        line=line_no,
                        key=key,
                        message=f"invalid value for {key}: {type_err}",
                    )
                )

    history = _effective_chain(ctx)

    # Check merged reviews for:
    # 1. required: true with enabled: false
    # 2. duplicate (source, reviewer) or two unnamed reviews for the same source
    raw_review_names = {m.group(1) for k in history if (m := _REVIEW_KEY_RE.match(k)) is not None}
    review_names = sorted(
        raw_review_names,
        key=lambda n: (0 if n in ("local", "github", "human") else 1, n),
    )
    seen_source_reviewer: dict[tuple[str, str], tuple[str, SettingProvenance]] = {}
    required_enabled_reviews: list[str] = []
    for rname in review_names:
        req_chain = history.get(f"reviews.{rname}.required", [])
        en_chain = history.get(f"reviews.{rname}.enabled", [])
        src_chain = history.get(f"reviews.{rname}.source", [])
        rev_chain = history.get(f"reviews.{rname}.reviewer", [])

        is_req = bool(req_chain[-1].value) if req_chain else False
        is_en = bool(en_chain[-1].value) if en_chain else True
        if is_req and is_en:
            required_enabled_reviews.append(rname)

        if is_req and not is_en:
            culprit = en_chain[-1] if (en_chain and not en_chain[-1].value) else req_chain[-1]
            issues.append(
                ConfigIssue(
                    severity="error",
                    layer=culprit.layer,
                    file=culprit.file,
                    line=culprit.line,
                    key=f"reviews.{rname}",
                    message=f"reviews.{rname} cannot set required: true with enabled: false (to waive, set required: false)",
                )
            )

        if not src_chain:
            anchor = next(history[k][0] for k in history if k.startswith(f"reviews.{rname}."))
            issues.append(
                ConfigIssue(
                    severity="error",
                    file=anchor.file,
                    line=anchor.line,
                    layer=anchor.layer,
                    key=f"reviews.{rname}.source",
                    message=f"reviews.{rname}.source is missing",
                )
            )
            continue

        src_val = str(src_chain[-1].value)
        rev_val = str(rev_chain[-1].value) if rev_chain else ""
        pair = (src_val, rev_val)
        prov = (rev_chain[-1] if rev_chain else src_chain[-1])
        if pair in seen_source_reviewer:
            other_name, _ = seen_source_reviewer[pair]
            desc = f"source={src_val!r}, reviewer={rev_val!r}" if rev_val else f"source={src_val!r} with no reviewer"
            issues.append(
                ConfigIssue(
                    severity="error",
                    layer=prov.layer,
                    file=prov.file,
                    line=prov.line,
                    key=f"reviews.{rname}",
                    message=f"duplicate review configuration for {desc} across reviews.{other_name} and reviews.{rname}",
                )
            )
        else:
            seen_source_reviewer[pair] = (rname, prov)

    # Every effective cycle must include every effective required+enabled review.
    if required_enabled_reviews:
        for cycle_key in CYCLE_KEYS:
            cycle_chain = history.get(cycle_key)
            if not cycle_chain:
                continue
            winner = cycle_chain[-1]
            if winner.layer == "D":
                continue
            used_reviews = extract_review_names(winner.value)
            for rname in required_enabled_reviews:
                if rname not in used_reviews:
                    issues.append(
                        ConfigIssue(
                            severity="error",
                            layer=winner.layer,
                            file=winner.file,
                            line=winner.line,
                            key=cycle_key,
                            message=f"{cycle_key} omits required review {rname!r}",
                        )
                    )

    # Weakened-check warning: when R weakens a required check (or enabled check) set in U
    dismissed: list[dict[str, Any]] = []
    dismissed_chain = history.get("warnings.dismissed_checks", [])
    if dismissed_chain and isinstance(dismissed_chain[-1].value, list):
        dismissed = dismissed_chain[-1].value

    u_layer = next((lyr for lyr in ctx.layers if lyr.code == "U" and not lyr.parse_error), None)
    r_layer = next((lyr for lyr in ctx.layers if lyr.code == "R" and not lyr.parse_error), None)
    if u_layer is not None and r_layer is not None:
        for key, u_val in u_layer.values.items():
            if not _is_required_check_key(key) or u_val is not True:
                continue
            # Check if R explicitly sets it to False and base branch didn't override R
            if r_layer.values.get(key) is False:
                effective_chain = history.get(key, [])
                if any(p.layer == "R (base branch)" and p.value is True for p in effective_chain):
                    continue
                is_dismissed = any(
                    d.get("setting") == key and d.get("user") is True and d.get("repo") is False
                    for d in dismissed
                )
                if not is_dismissed:
                    r_line = r_layer.lines.get(key, 1)
                    issues.append(
                        ConfigIssue(
                            severity="warning",
                            layer="R",
                            file=r_layer.file,
                            line=r_line,
                            key=key,
                            message=f"repo config {r_layer.file}:{r_line} weakens user check {key} (user: true -> repo: false)",
                        )
                    )

    return tuple(issues)
