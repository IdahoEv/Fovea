"""Everything about one entry (`fovea show`), in one fixed layout. An item with no value is left out."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fovea.contracts import TreeState
from fovea.record.query import WorkstreamEntry
from fovea.settings.layers import SettingsContext
from fovea.ui import tags as tag_rules
from fovea.ui.parked import park_note
from fovea.ui.row_names import session_name
from fovea.ui.view import (
    GLYPHS,
    UNKNOWN,
    ResumeCommand,
    Row,
    age,
    session_quota_alert,
    session_status,
    sync_glyphs,
    usage_fields,
    workstream_row,
)

SESSION_ITEMS = ("purpose", "goal", "summary", "end_reason", "cwd", "started_at", "updated_at")


def session_kind(session: Mapping[str, Any]) -> str:
    if not session.get("workstream_id"):
        return "standalone"
    return "helper" if session.get("role") == "helper" else "session"


def session_detail(
    session: Mapping[str, Any],
    running: str,
    now: str,
    resume_command: ResumeCommand,
    *,
    tree: TreeState | None = None,
    host: str = "",
    host_name: str = "",
    reading: Mapping[str, Any] | None = None,
    ctx: SettingsContext | None = None,
) -> dict[str, Any]:
    status, note = session_status(session, running, now)
    usage = usage_fields(reading, now)
    alert = session_quota_alert(session, running, reading, ctx, now)
    attention = list(session.get("attention", []))
    return {
        "id": session.get("id"),
        "kind": session_kind(session),
        "name": session_name(session, reading),
        "tags": tag_rules.session_tags(
            dict(session), attention=(alert is not None or bool(tag_rules.open_attention(dict(session))))
        ),
        "tool": session.get("tool"),
        "native_id": session.get("native_id"),
        "role": session.get("role", ""),
        "workstream_id": session.get("workstream_id", ""),
        "purpose": session.get("purpose", ""),
        "goal": session.get("goal", ""),
        "summary": session.get("summary", ""),
        "state": session.get("state"),
        "end_reason": session.get("end_reason", ""),
        "running": running,
        "status": status,
        "last_activity": note,
        "cwd": session.get("cwd", ""),
        "repo": session.get("repo", ""),
        "host": host,
        "host_name": host_name,
        "tree": asdict(tree) if tree else None,
        "started_at": session.get("started_at", ""),
        "updated_at": session.get("updated_at", ""),
        "transcript_path": session.get("transcript_path", ""),
        "previous_id": session.get("previous_id", ""),
        "resume": resume_command(str(session.get("tool", "")), str(session.get("native_id", ""))),
        "attention": attention,
        "quota_alert": asdict(alert) if alert is not None else None,
        "quota_warning": alert is not None,
        "ticket": "",
        "pr_number": 0,
        "pr_url": "",
        "ticket_url": "",
        "has_reading": bool(usage),
        "model": usage.get("model", ""),
        "effort": usage.get("effort", ""),
        "context_percent": usage.get("context_percent"),
        "cost_usd": usage.get("cost_usd"),
        "quota_5h_pct": usage.get("quota_5h_pct"),
        "quota_7d_pct": usage.get("quota_7d_pct"),
        "quota_read_at": usage.get("quota_read_at", ""),
        "quota_stale": bool(usage.get("quota_stale", False)),
        "read_at": now,
    }


def workstream_detail(
    entry: WorkstreamEntry,
    linked: list[dict[str, Any]],
    running: Mapping[str, str],
    settings_ctx: SettingsContext | None,
    now: str,
    resume_command: ResumeCommand,
    pr_entry: Mapping[str, Any] | None = None,
    *,
    tree: TreeState | None = None,
    project: str = "",
    host: str = "",
    host_name: str = "",
    readings: Mapping[str, Any] | None = None,
    settings_fallback: SettingsContext | None = None,
) -> dict[str, Any]:
    """An unreadable or missing record supplies nothing: its contents can't be taken as current."""
    row = workstream_row(
        entry, linked, running, settings_ctx, now, pr_entry, project,
        readings=readings, settings_fallback=settings_fallback,
    )
    readable = entry.status == "ok"
    record = (entry.record or {}) if readable else {}
    return {
        "id": entry.id,
        "kind": "workstream",
        "path": entry.path,
        "status": entry.status,
        "reason": entry.reason,
        "agent_status": row.status if readable else UNKNOWN,
        "last_activity": row.last_activity if readable else "",
        "agent": row.agent,
        "name": row.name if readable else entry.id,
        "project": row.project,
        "host": host,
        "host_name": host_name,
        "slug": record.get("slug", ""),
        "title": record.get("title", ""),
        "summary": record.get("summary", ""),
        "type": record.get("type", ""),
        "group": record.get("group", ""),
        "branch": record.get("branch", ""),
        "tickets": record.get("tickets", []),
        "tree": asdict(tree) if tree else None,
        "stage": record.get("stage", ""),
        "stage_updated_at": record.get("stage_updated_at", ""),
        "tags": list(row.tags),
        "park": park_note(row.park_reason, row.park_until) if row.parked else "",
        "ready_to_merge": row.ready_to_merge,
        "remaining": list(row.remaining),
        "waiting_on_teammate": row.waiting_on_teammate,
        "github": dict(pr_entry) if pr_entry else None,
        "reviews": tag_rules.effective_reviews(record) if record else [],
        "prs": record.get("prs", []),
        "attention": list(record.get("attention", [])),
        "ticket": row.ticket,
        "goal": row.goal,
        "pr_number": row.pr,
        "pr_url": row.pr_url,
        "ticket_url": row.ticket_url,
        "open_alerts": [asdict(a) for a in row.alerts],
        "has_reading": readings is not None,
        "quota_warning": any(a.cause == "quota" for a in row.alerts),
        "model": row.model,
        "effort": row.effort,
        "context_percent": row.context_percent,
        "cost_usd": row.cost_usd,
        "quota_5h_pct": row.quota_5h_pct,
        "quota_7d_pct": row.quota_7d_pct,
        "quota_read_at": row.quota_read_at,
        "quota_stale": row.quota_stale,
        "created_at": record.get("created_at", ""),
        "updated_at": record.get("updated_at", ""),
        "read_at": now,
        "sessions": [
            session_detail(
                s, running.get(str(s.get("id")), UNKNOWN), now, resume_command, host=host, host_name=host_name,
                reading=(readings or {}).get(str(s.get("id", ""))) if readings is not None else None,
                ctx=settings_ctx or settings_fallback,
            )
            for s in sorted(linked, key=lambda s: (s.get("role") != "lead", str(s.get("id", ""))))
        ],
    }


