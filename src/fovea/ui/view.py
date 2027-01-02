"""Single-host list and list rows built on demand from local records."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from fovea.contracts import TreeState
from fovea.record.query import HostState, WorkstreamEntry
from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import resolve, resolve_all
from fovea.ui import tags as tag_rules
from fovea.ui.names import format_text
from fovea.ui.parked import Park, owes_cleanup, park_note, park_of
from fovea.ui.row_names import session_name, workstream_key, workstream_label, workstream_name

GLYPHS = {"workstream": "≋", "standalone": "◇", "helper": "↳", "worktree": "○", "host": "?"}
URGENT_CAUSES = ("permission", "question")
STATUS_GROUPS = {"waiting": 5, "working": 6, "idle": 7}
LATE_GROUP = 8
PARKED_GROUP = LATE_GROUP + 1

RUNNING = "running"
UNKNOWN = "unknown"
STOPPED = ("not_running", "removed")
LIST_REQUEST_CHARS = 80

ResumeCommand = Callable[[str, str], str]
DirExists = Callable[[str], bool]


def is_dir(path: str) -> bool:
    return Path(path).is_dir()


def activity_since(session: Mapping[str, Any] | None) -> str:
    activity = session.get("activity") if session else None
    return str(activity.get("updated_at", "")) if isinstance(activity, dict) else ""


def record_revision(record: Mapping[str, Any] | None) -> str:
    """A monotonic-enough marker: cleared attention entries stay, so alerts cannot undo a return."""
    if not record:
        return ""
    raw = record.get("attention")
    entries: list[Any] = raw if isinstance(raw, list) else []
    history = ",".join(
        f"{e.get('wait_id', '')}:{e.get('cleared_at', '')}" for e in entries if isinstance(e, Mapping)
    )
    return f"{record.get('updated_at', '')}|{history}"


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
    tool: str = ""
    role: str = ""
    since: str = ""
    last_activity: str = ""
    alerts: tuple[Alert, ...] = ()
    ready_to_merge: bool = False
    remaining: tuple[str, ...] = ()
    waiting_on_teammate: bool = False
    summary: str = ""
    status_since: str = ""
    project: str = ""
    # `host` is the ID rows are matched by; `host_name` is only for people.
    host: str = ""
    host_name: str = ""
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
    pr_url: str = ""
    ticket_url: str = ""
    quota_5h_pct: float | None = None
    quota_7d_pct: float | None = None
    quota_read_at: str = ""
    quota_stale: bool = False
    model: str = ""
    effort: str = ""
    memory: str = "NA"
    context_percent: float | None = None
    cost_usd: float | None = None
    terminal: str = ""
    helpers: tuple[Row, ...] = field(default_factory=tuple)
    revision: str = ""
    main_checkout: bool = False
    shortcut_tickets: bool = False
    parked: bool = False
    park_reason: str = ""
    park_until: str = ""

    @property
    def host_display(self) -> str:
        return self.host_name or self.host

    def is_on(self, wanted: str) -> bool:
        """Whether `wanted` is this row's host: its name, or how its ID starts."""
        if wanted == self.host_name:
            return True
        return bool(self.host) and (wanted.startswith(self.host) or self.host.startswith(wanted))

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


def quoted_request(alert: Alert) -> str:
    shown = alert.request
    if not shown:
        return ""
    if len(shown) > LIST_REQUEST_CHARS:
        shown = shown[: LIST_REQUEST_CHARS - 1].rstrip() + "…"
    return f'"{shown}"'


def alert_text(alert: Alert, now: str) -> str:
    return " ".join(p for p in (alert.cause, quoted_request(alert), age(alert.since, now)) if p)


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


QUOTA_GROUP = 4
QUOTA_CAUSE = "quota"
QUOTA_FRESH_SECONDS = 300


