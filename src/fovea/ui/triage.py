"""The Triage List: entries built from host snapshots (the `fovea snapshot --host-json` shape), then filtered,
grouped and fitted to a terminal. Every view reads the same rows."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from fovea.record.query import (
    HostState,
    WorkstreamEntry,
    newer_schema,
    readable_entry,
    readable_session,
)
from fovea.settings.layers import SettingsContext
from fovea.ui import join
from fovea.ui import tags as tag_rules
from fovea.ui.parked import park_note
from fovea.ui.screens import ListTable, ScreenTemplateError, render_list_table, render_title
from fovea.ui.snapshot import SCHEMA_VERSION
from fovea.ui.templates import TemplateSyntaxError
from fovea.ui.view import (
    GLYPHS,
    LATE_GROUP,
    DirExists,
    Row,
    age,
    alert_text,
    build_rows,
    is_dir,
    seconds_old,
    urgency_group,
)

HOST_LABEL_CHARS = 8
THIS_COMPUTER, OTHER_COMPUTER = "This computer", "Other computer"
MIN_SUMMARY_CHARS = 12
LIVE_STATUSES = ("working", "waiting", "idle")
GROUP_KEYS = ("project", "host", "agent", "kind")
GRAY, RESET = "\033[90m", "\033[0m"
HOST_FRESH_SECONDS = 120


def host_label(host_id: str) -> str:
    return host_id[:HOST_LABEL_CHARS]


def remote_name(snapshot: Mapping[str, Any]) -> str:
    """The `hosts.<name>` another host's report was collected under."""
    return str(snapshot.get("machine", "")) or OTHER_COMPUTER


def host_state(snapshot: Mapping[str, Any]) -> tuple[HostState, dict[str, str]]:
    """A snapshot back as the host state and running checks it was taken from."""
    workstreams = tuple(
        readable_entry(WorkstreamEntry(
            str(w.get("id", "")), str(w.get("path", "")), str(w.get("status", "")), w.get("record"),
            str(w.get("reason", "")), w.get("cleanup"), str(w.get("repo", "")),
            str(w.get("common_dir", "")),
        ))
        for w in snapshot.get("workstreams", [])
        if isinstance(w, dict)
    )
    received = [s for s in snapshot.get("sessions", []) if isinstance(s, dict)]
    newer = {str(s.get("id", "")) for s in received if newer_schema(s)}
    sessions = tuple(readable_session(s) for s in received)
    running = {
        str(c.get("session_id", "")): str(c.get("state", "unknown"))
        for c in snapshot.get("running_checks", [])
        if isinstance(c, dict)
    }
    running.update(dict.fromkeys(newer, "unknown"))
    carried_readings = snapshot.get("readings")
    readings = (
        {str(k): v for k, v in carried_readings.items() if isinstance(v, dict)}
        if isinstance(carried_readings, dict) else {}
    )
    return HostState(sessions=sessions, workstreams=workstreams, readings=readings), running


def unreadable(snapshot: Mapping[str, Any]) -> str:
    """Why a host snapshot can't be interpreted, or "" when it can."""
    if "sessions" not in snapshot and snapshot.get("collect_error"):
        return str(snapshot["collect_error"])
    version = snapshot.get("schema_version")
    if not isinstance(version, int) or isinstance(version, bool):
        return "snapshot unreadable"
    if version > SCHEMA_VERSION:
        return f"snapshot format v{version} is newer than this fovea reads"
    return ""


def is_current(read_at: str, now: str) -> bool:
    """A host report is substantiated only while recent; until a collector refreshes it, it is its last report."""
    old = seconds_old(read_at, now)
    return old is not None and old <= HOST_FRESH_SECONDS


def is_stale(snapshot: Mapping[str, Any], now: str) -> bool:
    """Its entries belong in the stale section: unreadable, last collection failed, or too old to stand for now."""
    if unreadable(snapshot) or snapshot.get("collect_error"):
        return True
    return not is_current(str(snapshot.get("read_at", "")), now)


