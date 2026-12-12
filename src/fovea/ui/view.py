"""Single-host list and detail views built on demand from local records (M1a `fovea list` / `fovea show`)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from fovea.contracts import NamingContext, TicketFact
from fovea.record.query import HostState, WorkstreamEntry
from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import resolve_all
from fovea.ui import tags as tag_rules
from fovea.ui.names import derive_key, format_text

GLYPHS = {"workstream": "≋", "standalone": "◇", "helper": "↳", "worktree": "○", "host": "?"}
URGENT_CAUSES = ("permission", "question")
STATUS_GROUPS = {"waiting": 5, "working": 6, "idle": 7}
LATE_GROUP = 8

RUNNING = "running"
UNKNOWN = "unknown"
STOPPED = ("not_running", "removed")

ResumeCommand = Callable[[str, str], str]
DirExists = Callable[[str], bool]


def is_dir(path: str) -> bool:
    return Path(path).is_dir()


def activity_since(session: Mapping[str, Any] | None) -> str:
    activity = session.get("activity") if session else None
    return str(activity.get("updated_at", "")) if isinstance(activity, dict) else ""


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
    remaining: tuple[str, ...] = ()
    waiting_on_teammate: bool = False
    summary: str = ""
    status_since: str = ""
    project: str = ""
    host: str = ""
    workstream_id: str = ""
    session_id: str = ""
    path: str = ""
    done: bool = False
    note: str = ""
    stale: bool = False
    read_at: str = ""
    ticket: str = ""
    goal: str = ""
    pr: int = 0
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


def urgency_group(alerts: list[Alert], ready: bool, status: str) -> tuple[int, str]:
    """[!] groups 1 (permission or question) and 2 (other alerts), 3 ready to merge, then by status."""
    if alerts:
        oldest = min(a.since for a in alerts)
        urgent = any(a.cause in URGENT_CAUSES for a in alerts)
        return (1 if urgent else 2), oldest
    if ready:
        return 3, ""
    return STATUS_GROUPS.get(status, LATE_GROUP), ""


READINESS_MAX_AGE = 300
TEAMMATE_APPROVAL = "teammate approval"
CONDITION_GAPS = {
    "checks": ("passing", {"failing": "checks failing", "pending": "checks pending", "none": "no checks reported"}),
    "clean": ("clean", {"conflicting": "merge conflicts"}),
    "approval": ("approved", {"changes_requested": "changes requested", "review_required": TEAMMATE_APPROVAL,
                              "none": TEAMMATE_APPROVAL}),
}
CONDITION_FIELDS = {"checks": "checks", "clean": "conflicts", "approval": "approval"}


@dataclass(frozen=True)
class Readiness:
    ready: bool
    remaining: tuple[str, ...] = ()
    waiting_on_teammate: bool = False


def seconds_old(since: str, now: str) -> int | None:
    start, end = _parse(since), _parse(now)
    return None if start is None or end is None else int((end - start).total_seconds())


def _reviews_remaining(record: Mapping[str, Any], values: Mapping[str, Any]) -> list[str]:
    reviews = tag_rules.effective_reviews(dict(record))
    names = sorted({k.split(".")[1] for k in values if k.startswith("reviews.") and k.count(".") == 2})
    enabled = [
        (str(values.get(f"reviews.{n}.source", n)), str(values.get(f"reviews.{n}.reviewer", "")))
        for n in names
        if values.get(f"reviews.{n}.enabled", True) is not False
    ]
    if not enabled:
        if not reviews:
            return ["a review"]
        pending = sorted({str(r.get("source", "")) for r in reviews if r.get("status") != "accepted"})
        return [f"{source} review" for source in pending]
    missing: list[str] = []
    for source, reviewer in enabled:
        matches = [r for r in reviews if r.get("source") == source and (not reviewer or r.get("reviewer") == reviewer)]
        if not matches or any(r.get("status") != "accepted" for r in matches):
            missing.append(f"{source}{'/' + reviewer if reviewer else ''} review")
    return missing


def current_github(pr_entry: Mapping[str, Any] | None, now: str) -> tuple[Mapping[str, Any] | None, str]:
    """The cached PR state if it can stand for now, else why not. A failed refresh makes older values history.

    The record's PR head is not compared: it is written only when the PR is opened, and later pushes don't
    update it, so a mismatch is normal and says nothing about the cache."""
    if not pr_entry:
        return None, "GitHub state not read yet"
    read_at = str(pr_entry.get("read_at", ""))
    if pr_entry.get("error"):
        last = f"last read {age(read_at, now)} ago" if read_at else "never read"
        return None, f"GitHub refresh failed ({pr_entry['error']}); {last}"
    pr = pr_entry.get("pr")
    old = seconds_old(read_at, now)
    if not isinstance(pr, dict) or old is None:
        return None, "GitHub state not read yet"
    if old > READINESS_MAX_AGE:
        return None, f"GitHub state {age(read_at, now)} old"
    return pr, ""


def merge_readiness(
    record: Mapping[str, Any], values: Mapping[str, Any], pr_entry: Mapping[str, Any] | None, now: str
) -> Readiness:
    """Every enabled review accepted, the PR confirmed open on GitHub, and each required condition passed
    on a current read. An unknown or outdated result never counts as passed."""
    open_pr = tag_rules.open_pr(dict(record))
    if open_pr is None:
        return Readiness(False, ("open a PR",))
    remaining = _reviews_remaining(record, values)
    github, why_not = current_github(pr_entry, now)
    if github is None:
        remaining.append(why_not)
    elif github.get("state") != "open":
        remaining.append(f"PR {github.get('state')} on GitHub")
    else:
        if github.get("draft"):
            remaining.append("PR is a draft")
        for cond, (passing, gaps) in CONDITION_GAPS.items():
            value = str(github.get(CONDITION_FIELDS[cond], "unknown"))
            if values.get(f"merge.conditions.{cond}.required") is True and value != passing:
                remaining.append(gaps.get(value, f"{cond if cond != 'clean' else 'conflicts'} unknown"))
    return Readiness(not remaining, tuple(remaining), remaining == [TEAMMATE_APPROVAL])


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


def current_pr_number(record: Mapping[str, Any]) -> int:
    """The open PR, or the merged one while the work is done; a closed or superseded PR isn't current."""
    pr = tag_rules.open_pr(dict(record))
    if pr is None and tag_rules.is_done(dict(record)):
        latest = tag_rules.latest_pr(dict(record))
        pr = latest if latest and latest.get("state") == "merged" else None
    return int(pr.get("number", 0) or 0) if pr else 0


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
    group, since = urgency_group(alerts, False, status)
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
        summary=str(session.get("summary", "")),
        status_since=activity_since(session),
        project=str(session.get("repo", "")),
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
    pr_entry: Mapping[str, Any] | None = None,
    project: str = "",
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
    readiness = merge_readiness(record, values, pr_entry, now) if entry.status == "ok" else Readiness(False)
    ready = readiness.ready
    done = entry.status == "ok" and tag_rules.is_done(record)
    group, since = urgency_group(alerts, ready, status)
    if entry.status != "ok" or done:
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
        remaining=readiness.remaining if tag_rules.open_pr(record) else (),
        waiting_on_teammate=readiness.waiting_on_teammate,
        summary=str(record.get("summary", "")),
        status_since=activity_since(lead) if entry.status == "ok" else "",
        project=project or next((str(s["repo"]) for s in linked if s.get("repo")), ""),
        workstream_id=entry.id,
        session_id=str(lead.get("id", "")) if lead else "",
        path=entry.path,
        done=done,
        ticket=workstream_key(record, settings_ctx or SettingsContext(layers=())),
        goal=format_text(str(record.get("slug", "")), "words") or str(record.get("title", "")),
        pr=current_pr_number(record),
        helpers=helper_rows,
    )