def worktree_detail(
    worktree: Mapping[str, Any],
    sessions: Sequence[Mapping[str, Any]],
    running: Mapping[str, str],
    now: str,
    resume_command: ResumeCommand,
    *,
    tree: TreeState | None = None,
    host: str = "",
    host_name: str = "",
    readings: Mapping[str, Any] | None = None,
    ctx: SettingsContext | None = None,
) -> dict[str, Any]:
    """A worktree no record covers, with any unlinked session working in its folder."""
    return {
        "kind": "worktree",
        "path": worktree.get("path", ""),
        "branch": worktree.get("branch", ""),
        "project": worktree.get("project", ""),
        "host": host,
        "host_name": host_name,
        "goal": str(worktree.get("branch") or Path(worktree.get("path", "")).name),
        "ticket": "",
        "pr_number": 0,
        "status": "none",
        "tree": asdict(tree) if tree else None,
        "read_at": now,
        "sessions": [
            session_detail(
                s, running.get(str(s.get("id")), UNKNOWN), now, resume_command, host=host, host_name=host_name,
                reading=(readings or {}).get(str(s.get("id", ""))) if readings is not None else None,
                ctx=ctx,
            )
            for s in sessions
        ],
    }


def unreadable_session_detail(session_id: str, reason: str) -> dict[str, Any]:
    return {"id": session_id, "kind": "session", "status": UNKNOWN, "reason": reason}