def _pct(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _fmt_threshold(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def usage_fields(reading: Mapping[str, Any] | None, now: str) -> dict[str, Any]:
    """A session reading's usage values as Row fields; empty when there is no reading."""
    if not isinstance(reading, Mapping) or not reading:
        return {}
    fields: dict[str, Any] = {}
    raw_quota = reading.get("quota")
    quota: Mapping[str, Any] = raw_quota if isinstance(raw_quota, Mapping) else {}
    for key, window in (("quota_5h_pct", "5h"), ("quota_7d_pct", "7d")):
        entry = quota.get(window)
        pct = _pct(entry.get("used_percentage")) if isinstance(entry, Mapping) else None
        if pct is not None:
            fields[key] = pct
    read_at = str(reading.get("read_at", "") or "")
    if read_at:
        fields["quota_read_at"] = read_at
        old = seconds_old(read_at, now)
        fields["quota_stale"] = old is None or old > QUOTA_FRESH_SECONDS
    model = reading.get("model")
    if isinstance(model, Mapping):
        model = model.get("name") or model.get("id") or ""
    if isinstance(model, str) and model:
        fields["model"] = model
    if isinstance(reading.get("effort"), str) and reading["effort"]:
        fields["effort"] = str(reading["effort"])
    raw_context = reading.get("context")
    context: Mapping[str, Any] = raw_context if isinstance(raw_context, Mapping) else {}
    pct = _pct(context.get("used_percentage"))
    if pct is not None:
        fields["context_percent"] = pct
    cost = _pct(reading.get("cost_usd"))
    if cost is not None:
        fields["cost_usd"] = cost
    return fields


def quota_threshold(ctx: SettingsContext | None, agent: str) -> float | None:
    """`ui.quota_warning.<agent>`; unset (or not a number) means no quota warning for that agent."""
    if ctx is None or not agent:
        return None
    return _pct(resolve(f"ui.quota_warning.{agent}", ctx))


def quota_alert(
    reading: Mapping[str, Any] | None, threshold: float | None, session_id: str, now: str
) -> Alert | None:
    """Group-4 derived [!] when the latest reading is over the agent's threshold.

    It clears only when a later reading falls to/below the threshold: an over-threshold
    reading still warns while stale (marked so by its fields), because no fresh
    below-threshold reading has replaced it."""
    if not isinstance(reading, Mapping) or threshold is None:
        return None
    raw_quota = reading.get("quota")
    quota: Mapping[str, Any] = raw_quota if isinstance(raw_quota, Mapping) else {}
    over: list[tuple[str, float]] = []
    for label, window in (("5h", "5h"), ("7d", "7d")):
        entry = quota.get(window)
        pct = _pct(entry.get("used_percentage")) if isinstance(entry, Mapping) else None
        if pct is not None and pct > threshold:
            over.append((label, pct))
    if not over:
        return None
    label, pct = max(over, key=lambda item: item[1])
    return Alert(
        wait_id="",
        cause=QUOTA_CAUSE,
        request=f"{label} quota at {int(pct)}% (warning threshold {_fmt_threshold(threshold)}%)",
        since=str(reading.get("read_at", "") or now),
        scope="session",
        session_id=session_id,
    )


def _stopped(session: Mapping[str, Any] | None, running: str) -> bool:
    return session is None or session.get("state") == "ended" or running in STOPPED


def session_quota_alert(
    session: Mapping[str, Any] | None,
    running: str,
    reading: Mapping[str, Any] | None,
    ctx: SettingsContext | None,
    now: str,
) -> Alert | None:
    """A session's own quota [!]: its agent's threshold, with a stopped session exempt.

    The agent comes from the reading's `tool` when it has one, because a reading knows
    which agent wrote it even when the session record names another."""
    if session is None or _stopped(session, running):
        return None
    agent = str((reading or {}).get("tool") or session.get("tool", ""))
    return quota_alert(reading, quota_threshold(ctx, agent), str(session.get("id", "")), now)


def _needs_threshold(session: Mapping[str, Any], running: str, reading: Mapping[str, Any] | None) -> bool:
    """Whether a quota [!] is possible at all, so folder settings are read only when they could matter."""
    quota = reading.get("quota") if isinstance(reading, Mapping) else None
    return not _stopped(session, running) and isinstance(quota, Mapping) and any(
        isinstance(window, Mapping) and _pct(window.get("used_percentage")) is not None for window in quota.values()
    )


def urgency_group(alerts: list[Alert], ready: bool, status: str) -> tuple[int, str]:
    """[!] groups 1 (permission or question) and 2 (other alerts), 3 ready to merge,
    4 quota warnings, then by status."""
    real = [a for a in alerts if a.cause != QUOTA_CAUSE]
    if real:
        oldest = min(a.since for a in real)
        urgent = any(a.cause in URGENT_CAUSES for a in real)
        return (1 if urgent else 2), oldest
    if ready:
        return 3, ""
    if alerts:
        return QUOTA_GROUP, min(a.since for a in alerts)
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
        matches = [
            r for r in reviews
            if r.get("source") == source and (not reviewer or r.get("reviewer") == reviewer)
        ]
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


def current_pr_number(record: Mapping[str, Any]) -> int:
    """The open PR, or the merged one while the work is done; a closed or superseded PR isn't current."""
    pr = tag_rules.open_pr(dict(record))
    if pr is None and tag_rules.is_done(dict(record)):
        latest = tag_rules.latest_pr(dict(record))
        pr = latest if latest and latest.get("state") == "merged" else None
    return int(pr.get("number", 0) or 0) if pr else 0


def _current_pr_url(record: Mapping[str, Any]) -> str:
    number = current_pr_number(record)
    if not number:
        return ""
    for pr in tag_rules.prs(dict(record)):
        if int(pr.get("number", 0) or 0) == number:
            return str(pr.get("url", ""))
    return ""


def _ticket_url(record: Mapping[str, Any]) -> str:
    for ticket in record.get("tickets", []):
        if isinstance(ticket, dict) and ticket.get("url"):
            return str(ticket["url"])
    return ""


def sync_glyphs(tree: TreeState) -> str:
    """Empty when the tree is clean but there was nothing to compare with: `≡` claims it's in sync."""
    if not tree.readable:
        return "git NA"
    glyphs = "*" if tree.changed or tree.untracked else ""
    glyphs += (f"↓{tree.behind}" if tree.behind else "") + (f"↑{tree.ahead}" if tree.ahead else "")
    return glyphs or ("≡" if tree.compared_with else "")


def row_id(row: Row) -> str:
    if row.kind == "helper":
        return row.session_id
    if row.kind == "worktree":
        return row.path
    return row.workstream_id or row.session_id


def remove_id(row: Row) -> str:
    if row.kind == "host":
        return f"host:{row.host}"
    return row_id(row)


def disposition(row: Row, now: str) -> str:
    if row.status in ("working", "waiting", "idle"):
        return ""
    text = row.status
    if row.last_activity:
        text += f" ({row.last_activity})"
    if row.stale:
        name = row.host_display
        read = f"{name}, read {age(row.read_at, now) or '?'} ago" if row.read_at else f"{name}, never read"
        text += f" [{read}]"
    return text


def outcome(row: Row) -> str:
    """Park, readiness, remaining checks, teammate approval and notes; alerts have their own field."""
    if row.parked and row.kind != "helper":
        return park_note(row.park_reason, row.park_until)
    if row.alerts:
        return ""
    if row.ready_to_merge:
        return "ready to merge"
    if row.waiting_on_teammate:
        return "waiting on teammate approval"
    if row.remaining:
        return "remains: " + ", ".join(row.remaining)
    return row.note


def _agent(session: Mapping[str, Any] | None, running: str) -> str:
    if session is None or session.get("state") == "ended" or running in STOPPED:
        return ""
    if running == RUNNING:
        return str(session.get("tool", ""))
    return f"{session.get('tool', '')}?"


def helper_row(
    session: Mapping[str, Any],
    running: str,
    now: str,
    *,
    reading: Mapping[str, Any] | None = None,
    ctx: SettingsContext | None = None,
) -> Row:
    status, note = session_status(session, running, now)
    alerts = _alerts(session, "session", str(session.get("id", "")))
    alert = session_quota_alert(session, running, reading, ctx, now)
    if alert is not None:
        alerts.append(alert)
    group, since = urgency_group(alerts, False, status)
    usage = usage_fields(reading, now)
    return Row(
        kind="helper",
        glyph=GLYPHS["helper"],
        agent=_agent(session, running),
        tool=str(session.get("tool", "")),
        role=str(session.get("purpose", "")),
        name=session_name(session, reading),
        tags=tuple(tag_rules.session_tags(dict(session), attention=bool(alerts))),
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
        revision=record_revision(session),
        **usage,
    )


def lead_of(linked: list[dict[str, Any]]) -> dict[str, Any] | None:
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
    *,
    readings: Mapping[str, Any] | None = None,
    settings_fallback: SettingsContext | None = None,
) -> Row:
    # An unreadable record may be another workstream's, so it supplies nothing.
    record = (entry.record or {}) if entry.status == "ok" or entry.cleanup else {}
    lead = lead_of(linked)
    lead_running = running.get(str(lead.get("id")), UNKNOWN) if lead else ""
    if entry.cleanup and lead is None:
        status, note = "none", "cleanup pending; rerun `fovea finish`"
    elif entry.status != "ok":
        status, note = entry.status, entry.reason
    elif lead is None:
        status, note = "none", "no lead session"
    else:
        status, note = session_status(lead, lead_running, now)
    alerts = _alerts(record, "workstream")
    for session in linked:
        alerts.extend(_alerts(session, "session", str(session.get("id", ""))))
    ctx = settings_ctx or settings_fallback
    lead_reading = (readings or {}).get(str(lead.get("id", ""))) if lead else None
    lead_alert = session_quota_alert(lead, lead_running, lead_reading, ctx, now)
    if lead_alert is not None:
        alerts.append(lead_alert)
    usage = usage_fields(lead_reading, now)
    values = resolve_all(ctx) if ctx is not None and entry.status == "ok" else {}
    readiness = merge_readiness(record, values, pr_entry, now) if entry.status == "ok" else Readiness(False)
    owed = owes_cleanup(entry.cleanup, (a.cause for a in alerts))
    park = park_of(record) if entry.status == "ok" and not owed else Park()
    if park.parked:
        alerts, readiness = [], Readiness(False)
    ready = readiness.ready
    done = bool(entry.cleanup) or (entry.status == "ok" and tag_rules.is_done(record))
    group, since = urgency_group(alerts, ready, status)
    if entry.status != "ok" or done:
        group = LATE_GROUP if not alerts else group
    if park.parked:
        group, since = PARKED_GROUP, ""
    if entry.cleanup:
        row_tags = (["!"] if alerts else []) + ["CLEANUP"]
    elif record:
        row_tags = tag_rules.workstream_tags(record, attention=bool(alerts), ready_to_merge=ready)
    else:
        row_tags = ["!"] if alerts else []
    lead_purpose = tag_rules.PURPOSE_TAGS.get(str(lead.get("purpose", ""))) if lead else None
    if lead_purpose:
        row_tags.append(lead_purpose)
    helpers = [s for s in linked if s is not lead]
    raw_tickets = record.get("tickets")
    tickets: list[Any] = raw_tickets if isinstance(raw_tickets, list) else []
    shortcut_tickets = any(
        isinstance(t, dict) and str(t.get("provider", "")) == "shortcut" for t in tickets
    )
    helper_rows = tuple(
        helper_row(
            h, running.get(str(h.get("id")), UNKNOWN), now,
            reading=(readings or {}).get(str(h.get("id", ""))), ctx=ctx,
        )
        for h in sorted(helpers, key=lambda s: str(s.get("id", "")))
    )
    if park.parked:
        helper_rows = tuple(_muted(h) for h in helper_rows)
    return Row(
        kind="workstream",
        glyph=GLYPHS["workstream"],
        agent=_agent(lead, lead_running) if lead else "",
        tool=str(lead.get("tool", "")) if lead else "",
        role=str(lead.get("purpose", "")) if lead else "",
        name=workstream_name(record, ctx) if record else entry.id,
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
        ticket=workstream_key(record, ctx or SettingsContext(layers=())),
        goal=_goal(record) if entry.status == "ok" or entry.cleanup else entry.id,
        pr=current_pr_number(record),
        pr_url=_current_pr_url(record),
        ticket_url=_ticket_url(record),
        helpers=helper_rows,
        revision=record_revision(record) if record else "",
        main_checkout=_main_checkout(entry.path, entry.common_dir),
        shortcut_tickets=shortcut_tickets,
        parked=park.parked,
        park_reason=park.reason,
        park_until=park.until,
        **usage,
    )


def _muted(row: Row) -> Row:
    return replace(row, alerts=(), tags=tuple(t for t in row.tags if t != "!"), parked=True)


def _goal(record: Mapping[str, Any]) -> str:
    label = workstream_label(record) if record else ""
    return format_text(label, "words") if label == record.get("slug") else label


def _main_checkout(path: str, common_dir: str) -> bool:
    if not path or not common_dir:
        return False
    try:
        return Path(path).resolve() == Path(common_dir).resolve().parent
    except OSError:
        return False


def is_left_behind(
    session: Mapping[str, Any], reading: Mapping[str, Any] | None = None, dir_exists: DirExists = is_dir
) -> bool:
    """Whether `standalone_row` leaves the session out whether or not it runs."""
    cwd = str(session.get("cwd", ""))
    return bool(cwd) and not reading and not tag_rules.open_attention(dict(session)) and not dir_exists(cwd)


def standalone_row(
    session: Mapping[str, Any],
    running: str,
    now: str,
    dir_exists: DirExists = is_dir,
    *,
    reading: Mapping[str, Any] | None = None,
    ctx: SettingsContext | None = None,
) -> Row | None:
    """A session outside any workstream shows while it may be running or holds an open alert,
    unless its directory is gone: once a worktree is removed its sessions have nothing left to do."""
    alerts = _alerts(session, "session", str(session.get("id", "")))
    alert = session_quota_alert(session, running, reading, ctx, now)
    if alert is not None:
        alerts.append(alert)
    status, note = session_status(session, running, now)
    cwd = str(session.get("cwd", ""))
    if not alerts and (status == "ended" or (cwd and not dir_exists(cwd))):
        return None
    group, since = urgency_group(alerts, False, status)
    return Row(
        kind="standalone",
        glyph=GLYPHS["standalone"],
        agent=_agent(session, running),
        tool=str(session.get("tool", "")),
        role=str(session.get("purpose", "")),
        name=session_name(session, reading),
        tags=tuple(tag_rules.session_tags(dict(session), attention=bool(alerts))),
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
        revision=record_revision(session),
        **usage_fields(reading, now),
    )


def _inside(cwd: str, folder: str) -> bool:
    return bool(cwd and folder) and (cwd == folder or cwd.startswith(folder.rstrip("/") + "/"))


def unlinked_sessions(host: HostState) -> list[dict[str, Any]]:
    known = {w.id for w in host.workstreams}
    return [s for s in host.sessions if str(s.get("workstream_id", "")) not in known]


def open_sessions_in(
    folder: str, sessions: Sequence[Mapping[str, Any]], running: Mapping[str, str]
) -> list[Mapping[str, Any]]:
    return [
        s for s in sessions
        if s.get("state") != "ended" and running.get(str(s.get("id", ""))) not in STOPPED
        and _inside(str(s.get("cwd", "")), folder)
    ]


def worktree_row(
    worktree: Mapping[str, Any],
    unlinked_sessions: Sequence[Mapping[str, Any]],
    running: Mapping[str, str],
    readings: Mapping[str, Any] | None = None,
) -> Row:
    """A worktree no record covers, noting any open session working in its folder without a link."""
    path = str(worktree.get("path", ""))
    here = [
        session_name(s, (readings or {}).get(str(s.get("id", ""))))
        for s in open_sessions_in(path, unlinked_sessions, running)
    ]
    note = f"unlinked session{'s' if len(here) > 1 else ''} here: {', '.join(here)}" if here else ""
    return Row(
        kind="worktree",
        glyph=GLYPHS["worktree"],
        agent="",
        tool="",
        role="",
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
    readings: Mapping[str, Any] | None = None,
    settings_fallback: SettingsContext | None = None,
    settings_for: Callable[[str], SettingsContext | None] | None = None,
) -> list[Row]:
    """Entries in urgency order: [!] groups (oldest first), then waiting, working, idle, ended/unknown/none."""
    readings_map = readings if readings is not None else getattr(host, "readings", {})

    def ctx_for(path: str) -> SettingsContext | None:
        if settings_for is not None and path:
            found = settings_for(path)
            if found is not None:
                return found
        return settings_fallback

    standalone = unlinked_sessions(host)
    unlinked_ids = {id(s) for s in standalone}
    linked: dict[str, list[dict[str, Any]]] = {}
    for session in host.sessions:
        if id(session) not in unlinked_ids:
            linked.setdefault(str(session.get("workstream_id", "")), []).append(session)
    def entry_ctx(entry: WorkstreamEntry) -> SettingsContext | None:
        return settings.get(entry.id) or ctx_for(entry.path)

    rows = [
        workstream_row(
            entry, linked.get(entry.id, []), running, entry_ctx(entry), now, (prs or {}).get(entry.id),
            (projects or {}).get(entry.id, ""),
            readings=readings_map,
        )
        for entry in host.workstreams
    ]
    for session in standalone:
        sid = str(session.get("id", ""))
        reading = readings_map.get(sid) if isinstance(readings_map, Mapping) else None
        state = running.get(sid, UNKNOWN)
        ctx = ctx_for(str(session.get("cwd", ""))) if _needs_threshold(session, state, reading) else None
        row = standalone_row(session, state, now, dir_exists, reading=reading, ctx=ctx)
        if row is not None:
            rows.append(row)
    rows.extend(worktree_row(w, standalone, running, readings_map) for w in unlinked_worktrees)
    return sorted(rows, key=lambda r: (r.group, r.since or "~", r.name))