def standalone_row(
    session: Mapping[str, Any], running: str, now: str, dir_exists: DirExists = is_dir
) -> Row | None:
    """A session outside any workstream shows while it may be running or holds an open alert,
    unless its directory is gone: once a worktree is removed its sessions have nothing left to do."""
    alerts = _alerts(session, "session", str(session.get("id", "")))
    status, note = session_status(session, running, now)
    cwd = str(session.get("cwd", ""))
    if not alerts and (status == "ended" or (cwd and not dir_exists(cwd))):
        return None
    group, since = urgency_group(alerts, False, status)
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
        summary=str(session.get("summary", "")),
        status_since=activity_since(session),
        project=str(session.get("repo", "")),
        session_id=str(session.get("id", "")),
        path=str(session.get("cwd", "")),
    )


def _inside(cwd: str, folder: str) -> bool:
    return bool(cwd and folder) and (cwd == folder or cwd.startswith(folder.rstrip("/") + "/"))


def worktree_row(worktree: Mapping[str, Any], unlinked_sessions: Sequence[Mapping[str, Any]]) -> Row:
    """A worktree no record covers, noting any open session working in its folder without a link."""
    path = str(worktree.get("path", ""))
    here = [session_name(s) for s in unlinked_sessions
            if s.get("state") != "ended" and _inside(str(s.get("cwd", "")), path)]
    note = f"unlinked session{'s' if len(here) > 1 else ''} here: {', '.join(here)}" if here else ""
    return Row(
        kind="worktree",
        glyph=GLYPHS["worktree"],
        agent="",
        name=str(worktree.get("branch") or Path(path).name),
        tags=(),
        status="none",
        group=LATE_GROUP,
        project=str(worktree.get("project", "")),
        path=path,
        note=note,
    )