def render_unreadable_session(detail: Mapping[str, Any]) -> str:
    return f"session {detail['id']}\n  status: {UNKNOWN} (record unreadable: {detail['reason']})"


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


def tree_summary(tree: Mapping[str, Any]) -> str:
    if not tree["readable"]:
        return "git NA"
    changed, untracked = tree["changed"], tree["untracked"]
    ahead, behind = tree["ahead"], tree["behind"]
    counts = [f"{n} {what}" for n, what in ((changed, "changed"), (untracked, "untracked")) if n]
    words = [", ".join(counts) or "clean"]
    if not tree["compared_with"]:
        words.append("nothing to compare with")
    elif ahead or behind:
        words.append(f"ahead {ahead}, behind {behind} of {tree['compared_with']}")
    else:
        words.append(f"in sync with {tree['compared_with']}")
    glyphs, said = sync_glyphs(TreeState(**tree)), "; ".join(words)
    return f"{glyphs} ({said})" if glyphs else said


def _timed(value: str, now: str) -> str:
    old = age(value, now)
    return f"{value} ({old} ago)" if old else value


def _items(pairs: Sequence[tuple[str, Any]], indent: str) -> list[str]:
    return [f"{indent}{key}: {value}" for key, value in pairs if value]


def _alert_line(alert: Mapping[str, Any], indent: str) -> str:
    state = f"cleared {alert['cleared_at']}" if alert.get("cleared_at") else "OPEN"
    extras = "".join(
        f"; {label} {alert[key]}" for key, label in (("effort", "effort"), ("holds_up", "holds up")) if alert.get(key)
    )
    return (f"{indent}[!] {alert.get('cause')}: {alert.get('request', '')!r} since {alert.get('since')} "
            f"({state}){extras}")


def _header(kind: str, name: str, tags: Sequence[str]) -> str:
    return f"{GLYPHS.get(kind, GLYPHS['standalone'])} {name}  {tag_rules.format_tags(list(tags))}".rstrip()


def title_glyph(kind: str) -> str:
    return GLYPHS.get(kind, GLYPHS["standalone"])


def header_row(detail: Mapping[str, Any]) -> Row:
    """The entry behind a detail's title line, for the title screen templates."""
    kind = str(detail.get("kind", "session"))
    return Row(
        kind=kind,
        glyph=title_glyph(kind),
        agent=str(detail.get("agent") or detail.get("tool") or ""),
        name=str(detail.get("name") or detail.get("branch") or detail.get("path", "")),
        tags=tuple(detail.get("tags", []) or ()),
        status=str(detail.get("agent_status") or detail.get("status") or UNKNOWN),
        group=8,
        summary=str(detail.get("summary", "") or ""),
        project=str(detail.get("project") or detail.get("repo") or ""),
        host=str(detail.get("host", "") or ""),
        host_name=str(detail.get("host_name", "") or ""),
        ticket=str(detail.get("ticket", "") or ""),
        goal=str(detail.get("goal", "") or ""),
        pr=int(detail.get("pr_number") or 0),
        pr_url=str(detail.get("pr_url", "") or ""),
        ticket_url=str(detail.get("ticket_url", "") or ""),
        quota_5h_pct=detail.get("quota_5h_pct"),
        quota_7d_pct=detail.get("quota_7d_pct"),
        quota_read_at=str(detail.get("quota_read_at", "") or ""),
        quota_stale=bool(detail.get("quota_stale", False)),
        model=str(detail.get("model", "") or ""),
        effort=str(detail.get("effort", "") or ""),
        context_percent=detail.get("context_percent"),
        cost_usd=detail.get("cost_usd"),
    )


