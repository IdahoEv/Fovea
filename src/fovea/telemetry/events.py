"""M1a v0 telemetry event catalog: per-type field allowlists, enums, and free-text caps."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SCHEMA_VERSION = 0

COMMON_FIELDS = (
    "schema_version",
    "event_id",
    "type",
    "time",
    "logged_at",
    "pool",
    "host_id",
    "seq",
    "producer",
    "producer_version",
    "quality",
)
CONTEXT_FIELDS = ("tool", "session_id", "workstream_id", "repo", "tickets")
QUALITIES = ("measured", "estimated", "reported", "inferred")

TITLE_CAP = 120
TRACKER_CAP = 100
REQUEST_CAP = 200
EFFORT_CAP = 40


class TelemetryError(Exception):
    """An event failed validation or could not be persisted."""


@dataclass(frozen=True)
class FieldSpec:
    required: bool = False
    enum: tuple[str, ...] = ()
    cap: int = 0
    kind: str = "str"  # "str" | "int" | "str_list" | "tickets" | "described_tickets" | "prs" | "object"


@dataclass(frozen=True)
class EventSpec:
    fields: dict[str, FieldSpec] = field(default_factory=dict)


_DESCRIPTION_FIELDS: dict[str, FieldSpec] = {
    "slug": FieldSpec(required=True),
    "repo": FieldSpec(required=True),
    "branch": FieldSpec(required=True),
    "tickets": FieldSpec(required=True, kind="described_tickets"),
    "title": FieldSpec(cap=TITLE_CAP),
    "workstream_type": FieldSpec(cap=TRACKER_CAP),
    "group": FieldSpec(cap=TRACKER_CAP),
}

STAGES = ("plan", "wip", "review", "done")

CATALOG: dict[str, EventSpec] = {
    "workstream.created": EventSpec(
        {
            "origin": FieldSpec(required=True, enum=("ticket", "iterate", "talk", "request")),
            **_DESCRIPTION_FIELDS,
            "from_session_id": FieldSpec(),
        }
    ),
    "workstream.updated": EventSpec(dict(_DESCRIPTION_FIELDS)),
    "workstream.stage": EventSpec({"stage": FieldSpec(required=True, enum=STAGES)}),
    "workstream.closed": EventSpec(
        {
            "outcome": FieldSpec(required=True, enum=("finished", "dropped")),
            "stage": FieldSpec(required=True, enum=STAGES),
            "repo": FieldSpec(required=True),
            "slug": FieldSpec(required=True),
            "tickets": FieldSpec(required=True, kind="described_tickets"),
            "prs": FieldSpec(required=True, kind="prs"),
            "pr_state": FieldSpec(required=True, enum=("refreshed", "stale")),
            "title": FieldSpec(required=True, cap=TITLE_CAP),
            "workstream_type": FieldSpec(cap=TRACKER_CAP),
            "drop_reason": FieldSpec(cap=REQUEST_CAP),
        }
    ),
    "session.linked": EventSpec(
        {
            "role": FieldSpec(required=True, enum=("lead", "helper")),
            "reason": FieldSpec(
                required=True,
                enum=("created", "declared", "promoted", "takeover", "lead_check", "resume", "fork", "clear", "subagent", "handoff"),
            ),
            "replaced_session_id": FieldSpec(),
        }
    ),
    "session.unlinked": EventSpec(
        {"reason": FieldSpec(required=True, enum=("purpose", "finished", "dropped", "gone"))}
    ),
    "session.destroyed": EventSpec(
        {
            "tool": FieldSpec(required=True),
            "native_id": FieldSpec(required=True),
            "transcript_path": FieldSpec(),
            "transcript_gap": FieldSpec(enum=("unsupported",)),
        }
    ),
    "attention.opened": EventSpec(
        {
            "wait_id": FieldSpec(required=True),
            "scope": FieldSpec(required=True, enum=("session", "workstream")),
            "cause": FieldSpec(required=True, cap=TRACKER_CAP),
            "request": FieldSpec(cap=REQUEST_CAP),
            "effort": FieldSpec(cap=EFFORT_CAP),
            "subject": FieldSpec(kind="object"),
        }
    ),
    "attention.closed": EventSpec(
        {
            "wait_id": FieldSpec(required=True),
            "cleared_by": FieldSpec(
                required=True,
                enum=(
                    "reply",
                    "command",
                    "subject_changed",
                    "stage",
                    "session_exit",
                    "session_clear",
                    "session_removed",
                    "lead_replaced",
                    "clear_alert",
                    "destroyed",
                    "sweep",
                ),
            ),
            "resolution": FieldSpec(
                required=True, enum=("answered", "approved", "denied", "cancelled", "unknown")
            ),
            "input_chars": FieldSpec(kind="int"),
            "input_kind": FieldSpec(enum=("typed", "pasted", "dictated", "mixed", "unknown")),
        }
    ),
    "review.state": EventSpec(
        {
            "source": FieldSpec(required=True, cap=TRACKER_CAP),
            "change": FieldSpec(
                required=True,
                enum=("planned", "round_started", "round_ended", "accepted", "reset", "removed", "summary"),
            ),
            "status": FieldSpec(enum=("planned", "running", "accepted", "removed")),
            "round": FieldSpec(kind="int"),
            "reviewer": FieldSpec(cap=TRACKER_CAP),
            "head_sha": FieldSpec(cap=64),
            "fixed": FieldSpec(kind="int"),
            "dismissed": FieldSpec(kind="int"),
            "deferred": FieldSpec(kind="int"),
            "findings_count": FieldSpec(kind="int"),
        }
    ),
    "project_review.run": EventSpec(
        {
            "run_id": FieldSpec(required=True, cap=64),
            "outcome": FieldSpec(required=True, enum=("completed", "skipped", "aborted")),
            "default_branch": FieldSpec(cap=TRACKER_CAP),
            "head_sha": FieldSpec(cap=64),
            "window_days": FieldSpec(kind="int"),
            "tracker_status": FieldSpec(enum=("ok", "unavailable", "error", "skipped")),
            "lenses_run": FieldSpec(cap=TRACKER_CAP, kind="str_list"),
            "lenses_skipped": FieldSpec(cap=TRACKER_CAP, kind="str_list"),
            "findings_count": FieldSpec(kind="int"),
            "closures_count": FieldSpec(kind="int"),
        }
    ),
    "project_review.finding": EventSpec(
        {
            "run_id": FieldSpec(required=True, cap=64),
            "lens": FieldSpec(required=True, cap=TRACKER_CAP),
            "severity": FieldSpec(required=True, enum=("P0", "P1", "P2", "P3")),
            "status": FieldSpec(required=True, enum=("NEW", "KNOWN", "ALREADY TICKETED")),
            "finding_key": FieldSpec(required=True, cap=64),
            "recurring": FieldSpec(kind="int"),
        }
    ),
}

EVENT_TYPES = tuple(CATALOG)

_TICKET_ID_FIELDS = ("provider", "id")
_TICKET_DESCRIPTION_CAPS = {"title": TITLE_CAP, "type": TRACKER_CAP, "estimate": TRACKER_CAP}


def _cap(text: str, limit: int) -> str:
    return text if not limit or len(text) <= limit else text[:limit]


def _tickets(value: Any, *, described: bool, where: str) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise TelemetryError(f"{where}: tickets must be a list")
    out: list[dict[str, Any]] = []
    for i, ticket in enumerate(value):
        if not isinstance(ticket, dict):
            raise TelemetryError(f"{where}: tickets[{i}] must be an object")
        allowed = set(_TICKET_ID_FIELDS) | (set(_TICKET_DESCRIPTION_CAPS) | {"labels"} if described else set())
        extra = set(ticket) - allowed
        if extra:
            raise TelemetryError(f"{where}: tickets[{i}] has disallowed fields {sorted(extra)}")
        clean: dict[str, Any] = {}
        for key in _TICKET_ID_FIELDS:
            if not isinstance(ticket.get(key), str) or not ticket[key]:
                raise TelemetryError(f"{where}: tickets[{i}].{key} must be a non-empty string")
            clean[key] = ticket[key]
        for key, limit in _TICKET_DESCRIPTION_CAPS.items():
            if key in ticket and ticket[key] is not None:
                clean[key] = _cap(str(ticket[key]), limit)
        if "labels" in ticket:
            labels = ticket["labels"]
            if not isinstance(labels, list):
                raise TelemetryError(f"{where}: tickets[{i}].labels must be a list")
            clean["labels"] = [_cap(str(label), TRACKER_CAP) for label in labels]
        out.append(clean)
    return out


def _prs(value: Any, where: str) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise TelemetryError(f"{where}: prs must be a list")
    out: list[dict[str, Any]] = []
    for i, pr in enumerate(value):
        if not isinstance(pr, dict) or not isinstance(pr.get("number"), int):
            raise TelemetryError(f"{where}: prs[{i}] must be an object with an integer number")
        out.append({k: pr[k] for k in ("number", "state", "merged_at") if k in pr})
    return out


def _clean_field(name: str, spec: FieldSpec, value: Any, where: str) -> Any:
    if spec.kind == "int":
        if not isinstance(value, int) or isinstance(value, bool):
            raise TelemetryError(f"{where}: {name} must be an integer")
        return value
    if spec.kind == "str_list":
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise TelemetryError(f"{where}: {name} must be a list of strings")
        return [_cap(item, spec.cap) for item in value]
    if spec.kind == "described_tickets":
        return _tickets(value, described=True, where=where)
    if spec.kind == "tickets":
        return _tickets(value, described=False, where=where)
    if spec.kind == "prs":
        return _prs(value, where)
    if spec.kind == "object":
        if not isinstance(value, dict):
            raise TelemetryError(f"{where}: {name} must be an object")
        return value
    if not isinstance(value, str):
        raise TelemetryError(f"{where}: {name} must be a string")
    if spec.enum and value not in spec.enum:
        raise TelemetryError(f"{where}: {name} must be one of {list(spec.enum)}, got {value!r}")
    return _cap(value, spec.cap)


def clean_event_fields(event_type: str, fields: dict[str, Any]) -> dict[str, Any]:
    """Validate event-specific fields against the type allowlist and apply free-text caps."""
    spec = CATALOG.get(event_type)
    where = f"telemetry {event_type}"
    if spec is None:
        raise TelemetryError(f"unknown telemetry event type {event_type!r}")
    extra = set(fields) - set(spec.fields) - set(CONTEXT_FIELDS)
    if extra:
        raise TelemetryError(f"{where}: disallowed fields {sorted(extra)}")
    clean: dict[str, Any] = {}
    for name, fspec in spec.fields.items():
        if name not in fields or fields[name] is None:
            if fspec.required:
                raise TelemetryError(f"{where}: missing required field {name!r}")
            continue
        clean[name] = _clean_field(name, fspec, fields[name], where)
    _check_type_rules(event_type, clean, where)
    return clean


def _check_type_rules(event_type: str, clean: dict[str, Any], where: str) -> None:
    if event_type == "session.destroyed":
        has_path = bool(clean.get("transcript_path"))
        has_gap = "transcript_gap" in clean
        if has_path == has_gap:
            raise TelemetryError(f"{where}: exactly one of transcript_path or transcript_gap is required")
    if event_type == "review.state" and clean["change"] != "summary":
        for name in ("status", "round"):
            if name not in clean:
                raise TelemetryError(f"{where}: {name!r} is required unless change is 'summary'")


def clean_context(context: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in CONTEXT_FIELDS:
        value = context.get(name)
        if value in (None, "", []):
            continue
        if name == "tickets":
            out[name] = _tickets(value, described=False, where="telemetry context")
        elif not isinstance(value, str):
            raise TelemetryError(f"telemetry context: {name} must be a string")
        elif name == "repo" and value.startswith("/"):
            raise TelemetryError("telemetry context: repo must be owner/name or a directory name, not a path")
        else:
            out[name] = value
    return out
