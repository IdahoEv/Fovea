"""v0 schema validation for session, workstream, and open-workstream index records."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

SCHEMA_VERSION = 0

WORKSTREAM_ID_RE = re.compile(r"^ws-[0-9a-f]{12}$")
TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$")

SESSION_STATES = ("open", "ended")
END_REASONS = ("exit", "clear", "replaced", "removed", "unknown")
ROLES = ("lead", "helper")
SOURCES = ("user", "launcher", "agent")
SUMMARY_SOURCES_SESSION = ("user", "agent")
SUMMARY_SOURCES_WORKSTREAM = ("user", "ticket", "agent")
ACTIVITY_VALUES = ("working", "waiting", "idle")
STAGES = ("plan", "wip", "review", "done")
PR_STATES = ("open", "merged", "closed")
HEAD_SOURCES = ("push", "remote")
REVIEW_STATUSES = ("planned", "running", "accepted")


class RecordError(Exception):
    """A record could not be read or written."""


class SchemaVersionError(RecordError):
    """The record carries a schema_version this code does not understand."""


class RecordValidationError(RecordError):
    def __init__(self, kind: str, errors: list[str]) -> None:
        self.kind = kind
        self.errors = errors
        super().__init__(f"invalid {kind} record: " + "; ".join(errors))


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value: str) -> datetime:
    if not TIME_RE.match(value):
        raise ValueError(f"not a UTC time: {value!r}")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def check_schema_version(data: Any, kind: str) -> None:
    if not isinstance(data, dict):
        raise RecordValidationError(kind, ["record must be a JSON object"])
    version = data.get("schema_version")
    if isinstance(version, int) and not isinstance(version, bool) and version > SCHEMA_VERSION:
        raise SchemaVersionError(
            f"{kind} record has schema_version {version}; this Fovea understands "
            f"{SCHEMA_VERSION} and will not write it. Upgrade Fovea."
        )


class _Checker:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
        self.errors: list[str] = []

    def required(self, key: str) -> bool:
        if key not in self.data or self.data[key] is None:
            self.errors.append(f"missing required field {key!r}")
            return False
        return True

    def string(self, key: str, *, required: bool = False, nonempty: bool = True) -> None:
        if key not in self.data:
            if required:
                self.errors.append(f"missing required field {key!r}")
            return
        val = self.data[key]
        if not isinstance(val, str) or (nonempty and not val):
            self.errors.append(f"{key!r} must be a non-empty string")

    def enum(self, key: str, values: tuple[str, ...], *, required: bool = False) -> None:
        if key not in self.data:
            if required:
                self.errors.append(f"missing required field {key!r}")
            return
        if self.data[key] not in values:
            self.errors.append(f"{key!r} must be one of {list(values)}, got {self.data[key]!r}")

    def time(self, key: str, *, required: bool = False) -> None:
        if key not in self.data:
            if required:
                self.errors.append(f"missing required field {key!r}")
            return
        val = self.data[key]
        if not isinstance(val, str) or not TIME_RE.match(val):
            self.errors.append(f"{key!r} must be a UTC time like 2026-11-27T20:13:15Z, got {val!r}")

    def version(self) -> None:
        val = self.data.get("schema_version")
        if val != SCHEMA_VERSION or isinstance(val, bool):
            self.errors.append(f"schema_version must be {SCHEMA_VERSION}, got {val!r}")

    def paired(self, key: str, source_key: str, sources: tuple[str, ...]) -> None:
        if key in self.data:
            self.string(key)
            self.enum(source_key, sources, required=True)
        elif source_key in self.data:
            self.errors.append(f"{source_key!r} requires {key!r}")


def _attention_errors(entries: Any, *, allow_subject: bool) -> list[str]:
    if not isinstance(entries, list):
        return ["'attention' must be a list"]
    errors: list[str] = []
    seen: set[str] = set()
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(f"attention[{i}] must be an object")
            continue
        chk = _Checker(entry)
        chk.string("wait_id", required=True)
        chk.string("cause", required=True)
        chk.string("request", required=True, nonempty=False)
        chk.time("since", required=True)
        chk.string("holds_up", nonempty=False)
        chk.string("effort", nonempty=False)
        chk.time("cleared_at")
        if "subject" in entry:
            if not allow_subject:
                chk.errors.append("'subject' is allowed on workstream entries only")
            elif not isinstance(entry["subject"], dict):
                chk.errors.append("'subject' must be an object")
        wait_id = entry.get("wait_id")
        if isinstance(wait_id, str):
            if wait_id in seen:
                chk.errors.append(f"duplicate wait_id {wait_id!r}")
            seen.add(wait_id)
        errors.extend(f"attention[{i}]: {e}" for e in chk.errors)
    return errors


def session_errors(data: dict[str, Any]) -> list[str]:
    chk = _Checker(data)
    chk.version()
    chk.string("tool", required=True)
    chk.string("native_id", required=True)
    chk.string("id", required=True)
    if isinstance(data.get("tool"), str) and isinstance(data.get("native_id"), str):
        expected = f"{data['tool']}-{data['native_id']}"
        if data.get("id") != expected:
            chk.errors.append(f"'id' must be {expected!r}, got {data.get('id')!r}")
    chk.enum("state", SESSION_STATES, required=True)
    if data.get("state") == "ended":
        chk.enum("end_reason", END_REASONS, required=True)
    elif "end_reason" in data:
        chk.errors.append("'end_reason' is only allowed when state is 'ended'")
    chk.time("started_at", required=True)
    chk.time("updated_at", required=True)
    chk.string("repo")
    chk.string("cwd")
    chk.string("finished_cwd")
    if "workstream_id" in data:
        if not isinstance(data["workstream_id"], str) or not WORKSTREAM_ID_RE.match(data["workstream_id"]):
            chk.errors.append(f"'workstream_id' must match ws-<12 hex>, got {data['workstream_id']!r}")
        chk.enum("role", ROLES, required=True)
    elif "role" in data:
        chk.errors.append("'role' requires 'workstream_id'")
    chk.paired("purpose", "purpose_source", SOURCES)
    chk.paired("goal", "goal_source", SOURCES)
    chk.paired("summary", "summary_source", SUMMARY_SOURCES_SESSION)
    chk.string("previous_id")
    chk.string("transcript_path")
    chk.string("handoff_to")
    chk.string("handoff_from")
    if "handoff_pid" in data and not (isinstance(data["handoff_pid"], int) and data["handoff_pid"] > 0):
        chk.errors.append("'handoff_pid' must be a positive integer")
    if "process" in data:
        proc = data["process"]
        if (
            not isinstance(proc, dict)
            or not isinstance(proc.get("pid"), int)
            or isinstance(proc.get("pid"), bool)
        ):
            chk.errors.append("'process' must be {pid: int, started_at?: str}")
        elif "started_at" in proc and not isinstance(proc["started_at"], str):
            chk.errors.append("'process.started_at' must be a string")
    if "activity" in data:
        act = data["activity"]
        if not isinstance(act, dict):
            chk.errors.append("'activity' must be an object")
        else:
            sub = _Checker(act)
            sub.enum("value", ACTIVITY_VALUES, required=True)
            sub.time("updated_at", required=True)
            chk.errors.extend(f"activity: {e}" for e in sub.errors)
    if "attention" in data:
        chk.errors.extend(_attention_errors(data["attention"], allow_subject=False))
    if "herdr" in data and not isinstance(data["herdr"], dict):
        chk.errors.append("'herdr' must be an object")
    return chk.errors


def _ticket_errors(tickets: Any) -> list[str]:
    if not isinstance(tickets, list):
        return ["'tickets' must be a list"]
    errors: list[str] = []
    for i, ticket in enumerate(tickets):
        if not isinstance(ticket, dict):
            errors.append(f"tickets[{i}] must be an object")
            continue
        chk = _Checker(ticket)
        chk.string("provider", required=True)
        chk.string("id", required=True)
        chk.string("url", nonempty=False)
        chk.string("title", nonempty=False)
        errors.extend(f"tickets[{i}]: {e}" for e in chk.errors)
    return errors


def _pr_errors(prs: Any) -> list[str]:
    if not isinstance(prs, list):
        return ["'prs' must be a list"]
    errors: list[str] = []
    for i, pr in enumerate(prs):
        if not isinstance(pr, dict):
            errors.append(f"prs[{i}] must be an object")
            continue
        chk = _Checker(pr)
        if not isinstance(pr.get("number"), int) or isinstance(pr.get("number"), bool):
            chk.errors.append("'number' must be an integer")
        chk.enum("state", PR_STATES, required=True)
        if pr.get("state") == "merged":
            chk.time("merged_at", required=True)
        else:
            chk.time("merged_at")
        chk.string("url", nonempty=False)
        chk.string("title", nonempty=False)
        chk.string("head")
        if "head_source" in pr:
            chk.enum("head_source", HEAD_SOURCES)
            if "head" not in pr:
                chk.errors.append("'head_source' requires 'head'")
        errors.extend(f"prs[{i}]: {e}" for e in chk.errors)
    return errors


def _review_errors(reviews: Any) -> list[str]:
    if not isinstance(reviews, list):
        return ["'reviews' must be a list"]
    errors: list[str] = []
    seen: set[tuple[str, str]] = set()
    for i, review in enumerate(reviews):
        if not isinstance(review, dict):
            errors.append(f"reviews[{i}] must be an object")
            continue
        chk = _Checker(review)
        chk.string("source", required=True)
        chk.string("reviewer")
        chk.enum("status", REVIEW_STATUSES, required=True)
        rnd = review.get("round")
        if not isinstance(rnd, int) or isinstance(rnd, bool) or rnd < 0:
            chk.errors.append("'round' must be an integer >= 0")
        chk.time("updated_at", required=True)
        identity = (str(review.get("source", "")), str(review.get("reviewer", "")))
        if identity in seen:
            chk.errors.append(f"duplicate review entry for source={identity[0]!r} reviewer={identity[1]!r}")
        seen.add(identity)
        errors.extend(f"reviews[{i}]: {e}" for e in chk.errors)
    return errors


def _cycle_errors(cycle: Any) -> list[str]:
    if not isinstance(cycle, dict):
        return ["'cycle' must be an object"]
    errors: list[str] = []
    if not isinstance(cycle.get("name"), str) or not cycle.get("name"):
        errors.append("cycle: 'name' must be a non-empty string")
    if not isinstance(cycle.get("steps"), list):
        errors.append("cycle: 'steps' must be a list")
    for key in ("done", "exited", "ask"):
        value = cycle.get(key)
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            errors.append(f"cycle: {key!r} must be a list of strings")
    if not isinstance(cycle.get("heads"), dict):
        errors.append("cycle: 'heads' must be an object")
    for map_key in ("offsets", "baseline"):
        if map_key in cycle:
            mapping = cycle[map_key]
            if not isinstance(mapping, dict) or not all(
                isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and v >= 0
                for k, v in mapping.items()
            ):
                errors.append(f"cycle: {map_key!r} must map keys to non-negative integers")
    if "run" in cycle and not isinstance(cycle["run"], dict):
        errors.append("cycle: 'run' must be an object")
    return errors


def workstream_errors(data: dict[str, Any]) -> list[str]:
    chk = _Checker(data)
    chk.version()
    if not isinstance(data.get("id"), str) or not WORKSTREAM_ID_RE.match(data.get("id", "")):
        chk.errors.append(f"'id' must match ws-<12 hex>, got {data.get('id')!r}")
    chk.time("created_at")
    chk.time("updated_at", required=True)
    chk.string("slug", required=True)
    chk.string("title")
    chk.paired("summary", "summary_source", SUMMARY_SOURCES_WORKSTREAM)
    if chk.required("tickets"):
        chk.errors.extend(_ticket_errors(data["tickets"]))
    chk.string("branch", required=True, nonempty=False)
    if chk.required("prs"):
        chk.errors.extend(_pr_errors(data["prs"]))
    chk.enum("stage", STAGES, required=True)
    chk.time("stage_updated_at", required=True)
    if chk.required("reviews"):
        chk.errors.extend(_review_errors(data["reviews"]))
    if "attention" in data:
        chk.errors.extend(_attention_errors(data["attention"], allow_subject=True))
    chk.string("type")
    chk.string("group")
    if "cycle" in data:
        chk.errors.extend(_cycle_errors(data["cycle"]))
    if "settings" in data and not isinstance(data["settings"], dict):
        chk.errors.append("'settings' must be an object")
    return chk.errors


def index_errors(data: dict[str, Any]) -> list[str]:
    chk = _Checker(data)
    chk.version()
    if not isinstance(data.get("id"), str) or not WORKSTREAM_ID_RE.match(data.get("id", "")):
        chk.errors.append(f"'id' must match ws-<12 hex>, got {data.get('id')!r}")
    path = data.get("path")
    if not isinstance(path, str) or not path.startswith("/"):
        chk.errors.append(f"'path' must be an absolute path, got {path!r}")
    chk.string("repo")
    chk.string("common_dir")
    chk.time("updated_at", required=True)
    return chk.errors


_VALIDATORS = {
    "session": session_errors,
    "workstream": workstream_errors,
    "index": index_errors,
}


def validate(kind: str, data: Any) -> None:
    check_schema_version(data, kind)
    errors = _VALIDATORS[kind](data)
    if errors:
        raise RecordValidationError(kind, errors)