def _titled(header: str | None, kind: str, legacy: str) -> str:
    if not header or not header.strip():
        return legacy
    glyph = title_glyph(kind)
    return header if header.startswith(glyph) else f"{glyph} {header}".rstrip()


def _pct_text(pct: Any, stale: bool = False) -> str:
    if pct is None:
        return "NA"
    return f"{int(float(pct))}%" + (" (stale)" if stale else "")


def _quota_line(alert: Mapping[str, Any], stale: bool, indent: str) -> str:
    note = " (stale reading)" if stale else ""
    return f"{indent}[!] quota: {alert.get('request', '')}{note}"


def _usage_lines(detail: Mapping[str, Any]) -> list[tuple[str, str]]:
    stale = bool(detail.get("quota_stale"))
    context = detail.get("context_percent")
    cost = detail.get("cost_usd")
    note = " (stale)" if stale else ""
    return [
        ("model", str(detail.get("model") or "NA")),
        ("effort", str(detail.get("effort") or "NA")),
        ("context", f"{int(float(context))}%{note}" if context is not None else "NA"),
        ("cost", f"${float(cost):.2f}{note}" if cost is not None else "$NA"),
        ("quota 5h", _pct_text(detail.get("quota_5h_pct"), stale)),
        ("quota 7d", _pct_text(detail.get("quota_7d_pct"), stale)),
    ]


def _session_lines(detail: Mapping[str, Any], indent: str) -> list[str]:
    now = str(detail.get("read_at", ""))
    note = f" ({detail['last_activity']})" if detail.get("last_activity") else ""
    values = {key: detail.get(key, "") for key in SESSION_ITEMS}
    for key in ("started_at", "updated_at"):
        values[key] = _timed(str(values[key]), now)
    lines = _items(
        [
            ("agent", detail.get("tool")),
            ("status", detail["status"] + note),
            ("running", detail["running"]),
            *_usage_lines(detail),
            *((key.removesuffix("_at"), value) for key, value in values.items()),
            ("tree", tree_summary(detail["tree"]) if detail.get("tree") else ""),
            ("branch", (detail.get("tree") or {}).get("branch")),
            ("resume", detail.get("resume")),
            ("transcript", detail.get("transcript_path")),
            ("previous", detail.get("previous_id")),
        ],
        indent,
    )
    alert = detail.get("quota_alert")
    if alert:
        lines.append(_quota_line(alert, bool(detail.get("quota_stale")), indent))
    return lines + [_alert_line(a, indent) for a in detail.get("attention", [])]


def _linked_lines(sessions: Sequence[Mapping[str, Any]], indent: str, shown: str = "") -> list[str]:
    if not sessions:
        return [f"{indent}no linked sessions"]
    lines: list[str] = []
    for session in sessions:
        heading = f"{indent}session {session['id']}  ({session.get('role') or 'unlinked'}, {session['state']})"
        if session["id"] == shown:
            lines.append(f"{heading}: shown above")
        else:
            lines.extend([heading, *_session_lines(session, indent + "  ")])
    return lines


def render_session_detail(detail: Mapping[str, Any], *, header: str | None = None) -> str:
    lines = [_titled(header, str(detail["kind"]), _header(detail["kind"], detail["name"], detail["tags"]))]
    lines += _items(
        [
            ("kind", detail["kind"]),
            ("id", detail["id"]),
            ("role", detail.get("role")),
            ("state", detail.get("state")),
            ("project", detail.get("repo")),
            ("host", detail.get("host_name") or detail.get("host")),
        ],
        "  ",
    )
    return "\n".join(lines + _session_lines(detail, "  "))


def render_worktree_detail(detail: Mapping[str, Any], *, header: str | None = None) -> str:
    lines = [_titled(header, "worktree", _header("worktree", str(detail.get("branch") or detail["path"]), []))]
    lines += _items(
        [
            ("kind", "worktree"),
            ("status", "none (no workstream record)"),
            ("project", detail.get("project")),
            ("host", detail.get("host_name") or detail.get("host")),
            ("branch", detail.get("branch")),
            ("path", detail["path"]),
            ("tree", tree_summary(detail["tree"]) if detail.get("tree") else ""),
        ],
        "  ",
    )
    return "\n".join(lines + _linked_lines(detail["sessions"], "  "))