def latest_per_host(snapshots: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    latest: dict[str, Mapping[str, Any]] = {}
    for snapshot in snapshots:
        host_id = str(snapshot.get("host_id", ""))
        kept = latest.get(host_id)
        if kept is None or str(snapshot.get("read_at", "")) > str(kept.get("read_at", "")):
            latest[host_id] = snapshot
    return list(latest.values())


def _unknown_host(label: str, name: str, why: str, read_at: str) -> Row:
    return Row(kind="host", glyph=GLYPHS["host"], agent="", name=f"host {name}", tags=(), status="unknown",
               group=LATE_GROUP, last_activity=why, host=label, host_name=name, stale=True, read_at=read_at)


def build(
    snapshots: Sequence[Mapping[str, Any]],
    *,
    now: str,
    settings: Mapping[str, SettingsContext] | None = None,
    prs: Mapping[str, Mapping[str, Any]] | None = None,
    projects: Mapping[str, str] | None = None,
    dir_exists: DirExists = is_dir,
    local_host: str = "",
    settings_fallback: SettingsContext | None = None,
    settings_for: Callable[[str], SettingsContext | None] | None = None,
    local_name: str = "",
) -> list[Row]:
    """Rows from the newest snapshot of each host, in urgency order, with unsubstantiated hosts' rows last
    as the stale section. Directories are checked only on `local_host` (every host when it is unset).
    `settings_for` resolves a local folder's settings; other hosts' folders resolve nothing."""
    if (settings_fallback is not None or settings_for is not None) and not local_host:
        raise ValueError("build needs local_host when given local settings")
    rows: list[Row] = []
    for snapshot in latest_per_host(snapshots):
        host_id = str(snapshot.get("host_id", ""))
        label, read_at = host_label(host_id), str(snapshot.get("read_at", ""))
        local = not local_host or host_id == local_host
        # `local` also covers an unknown local ID, which is not enough to call a host this one.
        name = (local_name or THIS_COMPUTER) if host_id == local_host else remote_name(snapshot)
        why = unreadable(snapshot)
        if why:
            rows.append(_unknown_host(label, name, why, read_at))
            continue
        host, running = host_state(snapshot)
        exists = dir_exists if not local_host or host_id == local_host else _anywhere
        unlinked = [w for w in snapshot.get("unlinked_worktrees", []) if isinstance(w, dict)]
        carried = snapshot.get("projects")
        known = {**(carried if isinstance(carried, dict) else {}), **(projects or {})}
        stale = is_stale(snapshot, now)
        verified: dict[str, str] = {}
        if not stale:
            joins = [j for j in snapshot.get("joins", []) if isinstance(j, dict)]
            sessions, running = join.apply(host.sessions, running, joins)
            host = replace(host, sessions=sessions)
            verified = {str(j.get("session_id", "")): str(j["terminal"]) for j in joins if j.get("terminal")}
        built = build_rows(
            host, running, settings or {}, now, prs, known, exists, unlinked,
            readings=host.readings,
            # A threshold resolved from this checkout or cwd says nothing about another host's agents.
            settings_fallback=settings_fallback if local else None,
            settings_for=settings_for if local else None,
        )
        rows.extend(_on_host(_on_terminal(row, verified), label, name, stale, read_at) for row in built)
    return sorted(rows, key=lambda r: (r.stale, r.group, r.since or "~", r.name))


def _on_terminal(row: Row, verified: Mapping[str, str]) -> Row:
    helpers = tuple(replace(h, terminal=verified.get(h.session_id, "")) for h in row.helpers)
    return replace(row, terminal=verified.get(row.session_id, ""), helpers=helpers)


def _anywhere(path: str) -> bool:
    return True


def _on_host(row: Row, label: str, name: str, stale: bool, read_at: str) -> Row:
    """Only a stale entry carries its own read time; a current one was read with the list."""
    read_at = read_at if stale else ""
    if stale:
        row = _last_seen(row)
    helpers = tuple(
        replace(_last_seen(h) if stale else h, host=label, host_name=name, stale=stale, read_at=read_at) for h in row.helpers
    )
    return replace(row, host=label, host_name=name, stale=stale, read_at=read_at, helpers=helpers)


def _last_seen(row: Row) -> Row:
    """A stale row says what was last seen, never what is true now: no live status and no readiness."""
    status, note, group, since = row.status, row.last_activity, row.group, row.since
    if status in (*LIVE_STATUSES, "ended", "unknown"):
        note = note if status == "unknown" else f"last seen {status}"
        status = "unknown"
    if row.ready_to_merge and not row.done:
        group, since = urgency_group(list(row.alerts), False, status)
    agent = f"{row.agent.removesuffix('?')}?" if row.agent else ""
    tags = tuple(t for t in row.tags if t != "!" or row.alerts)
    return replace(
        row, status=status, last_activity=note, group=group, since=since, agent=agent, tags=tags,
        status_since="", ready_to_merge=False, waiting_on_teammate=False, remaining=(),
    )


def filter_rows(rows: list[Row], *, project: str = "", host: str = "") -> list[Row]:
    """Exact project (`owner/repo`); host by name or ID prefix."""
    return [r for r in rows if (not project or r.project == project) and (not host or r.is_on(host))]


def _clip(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    return text if len(text) <= limit else text[: max(0, limit - 1)].rstrip() + "…"


def read_note(row: Row, now: str) -> str:
    name = row.host_display
    return f"{name}, read {age(row.read_at, now) or '?'} ago" if row.read_at else f"{name}, never read"


def status_text(row: Row, now: str, *, brief: bool = False) -> str:
    read = f" [{read_note(row, now)}]" if row.stale else ""
    if row.status in LIVE_STATUSES and row.status_since:
        return f"{row.status} {age(row.status_since, now)}{read}"
    if row.last_activity and row.status in ("unknown", "ended") and not brief:
        return f"{row.status} ({row.last_activity}){read}"
    return row.status + read


def outcome_text(row: Row, now: str) -> str:
    if row.parked:
        return "· " + park_note(row.park_reason, row.park_until)
    if row.alerts:
        return "· " + "; ".join(alert_text(a, now) for a in row.alerts)
    if row.ready_to_merge:
        return "· ready to merge"
    if row.waiting_on_teammate:
        return "· waiting on teammate approval"
    if row.remaining:
        return "· remains: " + ", ".join(row.remaining)
    if row.note:
        return f"· {row.note}"
    return ""


def render_row(row: Row, now: str, *, indent: str = "", width: int = 0) -> str:
    """One line. To fit a narrow terminal it drops the summary, then the last-activity note, then clips
    what follows the status, so what needs you stays visible longest."""
    hidden = [h for h in row.helpers if not h.alerts]
    helpers = f"(+{len(hidden)} helper{'s' if len(hidden) > 1 else ''})" if hidden else ""

    def join(status: str, summary: str) -> str:
        parts = [f"{indent}{row.glyph}", f"{row.agent or '':<9}", row.name, tag_rules.format_tags(list(row.tags)),
                 status, summary, helpers, outcome_text(row, now)]
        return "  ".join(p for p in parts if p)

    full = join(status_text(row, now), f"— {row.summary}" if row.summary else "")
    if not width or len(full) <= width:
        return full
    for status in (status_text(row, now), status_text(row, now, brief=True)):
        room = width - len(join(status, "")) - len("  — ")
        if row.summary and room >= MIN_SUMMARY_CHARS:
            return join(status, f"— {_clip(row.summary, room)}")
        if len(join(status, "")) <= width:
            return join(status, "")
    return _clip(join(status_text(row, now, brief=True), ""), width)


def status_note(row: Row, now: str, *, brief: bool = False) -> str:
    """The part of the legacy status segment a `list_row` template does not already show."""
    bits: list[str] = []
    if row.status in LIVE_STATUSES and row.status_since:
        bits.append(age(row.status_since, now))
    elif row.last_activity and row.status in ("unknown", "ended") and not brief:
        bits.append(f"({row.last_activity})")
    if row.stale:
        bits.append(f"[{read_note(row, now)}]")
    return " ".join(bits)


def _ctx_for(
    row: Row,
    settings: Mapping[str, SettingsContext] | None,
    default: SettingsContext | None,
    settings_for: Callable[[str], SettingsContext | None] | None = None,
    local_host: str = "",
) -> SettingsContext | None:
    ctx = (settings or {}).get(row.workstream_id) if row.workstream_id else None
    local = not local_host or row.host == host_label(local_host)
    if ctx is None and local and settings_for is not None and row.path:
        ctx = settings_for(row.path)
    return ctx or default


def _report(errors: list[str] | None, exc: Exception) -> None:
    if errors is not None and str(exc) not in errors:
        errors.append(str(exc))


def _template_line(
    row: Row, templ: str, now: str, *, indent: str = "", width: int = 0, main: bool = True
) -> str:
    hidden = [h for h in row.helpers if not h.alerts] if main else []
    helpers = f"(+{len(hidden)} helper{'s' if len(hidden) > 1 else ''})" if hidden else ""

    def join(note: str, summary: str) -> str:
        parts = [f"{indent}{row.glyph}", f"{row.agent or '':<9}", templ, note, summary, helpers, outcome_text(row, now)]
        return "  ".join(p for p in parts if p)

    full = join(status_note(row, now), f"— {row.summary}" if row.summary else "")
    if not width or len(full) <= width:
        return full
    for note in (status_note(row, now), status_note(row, now, brief=True)):
        room = width - len(join(note, "")) - len("  — ")
        if row.summary and room >= MIN_SUMMARY_CHARS:
            return join(note, f"— {_clip(row.summary, room)}")
        if len(join(note, "")) <= width:
            return join(note, "")
    return _clip(join(status_note(row, now, brief=True), ""), width)


def lead_table(
    rows: list[Row],
    settings: Mapping[str, SettingsContext] | None = None,
    default_settings: SettingsContext | None = None,
    template_errors: list[str] | None = None,
    settings_for: Callable[[str], SettingsContext | None] | None = None,
    local_host: str = "",
    *,
    now: str,
    header: bool = False,
) -> ListTable:
    """Each row's `list_row` template output, or nothing when the template can't be used."""
    if not rows:
        return ListTable("", [])
    ctxs = [_ctx_for(row, settings, default_settings, settings_for, local_host) for row in rows]
    fallback = default_settings or next((c for c in ctxs if c is not None), SettingsContext(layers=()))
    try:
        return render_list_table(rows, fallback, now=now, row_contexts=ctxs, header=header)
    except (ScreenTemplateError, TemplateSyntaxError) as exc:
        _report(template_errors, exc)
        return ListTable("", [])


def row_texts(
    rows: list[Row],
    screen: str,
    settings: Mapping[str, SettingsContext] | None = None,
    default_settings: SettingsContext | None = None,
    template_errors: list[str] | None = None,
    settings_for: Callable[[str], SettingsContext | None] | None = None,
    local_host: str = "",
    *,
    now: str = "",
) -> list[str]:
    """Each row rendered through the named screen template, or empty where the template can't be used."""
    if not rows:
        return []
    ctxs = [_ctx_for(row, settings, default_settings, settings_for, local_host) for row in rows]
    fallback = default_settings or next((c for c in ctxs if c is not None), SettingsContext(layers=()))
    out: list[str] = []
    for row, ctx in zip(rows, ctxs, strict=True):
        try:
            out.append(render_title(screen, row, ctx or fallback, now=now))
        except (ScreenTemplateError, TemplateSyntaxError) as exc:
            _report(template_errors, exc)
            out.append("")
    return out


def _lines(
    rows: list[Row],
    now: str,
    show_helpers: bool,
    width: int,
    color: bool,
    settings: Mapping[str, SettingsContext] | None = None,
    default_settings: SettingsContext | None = None,
    template_errors: list[str] | None = None,
    settings_for: Callable[[str], SettingsContext | None] | None = None,
    local_host: str = "",
    header: bool = False,
) -> list[str]:
    if settings is None and default_settings is None and settings_for is None:
        lines: list[str] = []
        for row in rows:
            line = render_row(row, now, width=width)
            lines.append(f"{GRAY}{line}{RESET}" if color and row.done else line)
            lines.extend(
                render_row(h, now, indent="  ", width=width) for h in row.helpers if show_helpers or h.alerts
            )
        if header and lines:
            lines.insert(0, "  ".join((" ", f"{'agent':<9}", "name", "tags", "status", "summary", "outcome")))
        return lines
    flat: list[tuple[Row, bool]] = []
    for row in rows:
        flat.append((row, True))
        flat.extend((h, False) for h in row.helpers if show_helpers or h.alerts)
    if not flat:
        return []
    table = lead_table(
        [row for row, _ in flat], settings, default_settings, template_errors, settings_for, local_host,
        now=now, header=header,
    )
    if not table.lines:
        return _lines(rows, now, show_helpers, width, color, header=header)
    lines = []
    if header and table.header:
        lines.append("  ".join((" ", f"{'agent':<9}", table.header)))
    for (row, main), templ in zip(flat, table.lines, strict=True):
        if templ.strip():
            line = _template_line(row, templ, now, indent="" if main else "  ", width=width, main=main)
        else:
            line = render_row(row, now, indent="" if main else "  ", width=width)
        lines.append(f"{GRAY}{line}{RESET}" if color and main and row.done else line)
    return lines


def _group_header(name: str, count: int, width: int) -> str:
    suffix = f" ({count})"
    return _clip(name, width - len(suffix)) + suffix if width and len(name + suffix) > width else name + suffix


def group_title(row: Row, group_by: str) -> str:
    value = row.host_display if group_by == "host" else str(getattr(row, group_by))
    if group_by == "agent":
        value = value.removesuffix("?")
    return value or f"(no {group_by})"


def _section(
    rows: list[Row],
    now: str,
    show_helpers: bool,
    group_by: str,
    width: int,
    color: bool,
    settings: Mapping[str, SettingsContext] | None = None,
    default_settings: SettingsContext | None = None,
    template_errors: list[str] | None = None,
    settings_for: Callable[[str], SettingsContext | None] | None = None,
    local_host: str = "",
    header: bool = False,
) -> list[str]:
    if group_by not in GROUP_KEYS:
        return _lines(
            rows, now, show_helpers, width, color, settings, default_settings, template_errors, settings_for,
            local_host, header,
        )
    groups: dict[str, list[Row]] = {}
    for row in rows:
        groups.setdefault(group_title(row, group_by), []).append(row)
    out: list[str] = []
    for name, members in groups.items():
        out.append(_group_header(name, len(members), width))
        out.extend(
            f"  {line}"
            for line in _lines(
                members, now, show_helpers, max(0, width - 2) if width else 0, color,
                settings, default_settings, template_errors, settings_for, local_host, header,
            )
        )
    return out


def render_list(
    rows: list[Row],
    now: str,
    *,
    show_helpers: bool = False,
    group_by: str = "",
    width: int = 0,
    color: bool = False,
    settings: Mapping[str, SettingsContext] | None = None,
    default_settings: SettingsContext | None = None,
    template_errors: list[str] | None = None,
    settings_for: Callable[[str], SettingsContext | None] | None = None,
    local_host: str = "",
    header: bool = False,
    show_parked: bool = False,
) -> str:
    """With `color`, merged entries awaiting cleanup print gray. Unsubstantiated entries follow under "Stale".

    Given settings, each row's lead segment is its `list_row` template; the status note, summary,
    helper count and outcome (alerts, readiness, notes) still follow it. A template error is
    appended to `template_errors` and that section falls back to the legacy row."""
    if settings_for is not None and not local_host:
        raise ValueError("render_list needs local_host when given settings_for")
    if not rows:
        return "No open workstreams, worktrees or sessions."
    current = [r for r in rows if not r.stale and not r.parked]
    parked = [r for r in rows if r.parked and not r.stale]
    stale = [r for r in rows if r.stale]
    out = _section(
        current, now, show_helpers, group_by, width, color, settings, default_settings, template_errors,
        settings_for, local_host, header,
    )
    if stale:
        out.append(_group_header("Stale", len(stale), width))
        out.extend(
            f"  {line}"
            for line in _lines(
                stale, now, show_helpers, max(0, width - 2) if width else 0, color,
                settings, default_settings, template_errors, settings_for, local_host, header,
            )
        )
    if parked:
        out.append(_group_header("Parked", len(parked), width))
        if show_parked:
            out.extend(
                f"  {line}"
                for line in _lines(
                    parked, now, show_helpers, max(0, width - 2) if width else 0, color,
                    settings, default_settings, template_errors, settings_for, local_host, header,
                )
            )
    return "\n".join(out)
