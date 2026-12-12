"""Single-host list and detail views built on demand from local records (M1a `fovea list` / `fovea show`)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from fovea.contracts import NamingContext, TicketFact
from fovea.record.query import HostState, WorkstreamEntry
from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import resolve_all
from fovea.ui import tags as tag_rules
from fovea.ui.names import derive_key

GLYPHS = {"workstream": "≋", "standalone": "◇", "helper": "↳"}
URGENT_CAUSES = ("permission", "question")
STATUS_GROUPS = {"waiting": 5, "working": 6, "idle": 7}
LATE_GROUP = 8

RUNNING = "running"
UNKNOWN = "unknown"
STOPPED = ("not_running", "removed")

ResumeCommand = Callable[[str, str], str]


@dataclass(frozen=True)
class Alert:
    wait_id: str
    cause: str
    request: str
    since: str
    scope: str  # "session" | "workstream"
    session_id: str = ""
    effort: str = ""
    holds_up: str = ""


@dataclass(frozen=True)
class Row:
    kind: str
    glyph: str
    agent: str
    name: str
    tags: tuple[str, ...]
    status: str
    group: int
    since: str = ""
    last_activity: str = ""
    alerts: tuple[Alert, ...] = ()
    ready_to_merge: bool = False
    workstream_id: str = ""
    session_id: str = ""
    path: str = ""
    helpers: tuple[Row, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["helpers"] = [h.to_dict() for h in self.helpers]
        return data


def _parse(ts: str) -> datetime | None:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def age(since: str, now: str) -> str:
    start, end = _parse(since), _parse(now)
    if start is None or end is None:
        return ""
    seconds = max(0, int((end - start).total_seconds()))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def session_status(session: Mapping[str, Any], running: str, now: str) -> tuple[str, str]:
    """(status, last activity note). `unknown` is never reported as `idle`."""
    activity = session.get("activity") if isinstance(session.get("activity"), dict) else None
    value = str(activity.get("value", "")) if activity else ""
    note = f"{value} {age(str(activity.get('updated_at', '')), now)} ago" if activity and value else ""
    if session.get("state") == "ended" or running in STOPPED:
        return "ended", note
    if running == RUNNING:
        return (value or UNKNOWN), ("" if value else note)
    return UNKNOWN, note


def _alerts(record: Mapping[str, Any] | None, scope: str, session_id: str = "") -> list[Alert]:
    return [
        Alert(
            wait_id=str(e.get("wait_id", "")),
            cause=str(e.get("cause", "")),
            request=str(e.get("request", "")),
            since=str(e.get("since", "")),
            scope=scope,
            session_id=session_id,
            effort=str(e.get("effort", "")),
            holds_up=str(e.get("holds_up", "")),
        )
        for e in tag_rules.open_attention(dict(record) if record else None)
    ]


def _group(alerts: list[Alert], ready: bool, status: str) -> tuple[int, str]:
    if alerts:
        oldest = min(a.since for a in alerts)
        urgent = any(a.cause in URGENT_CAUSES for a in alerts)
        return (1 if urgent else 2), oldest
    if ready:
        return 3, ""
    return STATUS_GROUPS.get(status, LATE_GROUP), ""


def merge_ready(record: Mapping[str, Any], values: Mapping[str, Any]) -> bool:
    """Every enabled review accepted, required conditions known to pass, and a PR open.

    M1a has no PR check/approval cache, so a required condition is unknown and never counts as passed."""
    if tag_rules.open_pr(dict(record)) is None:
        return False
    for cond in ("checks", "approval", "clean"):
        if values.get(f"merge.conditions.{cond}.required") is True:
            return False
    reviews = tag_rules.effective_reviews(dict(record))
    names = sorted({k.split(".")[1] for k in values if k.startswith("reviews.") and k.count(".") == 2})
    enabled = [
        (str(values.get(f"reviews.{n}.source", n)), str(values.get(f"reviews.{n}.reviewer", "")))
        for n in names
        if values.get(f"reviews.{n}.enabled", True) is not False
    ]
    if not enabled:
        return bool(reviews) and all(r.get("status") == "accepted" for r in reviews)
    for source, reviewer in enabled:
        matches = [r for r in reviews if r.get("source") == source and (not reviewer or r.get("reviewer") == reviewer)]
        if not matches or any(r.get("status") != "accepted" for r in matches):
            return False
    return True


def workstream_key(record: Mapping[str, Any], settings_ctx: SettingsContext | None) -> str:
    tickets = tuple(
        TicketFact(provider=str(t.get("provider", "")), id=str(t.get("id", "")))
        for t in record.get("tickets", [])
        if isinstance(t, dict)
    )
    if not tickets or settings_ctx is None:
        return ""
    return derive_key(NamingContext(tickets=tickets, slug=str(record.get("slug", ""))), settings_ctx)


def workstream_name(record: Mapping[str, Any], settings_ctx: SettingsContext | None) -> str:
    key = workstream_key(record, settings_ctx)
    label = str(record.get("title") or record.get("slug") or record.get("id", ""))
    return f"{key} {label}".strip()


def session_name(session: Mapping[str, Any]) -> str:
    if session.get("goal"):
        return str(session["goal"])
    named_from = str(session.get("finished_cwd") or session.get("cwd", ""))
    purpose = str(session.get("purpose", ""))
    where = Path(named_from).name if named_from else ""
    return " ".join(p for p in (purpose, where) if p) or str(session.get("id", ""))


def _agent(session: Mapping[str, Any] | None, running: str) -> str:
    if session is None or session.get("state") == "ended" or running in STOPPED:
        return ""
    if running == RUNNING:
        return str(session.get("tool", ""))
    return f"{session.get('tool', '')}?"


def _helper_row(session: Mapping[str, Any], running: str, now: str) -> Row:
    status, note = session_status(session, running, now)
    alerts = _alerts(session, "session", str(session.get("id", "")))
    group, since = _group(alerts, False, status)
    return Row(
        kind="helper",
        glyph=GLYPHS["helper"],
        agent=_agent(session, running),
        name=session_name(session),
        tags=tuple(tag_rules.session_tags(dict(session))),
        status=status,
        group=group,
        since=since,
        last_activity=note,
        alerts=tuple(alerts),
        workstream_id=str(session.get("workstream_id", "")),
        session_id=str(session.get("id", "")),
        path=str(session.get("cwd", "")),
    )


def _lead_of(linked: list[dict[str, Any]]) -> dict[str, Any] | None:
    leads = [s for s in linked if s.get("role") == "lead"]
    if not leads:
        return None
    open_leads = [s for s in leads if s.get("state") == "open"]
    pool = open_leads or leads
    return sorted(pool, key=lambda s: str(s.get("updated_at", "")))[-1]


def workstream_row(
    entry: WorkstreamEntry,
    linked: list[dict[str, Any]],
    running: Mapping[str, str],
    settings_ctx: SettingsContext | None,
    now: str,
) -> Row:
    record = entry.record or {}
    lead = _lead_of(linked)
    lead_running = running.get(str(lead.get("id")), UNKNOWN) if lead else ""
    if entry.status != "ok":
        status, note = entry.status, entry.reason
    elif lead is None:
        status, note = "none", "no lead session"
    else:
        status, note = session_status(lead, lead_running, now)
    alerts = _alerts(record, "workstream")
    for session in linked:
        alerts.extend(_alerts(session, "session", str(session.get("id", ""))))
    values = resolve_all(settings_ctx) if settings_ctx is not None and entry.status == "ok" else {}
    ready = entry.status == "ok" and merge_ready(record, values)
    group, since = _group(alerts, ready, status)
    if entry.status != "ok":
        group = LATE_GROUP if not alerts else group
    row_tags = tag_rules.workstream_tags(record, attention=bool(alerts), ready_to_merge=ready) if record else (
        ["!"] if alerts else []
    )
    lead_purpose = tag_rules.PURPOSE_TAGS.get(str(lead.get("purpose", ""))) if lead else None
    if lead_purpose:
        row_tags.append(lead_purpose)
    helpers = [s for s in linked if s is not lead]
    helper_rows = tuple(
        _helper_row(h, running.get(str(h.get("id")), UNKNOWN), now)
        for h in sorted(helpers, key=lambda s: str(s.get("id", "")))
    )
    return Row(
        kind="workstream",
        glyph=GLYPHS["workstream"],
        agent=_agent(lead, lead_running) if lead else "",
        name=workstream_name(record, settings_ctx) if record else entry.id,
        tags=tuple(row_tags),
        status=status,
        group=group,
        since=since,
        last_activity=note,
        alerts=tuple(sorted(alerts, key=lambda a: a.since)),
        ready_to_merge=ready,
        workstream_id=entry.id,
        session_id=str(lead.get("id", "")) if lead else "",
        path=entry.path,
        helpers=helper_rows,
    )


def standalone_row(session: Mapping[str, Any], running: str, now: str) -> Row | None:
    """A session outside any workstream shows while it may be running or holds an open alert,
    unless its directory is gone: once a worktree is removed its sessions have nothing left to do."""
    alerts = _alerts(session, "session", str(session.get("id", "")))
    status, note = session_status(session, running, now)
    cwd = str(session.get("cwd", ""))
    if not alerts and (status == "ended" or (cwd and not Path(cwd).is_dir())):
        return None
    group, since = _group(alerts, False, status)
    return Row(
        kind="standalone",
        glyph=GLYPHS["standalone"],
        agent=_agent(session, running),
        name=session_name(session),
        tags=tuple(tag_rules.session_tags(dict(session))),
        status=status,
        group=group,
        since=since,
        last_activity=note,
        alerts=tuple(alerts),
        session_id=str(session.get("id", "")),
        path=str(session.get("cwd", "")),
    )


def build_rows(
    host: HostState,
    running: Mapping[str, str],
    settings: Mapping[str, SettingsContext],
    now: str,
) -> list[Row]:
    """Entries in M1 urgency order: [!] groups (oldest first), then waiting, working, idle, ended/unknown."""
    known = {w.id for w in host.workstreams}
    linked: dict[str, list[dict[str, Any]]] = {}
    standalone: list[dict[str, Any]] = []
    for session in host.sessions:
        ws_id = str(session.get("workstream_id", ""))
        if ws_id and ws_id in known:
            linked.setdefault(ws_id, []).append(session)
        else:
            standalone.append(session)
    rows = [
        workstream_row(entry, linked.get(entry.id, []), running, settings.get(entry.id), now)
        for entry in host.workstreams
    ]
    for session in standalone:
        row = standalone_row(session, running.get(str(session.get("id")), UNKNOWN), now)
        if row is not None:
            rows.append(row)
    return sorted(rows, key=lambda r: (r.group, r.since or "~", r.name))


LIST_REQUEST_CHARS = 80


def _clip(text: str, limit: int = LIST_REQUEST_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _alert_text(alert: Alert, now: str) -> str:
    request = f' "{_clip(alert.request)}"' if alert.request else ""
    waited = age(alert.since, now)
    return f"{alert.cause}{request}" + (f" {waited}" if waited else "")


def render_row(row: Row, now: str, *, indent: str = "") -> str:
    tag_text = tag_rules.format_tags(list(row.tags))
    status = row.status + (f" ({row.last_activity})" if row.last_activity and row.status in ("unknown", "ended") else "")
    parts = [f"{indent}{row.glyph}", f"{row.agent or '':<9}", row.name, tag_text, status]
    if row.alerts:
        parts.append("· " + "; ".join(_alert_text(a, now) for a in row.alerts))
    elif row.ready_to_merge:
        parts.append("· ready to merge")
    hidden = [h for h in row.helpers if not h.alerts]
    if hidden:
        parts.append(f"(+{len(hidden)} helper{'s' if len(hidden) > 1 else ''})")
    return "  ".join(p for p in parts if p)


def render_list(rows: list[Row], now: str, *, show_helpers: bool = False) -> str:
    if not rows:
        return "No open workstreams or sessions on this host."
    lines: list[str] = []
    for row in rows:
        lines.append(render_row(row, now))
        for helper in row.helpers:
            if show_helpers or helper.alerts:
                lines.append(render_row(helper, now, indent="  "))
    return "\n".join(lines)


def session_detail(
    session: Mapping[str, Any], running: str, now: str, resume_command: ResumeCommand
) -> dict[str, Any]:
    status, note = session_status(session, running, now)
    return {
        "id": session.get("id"),
        "tool": session.get("tool"),
        "native_id": session.get("native_id"),
        "role": session.get("role", ""),
        "workstream_id": session.get("workstream_id", ""),
        "purpose": session.get("purpose", ""),
        "state": session.get("state"),
        "end_reason": session.get("end_reason", ""),
        "running": running,
        "status": status,
        "last_activity": note,
        "cwd": session.get("cwd", ""),
        "repo": session.get("repo", ""),
        "started_at": session.get("started_at", ""),
        "updated_at": session.get("updated_at", ""),
        "transcript_path": session.get("transcript_path", ""),
        "previous_id": session.get("previous_id", ""),
        "resume": resume_command(str(session.get("tool", "")), str(session.get("native_id", ""))),
        "attention": list(session.get("attention", [])),
    }


def workstream_detail(
    entry: WorkstreamEntry,
    linked: list[dict[str, Any]],
    running: Mapping[str, str],
    settings_ctx: SettingsContext | None,
    now: str,
    resume_command: ResumeCommand,
) -> dict[str, Any]:
    row = workstream_row(entry, linked, running, settings_ctx, now)
    record = entry.record or {}
    return {
        "id": entry.id,
        "path": entry.path,
        "status": entry.status,
        "reason": entry.reason,
        "name": row.name,
        "slug": record.get("slug", ""),
        "title": record.get("title", ""),
        "summary": record.get("summary", ""),
        "branch": record.get("branch", ""),
        "tickets": record.get("tickets", []),
        "stage": record.get("stage", ""),
        "stage_updated_at": record.get("stage_updated_at", ""),
        "tags": list(row.tags),
        "ready_to_merge": row.ready_to_merge,
        "reviews": tag_rules.effective_reviews(record) if record else [],
        "prs": record.get("prs", []),
        "attention": list(record.get("attention", [])),
        "open_alerts": [asdict(a) for a in row.alerts],
        "created_at": record.get("created_at", ""),
        "updated_at": record.get("updated_at", ""),
        "sessions": [
            session_detail(s, running.get(str(s.get("id")), UNKNOWN), now, resume_command)
            for s in sorted(linked, key=lambda s: (s.get("role") != "lead", str(s.get("id", ""))))
        ],
    }


def render_session_detail(detail: Mapping[str, Any], *, indent: str = "") -> str:
    lines = [f"{indent}session {detail['id']}  ({detail.get('role') or 'unlinked'}, {detail['state']})"]
    fields = [
        ("status", detail["status"] + (f" ({detail['last_activity']})" if detail.get("last_activity") else "")),
        ("running", detail["running"]),
        ("purpose", detail.get("purpose", "")),
        ("end_reason", detail.get("end_reason", "")),
        ("cwd", detail.get("cwd", "")),
        ("resume", detail.get("resume", "")),
        ("transcript", detail.get("transcript_path", "")),
        ("previous", detail.get("previous_id", "")),
    ]
    lines.extend(f"{indent}  {k}: {v}" for k, v in fields if v)
    for alert in detail.get("attention", []):
        state = f"cleared {alert['cleared_at']}" if alert.get("cleared_at") else "OPEN"
        lines.append(f"{indent}  [!] {alert.get('cause')}: {alert.get('request', '')!r} since {alert.get('since')} ({state})")
    return "\n".join(lines)


def render_workstream_detail(detail: Mapping[str, Any]) -> str:
    lines = [
        f"≋ {detail['name']}  {tag_rules.format_tags(list(detail['tags']))}",
        f"  id: {detail['id']}",
        f"  path: {detail['path']}" + (f"  ({detail['status']}: {detail['reason']})" if detail["status"] != "ok" else ""),
    ]
    for key in ("branch", "stage", "summary"):
        if detail.get(key):
            lines.append(f"  {key}: {detail[key]}")
    tickets = ", ".join(f"{t.get('provider')}#{t.get('id')}" for t in detail.get("tickets", []))
    if tickets:
        lines.append(f"  tickets: {tickets}")
    for review in detail.get("reviews", []):
        who = review.get("source", "") + (f"/{review['reviewer']}" if review.get("reviewer") else "")
        lines.append(f"  review {who}: {review.get('status')} round {review.get('round')} ({review.get('updated_at')})")
    for pr in detail.get("prs", []):
        lines.append(f"  PR #{pr.get('number')}: {pr.get('state')} {pr.get('url', '')}".rstrip())
    if detail.get("ready_to_merge"):
        lines.append("  [!] ready to merge")
    for alert in detail.get("attention", []):
        state = f"cleared {alert['cleared_at']}" if alert.get("cleared_at") else "OPEN"
        lines.append(f"  [!] {alert.get('cause')}: {alert.get('request', '')!r} since {alert.get('since')} ({state})")
    if not detail.get("sessions"):
        lines.append("  no linked sessions")
    for session in detail.get("sessions", []):
        lines.append(render_session_detail(session, indent="  "))
    return "\n".join(lines)