def _workstream_status(detail: Mapping[str, Any]) -> str:
    if detail["status"] == "unreadable":
        return f"{UNKNOWN} (record unreadable: {detail['reason']})"
    if detail["status"] != "ok":
        return f"{UNKNOWN} ({detail['reason']})"
    note = f" ({detail['last_activity']})" if detail.get("last_activity") else ""
    return f"{detail['agent_status']}{note}"


def render_workstream_detail(
    detail: Mapping[str, Any], *, shown: str = "", header: str | None = None
) -> str:
    """`shown` is a linked session already printed in full, which is only named here."""
    now = str(detail["read_at"])
    stage = detail.get("stage")
    if stage and detail.get("stage_updated_at"):
        stage = f"{stage} since {_timed(detail['stage_updated_at'], now)}"
    lines = [_titled(header, "workstream", _header("workstream", detail["name"], detail["tags"]))]
    lines += _items(
        [
            ("kind", "workstream"),
            ("id", detail["id"]),
            ("status", _workstream_status(detail)),
            ("agent", detail.get("agent")),
            ("project", detail.get("project")),
            ("host", detail.get("host_name") or detail.get("host")),
            ("slug", detail.get("slug")),
            ("title", detail.get("title")),
            ("summary", detail.get("summary")),
            ("type", detail.get("type")),
            ("group", detail.get("group")),
            *(
                ("ticket", " ".join(p for p in (f"{t.get('provider')}#{t.get('id')}", t.get("title"), t.get("url")) if p))
                for t in detail.get("tickets", [])
            ),
            ("branch", detail.get("branch")),
            ("path", detail.get("path")),
            ("tree", tree_summary(detail["tree"]) if detail.get("tree") else ""),
            ("stage", stage),
            ("created", _timed(str(detail.get("created_at", "")), now)),
            ("updated", _timed(str(detail.get("updated_at", "")), now)),
        ],
        "  ",
    )
    if detail.get("park"):
        lines.append(f"  {detail['park']}")
    for pr in detail.get("prs", []):
        parts = (f"PR #{pr.get('number')}: {pr.get('state')}", pr.get("title"), pr.get("url"))
        lines.append("  " + " ".join(str(p) for p in parts if p))
    github = detail.get("github")
    if github:
        lines.append(f"  github: {github_summary(github, now)}")
    elif any(pr.get("state") == "open" for pr in detail.get("prs", [])):
        lines.append("  github: not read")
    quota_alerts = [a for a in detail.get("open_alerts", []) if a.get("cause") == "quota"]
    if quota_alerts:
        lines.append(_quota_line(quota_alerts[0], bool(detail.get("quota_stale")), "  "))
    elif detail.get("has_reading"):
        stale_note = " (stale)" if detail.get("quota_stale") else ""
        lines.append(
            f"  quota: 5h {_pct_text(detail.get('quota_5h_pct'))}, 7d {_pct_text(detail.get('quota_7d_pct'))}{stale_note}"
        )
    if detail.get("ready_to_merge"):
        lines.append("  [!] ready to merge")
    elif detail.get("waiting_on_teammate"):
        lines.append("  waiting on teammate approval")
    elif detail.get("remaining"):
        lines.append("  remains: " + ", ".join(detail["remaining"]))
    for review in detail.get("reviews", []):
        who = review.get("source", "") + (f"/{review['reviewer']}" if review.get("reviewer") else "")
        lines.append(f"  review {who}: {review.get('status')} round {review.get('round')} ({review.get('updated_at')})")
    lines += [_alert_line(a, "  ") for a in detail.get("attention", [])]
    return "\n".join(lines + _linked_lines(detail.get("sessions", []), "  ", shown))
