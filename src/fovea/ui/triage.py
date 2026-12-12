"""The Triage List: entries built from host snapshots (the `fovea snapshot --host-json` shape), then filtered,
grouped and fitted to a terminal. Every view reads the same rows."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from fovea.record.query import HostState, WorkstreamEntry
from fovea.settings.layers import SettingsContext
from fovea.ui import tags as tag_rules
from fovea.ui.view import Alert, DirExists, Row, age, build_rows, is_dir

LIST_REQUEST_CHARS = 80
HOST_LABEL_CHARS = 8
MIN_SUMMARY_CHARS = 12
LIVE_STATUSES = ("working", "waiting", "idle")
GROUP_KEYS = ("project", "host")
GRAY, RESET = "\033[90m", "\033[0m"


def host_label(host_id: str) -> str:
    return host_id[:HOST_LABEL_CHARS]


def host_state(snapshot: Mapping[str, Any]) -> tuple[HostState, dict[str, str]]:
    """A snapshot back as the host state and running checks it was taken from."""
    workstreams = tuple(
        WorkstreamEntry(str(w.get("id", "")), str(w.get("path", "")), str(w.get("status", "")), w.get("record"),
                        str(w.get("reason", "")))
        for w in snapshot.get("workstreams", [])
        if isinstance(w, dict)
    )
    sessions = tuple(s for s in snapshot.get("sessions", []) if isinstance(s, dict))
    running = {
        str(c.get("session_id", "")): str(c.get("state", "unknown"))
        for c in snapshot.get("running_checks", [])
        if isinstance(c, dict)
    }
    return HostState(sessions=sessions, workstreams=workstreams), running


def build(
    snapshots: Sequence[Mapping[str, Any]],
    *,
    now: str,
    settings: Mapping[str, SettingsContext] | None = None,
    prs: Mapping[str, Mapping[str, Any]] | None = None,
    projects: Mapping[str, str] | None = None,
    dir_exists: DirExists = is_dir,
) -> list[Row]:
    """Rows from every snapshot, in urgency order across hosts."""
    rows: list[Row] = []
    for snapshot in snapshots:
        host, running = host_state(snapshot)
        label = host_label(str(snapshot.get("host_id", "")))
        built = build_rows(host, running, settings or {}, now, prs, projects, dir_exists)
        rows.extend(_on_host(row, label) for row in built)
    return sorted(rows, key=lambda r: (r.group, r.since or "~", r.name))


def _on_host(row: Row, label: str) -> Row:
    return replace(row, host=label, helpers=tuple(replace(h, host=label) for h in row.helpers))


def filter_rows(rows: list[Row], *, project: str = "", host: str = "") -> list[Row]:
    """Exact project (`owner/repo`); host by ID prefix."""
    def on_host(row: Row) -> bool:
        return not host or (bool(row.host) and (host.startswith(row.host) or row.host.startswith(host)))

    return [r for r in rows if (not project or r.project == project) and on_host(r)]


def _clip(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    return text if len(text) <= limit else text[: max(0, limit - 1)].rstrip() + "…"


def _alert_text(alert: Alert, now: str) -> str:
    request = f' "{_clip(alert.request, LIST_REQUEST_CHARS)}"' if alert.request else ""
    waited = age(alert.since, now)
    return f"{alert.cause}{request}" + (f" {waited}" if waited else "")


def _status(row: Row, now: str, *, brief: bool = False) -> str:
    if row.status in LIVE_STATUSES and row.status_since:
        return f"{row.status} {age(row.status_since, now)}"
    if row.last_activity and row.status in ("unknown", "ended") and not brief:
        return f"{row.status} ({row.last_activity})"
    return row.status


def _outcome(row: Row, now: str) -> str:
    if row.alerts:
        return "· " + "; ".join(_alert_text(a, now) for a in row.alerts)
    if row.ready_to_merge:
        return "· ready to merge"
    if row.waiting_on_teammate:
        return "· waiting on teammate approval"
    if row.remaining:
        return "· remains: " + ", ".join(row.remaining)
    return ""


def render_row(row: Row, now: str, *, indent: str = "", width: int = 0) -> str:
    """One line. To fit a narrow terminal it drops the summary, then the last-activity note, then clips
    what follows the status, so what needs you stays visible longest."""
    hidden = [h for h in row.helpers if not h.alerts]
    helpers = f"(+{len(hidden)} helper{'s' if len(hidden) > 1 else ''})" if hidden else ""

    def join(status: str, summary: str) -> str:
        parts = [f"{indent}{row.glyph}", f"{row.agent or '':<9}", row.name, tag_rules.format_tags(list(row.tags)),
                 status, summary, helpers, _outcome(row, now)]
        return "  ".join(p for p in parts if p)

    full = join(_status(row, now), f"— {row.summary}" if row.summary else "")
    if not width or len(full) <= width:
        return full
    for status in (_status(row, now), _status(row, now, brief=True)):
        room = width - len(join(status, "")) - len("  — ")
        if row.summary and room >= MIN_SUMMARY_CHARS:
            return join(status, f"— {_clip(row.summary, room)}")
        if len(join(status, "")) <= width:
            return join(status, "")
    return _clip(join(_status(row, now, brief=True), ""), width)


def _lines(rows: list[Row], now: str, show_helpers: bool, width: int, color: bool) -> list[str]:
    lines: list[str] = []
    for row in rows:
        line = render_row(row, now, width=width)
        lines.append(f"{GRAY}{line}{RESET}" if color and row.done else line)
        lines.extend(
            render_row(h, now, indent="  ", width=width) for h in row.helpers if show_helpers or h.alerts
        )
    return lines


def _group_header(name: str, count: int, width: int) -> str:
    suffix = f" ({count})"
    return _clip(name, width - len(suffix)) + suffix if width and len(name + suffix) > width else name + suffix


def render_list(
    rows: list[Row], now: str, *, show_helpers: bool = False, group_by: str = "", width: int = 0, color: bool = False
) -> str:
    """With `color`, merged entries awaiting cleanup print gray."""
    if not rows:
        return "No open workstreams or sessions on this host."
    if group_by not in GROUP_KEYS:
        return "\n".join(_lines(rows, now, show_helpers, width, color))
    groups: dict[str, list[Row]] = {}
    for row in rows:
        groups.setdefault(getattr(row, group_by) or f"(no {group_by})", []).append(row)
    out: list[str] = []
    for name, members in groups.items():
        out.append(_group_header(name, len(members), width))
        out.extend(f"  {line}" for line in _lines(members, now, show_helpers, max(0, width - 2) if width else 0, color))
    return "\n".join(out)