def build_rows(
    host: HostState,
    running: Mapping[str, str],
    settings: Mapping[str, SettingsContext],
    now: str,
    prs: Mapping[str, Mapping[str, Any]] | None = None,
    projects: Mapping[str, str] | None = None,
    dir_exists: DirExists = is_dir,
    unlinked_worktrees: Sequence[Mapping[str, Any]] = (),
) -> list[Row]:
    """Entries in urgency order: [!] groups (oldest first), then waiting, working, idle, ended/unknown/none."""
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
        workstream_row(
            entry, linked.get(entry.id, []), running, settings.get(entry.id), now, (prs or {}).get(entry.id),
            (projects or {}).get(entry.id, ""),
        )
        for entry in host.workstreams
    ]
    for session in standalone:
        row = standalone_row(session, running.get(str(session.get("id")), UNKNOWN), now, dir_exists)
        if row is not None:
            rows.append(row)
    rows.extend(worktree_row(w, standalone) for w in unlinked_worktrees)
    return sorted(rows, key=lambda r: (r.group, r.since or "~", r.name))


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
    pr_entry: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    row = workstream_row(entry, linked, running, settings_ctx, now, pr_entry)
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
        "remaining": list(row.remaining),
        "waiting_on_teammate": row.waiting_on_teammate,
        "github": dict(pr_entry) if pr_entry else None,
        "reviews": tag_rules.effective_reviews(record) if record else [],
        "prs": record.get("prs", []),
        "attention": list(record.get("attention", [])),
        "open_alerts": [asdict(a) for a in row.alerts],
        "created_at": record.get("created_at", ""),
        "updated_at": record.get("updated_at", ""),
        "read_at": now,
        "sessions": [
            session_detail(s, running.get(str(s.get("id")), UNKNOWN), now, resume_command)
            for s in sorted(linked, key=lambda s: (s.get("role") != "lead", str(s.get("id", ""))))
        ],
    }


def github_summary(entry: Mapping[str, Any], now: str) -> str:
    """The cached GitHub values with their age; after a failed refresh, the error and how old the kept values are."""
    pr = entry.get("pr") if isinstance(entry.get("pr"), dict) else None
    read_at = str(entry.get("read_at", ""))
    values = (
        f"{pr.get('state')}, checks {pr.get('checks')}, approval {pr.get('approval')}, conflicts {pr.get('conflicts')}"
        f"{', draft' if pr.get('draft') else ''} (read {age(read_at, now)} ago)"
        if pr else "no values"
    )
    return f"refresh failed ({entry['error']}); {values}" if entry.get("error") else values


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
    github = detail.get("github")
    if github:
        lines.append(f"  github: {github_summary(github, detail['read_at'])}")
    if detail.get("ready_to_merge"):
        lines.append("  [!] ready to merge")
    elif detail.get("waiting_on_teammate"):
        lines.append("  waiting on teammate approval")
    elif detail.get("remaining"):
        lines.append("  remains: " + ", ".join(detail["remaining"]))
    for alert in detail.get("attention", []):
        state = f"cleared {alert['cleared_at']}" if alert.get("cleared_at") else "OPEN"
        lines.append(f"  [!] {alert.get('cause')}: {alert.get('request', '')!r} since {alert.get('since')} ({state})")
    if not detail.get("sessions"):
        lines.append("  no linked sessions")
    for session in detail.get("sessions", []):
        lines.append(render_session_detail(session, indent="  "))
    return "\n".join(lines)
