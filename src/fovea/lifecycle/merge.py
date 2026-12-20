"""Merge preflight: required reviews/conditions and merge-method resolution."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import explain_checks, resolve_all

METHODS = {
    "merge": "mergeCommitAllowed",
    "squash": "squashMergeAllowed",
    "rebase": "rebaseMergeAllowed",
}

STOP_REASONS = {
    "merge-method-ambiguous": (
        "several merge methods are allowed and git.merge_method is unset; set it in Fovea settings"
    ),
    "merge-method-not-allowed": "the configured git.merge_method is not enabled on this repository",
    "merge-method-unknown": (
        "could not read the repository's merge settings from GitHub; set git.merge_method"
    ),
    "merge-failed": "GitHub refused the merge",
    "not-merged": (
        "GitHub accepted the merge request but the PR is not merged (queued or auto-merge); "
        "nothing was deleted"
    ),
    "merge-state-unknown": (
        "GitHub accepted the merge request but the PR state could not be read; check the PR on "
        "GitHub before deleting the branch (nothing was deleted)"
    ),
}

PASSING_CONDITION = {
    "checks": "passing",
    "approval": "approved",
    "clean": "clean",
}

KNOWN_CONDITION_VALUES: dict[str, frozenset[str]] = {
    "checks": frozenset({"passing", "failing", "pending", "none", "unknown"}),
    "approval": frozenset({"approved", "changes_requested", "review_required", "none", "unknown"}),
    "clean": frozenset({"clean", "conflicting", "unknown"}),
}


@dataclass(frozen=True)
class RequiredFailure:
    key: str
    kind: str
    name: str
    state: str
    unknown: bool
    file: str
    line: int

    @property
    def status(self) -> str:
        return "unknown" if self.unknown else "unmet"

    @property
    def location(self) -> str:
        if self.file.endswith(" (base branch)"):
            base = self.file.removesuffix(" (base branch)")
            return f"{base}:{self.line} (base branch)"
        return f"{self.file}:{self.line}"


def resolve_method(
    configured: str | None,
    allowed: Mapping[str, object] | None,
) -> tuple[str, str]:
    """(method, "") or ("", stop-reason). `allowed` is None when unreadable."""
    if configured:
        allowed_key = METHODS.get(configured)
        if allowed_key is None:
            return "", "merge-method-not-allowed"
        if allowed is not None and not bool(allowed.get(allowed_key)):
            return "", "merge-method-not-allowed"
        return configured, ""
    if allowed is None:
        return "", "merge-method-unknown"
    enabled = [method for method, key in METHODS.items() if bool(allowed.get(key))]
    if "merge" in enabled:
        return "merge", ""
    if len(enabled) == 1:
        return enabled[0], ""
    return "", "merge-method-ambiguous"


def _review_state(entries: list[Mapping[str, Any]]) -> str:
    parts: list[str] = []
    for entry in entries:
        status = str(entry.get("status", "") or "unknown")
        round_number = entry.get("round", 0)
        if not isinstance(round_number, int) or isinstance(round_number, bool):
            round_number = 0
        part = f"{status}, round {round_number}"
        if part not in parts:
            parts.append(part)
    return "; ".join(parts) or "unknown"


def _review_failure(
    key: str,
    name: str,
    *,
    record: Mapping[str, Any] | None,
    record_error: str,
    values: Mapping[str, Any],
    file: str,
    line: int,
) -> RequiredFailure | None:
    if record_error:
        return RequiredFailure(key, "review", name, f"record unreadable: {record_error}", True, file, line)
    if record is None:
        return RequiredFailure(key, "review", name, "no workstream record", True, file, line)
    source = str(values.get(f"reviews.{name}.source", "") or "")
    if not source and name in ("local", "github", "human"):
        source = name
    reviewer = str(values.get(f"reviews.{name}.reviewer", "") or "")
    if not source:
        return RequiredFailure(key, "review", name, f"reviews.{name}.source is missing", True, file, line)
    raw_reviews = record.get("reviews", [])
    if not isinstance(raw_reviews, list):
        return RequiredFailure(key, "review", name, "review record is unreadable", True, file, line)
    matches: list[Mapping[str, Any]] = []
    for entry in raw_reviews:
        if not isinstance(entry, Mapping):
            continue
        if str(entry.get("source", "")) != source:
            continue
        if reviewer and entry.get("reviewer") and str(entry.get("reviewer")) != reviewer:
            continue
        matches.append(entry)
    if not matches:
        label = f"{source}/{reviewer}" if reviewer else source
        return RequiredFailure(key, "review", name, f"no {label} review recorded", False, file, line)
    if any(str(entry.get("status", "")) != "accepted" for entry in matches):
        return RequiredFailure(key, "review", name, _review_state(matches), False, file, line)
    return None


def _condition_failure(
    key: str,
    name: str,
    *,
    conditions: Mapping[str, str] | None,
    file: str,
    line: int,
) -> RequiredFailure | None:
    if conditions is None:
        return RequiredFailure(key, "condition", name, "unknown", True, file, line)
    raw = conditions.get(name, "unknown")
    value = str(raw) if raw is not None else "unknown"
    if value == PASSING_CONDITION[name]:
        return None
    known = KNOWN_CONDITION_VALUES.get(name, frozenset())
    unknown = value not in known or value == "unknown"
    return RequiredFailure(
        key,
        "condition",
        name,
        value or "unknown",
        unknown,
        file,
        line,
    )


def evaluate_required_checks(
    ctx: SettingsContext,
    record: Mapping[str, Any] | None,
    *,
    record_error: str = "",
    conditions: Mapping[str, str] | None = None,
) -> tuple[RequiredFailure, ...]:
    """Every required review/condition that is not accepted or whose state is unknown."""
    values = resolve_all(ctx)
    failures: list[RequiredFailure] = []
    for req in explain_checks(ctx):
        if not req.required:
            continue
        if req.kind == "review":
            review_failure = _review_failure(
                req.check_key,
                req.name,
                record=record,
                record_error=record_error,
                values=values,
                file=req.source_file,
                line=req.source_line,
            )
            if review_failure is not None:
                failures.append(review_failure)
        else:
            condition_failure = _condition_failure(
                req.check_key,
                req.name,
                conditions=conditions,
                file=req.source_file,
                line=req.source_line,
            )
            if condition_failure is not None:
                failures.append(condition_failure)
    return tuple(failures)
