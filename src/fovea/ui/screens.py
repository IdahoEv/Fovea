"""Triage List entries rendered through each screen's `ui.templates.<screen>` setting."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from fovea.contracts import TreeState
from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import resolve
from fovea.ui import tags as tag_rules
from fovea.ui.templates import (
    TemplateValue,
    closed_line,
    render_line,
    template_fields,
    visible_width,
)
from fovea.ui.view import Row, age, alert_text, sync_glyphs

COLUMN_GAP = "  "
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")

_BOLD = "\x1b[1m"
_DIM = "\x1b[38;2;140;140;140m"
_GREEN = "\x1b[38;2;55;133;4m"
_AMBER = "\x1b[38;2;169;116;0m"
_RED = "\x1b[38;2;200;50;50m"
_BLUE = "\x1b[38;2;0;135;175m"
_ORANGE = "\x1b[38;2;215;95;0m"
_LINK_END = "\x1b]8;;\a"


class ScreenTemplateError(ValueError):
    """A `ui.templates.<screen>` setting that doesn't have the shape of one line."""


def _line_template(screen: str, settings_ctx: SettingsContext, separator: str) -> tuple[str | list[str], str]:
    """The screen's line, as one string or a list of entries, and the text between entries."""
    spec: Any = resolve(f"ui.templates.{screen}", settings_ctx)
    if isinstance(spec, dict):
        lines = spec.get("lines")
        separator = str(spec.get("separator", separator))
        spec = lines[0] if isinstance(lines, list) and len(lines) == 1 else None
    if isinstance(spec, str) or (isinstance(spec, list) and all(isinstance(e, str) for e in spec)):
        return spec, separator
    raise ScreenTemplateError(f"ui.templates.{screen} must be a string, a list of strings, or one such line in `lines`")


def _link(url: str) -> Callable[[str], str] | None:
    url = _CONTROL.sub("", url)
    if not url:
        return None
    return lambda text: f"\x1b]8;;{url}\a{text}{_LINK_END}"


def _sync_style(glyphs: str) -> str:
    if glyphs == "git NA":
        return _DIM
    if "↓" in glyphs:
        return _RED
    if glyphs == "≡":
        return _GREEN
    return _AMBER if glyphs else ""


def _usage_value(
    value: float | None, stale: bool, unavailable: str, *, percent: bool = False, money: bool = False
) -> TemplateValue:
    if value is None:
        return TemplateValue(None, unavailable=unavailable)
    text = f"{int(value)}%" if percent else f"${value:.2f}" if money else f"{int(value)}%"
    return TemplateValue(text, stale=stale)


def _row_id(row: Row) -> str:
    if row.kind == "helper":
        return row.session_id
    if row.kind == "worktree":
        return row.path
    return row.workstream_id or row.session_id


def _disposition(row: Row, now: str) -> str:
    if row.status in ("working", "waiting", "idle"):
        return ""
    text = row.status
    if row.last_activity:
        text += f" ({row.last_activity})"
    if row.stale:
        read = f"{row.host}, read {age(row.read_at, now) or '?'} ago" if row.read_at else f"{row.host}, never read"
        text += f" [{read}]"
    return text


def _outcome(row: Row) -> str:
    """Readiness, remaining checks, teammate approval and notes; alerts have their own field."""
    if row.alerts:
        return ""
    if row.ready_to_merge:
        return "ready to merge"
    if row.waiting_on_teammate:
        return "waiting on teammate approval"
    if row.remaining:
        return "remains: " + ", ".join(row.remaining)
    return row.note


def entry_values(
    row: Row, tree: TreeState | None = None, *, rich: bool = False, now: str
) -> dict[str, TemplateValue]:
    """Items an entry can supply; any other item hides. `rich` adds the color and links a supporting screen can show."""
    texts = {
        "agent": row.agent,
        "alerts": "; ".join(alert_text(a, now) for a in row.alerts),
        "attention": tag_rules.format_tags([t for t in row.tags if t == "!"]),
        "disposition": _disposition(row, now),
        "git.sync": sync_glyphs(tree) if tree else "",
        "goal": row.goal or row.name,
        "host": row.host,
        "id": _row_id(row),
        "kind": row.glyph,
        "kind.helper": row.glyph if row.kind == "helper" else "",
        "kind.long": row.kind,
        "outcome": _outcome(row),
        "path": row.path,
        "pr": f"PR #{row.pr}" if row.pr else "",
        "project": row.project.rsplit("/", 1)[-1],
        "role": row.role,
        "status": row.status,
        "summary": row.summary,
        "tags": tag_rules.format_tags([t for t in row.tags if t != "!"]),
        "ticket": row.ticket,
    }
    values = {key: TemplateValue(text) for key, text in texts.items()}
    memory = row.memory if row.memory and row.memory != "NA" else None
    goal = texts["goal"]
    dotted_memory = f"· {memory}" if memory and goal else (memory or "")
    values.update(
        {
            "model": TemplateValue(row.model or None, unavailable="NA"),
            "effort": TemplateValue(row.effort or None, unavailable="NA"),
            "memory": TemplateValue(memory, unavailable="NA"),
            "memory.blank": TemplateValue(memory or ""),
            "memory.dot": TemplateValue(dotted_memory),
            "context": _usage_value(row.context_percent, row.quota_stale, "NA"),
            "context.bar": TemplateValue(None, unavailable="NA"),
            "cost": _usage_value(row.cost_usd, row.quota_stale, "$NA", money=True),
            "quota_5h": _usage_value(row.quota_5h_pct, row.quota_stale, "NA", percent=True),
            "quota_7d": _usage_value(row.quota_7d_pct, row.quota_stale, "NA", percent=True),
        }
    )
    if not rich:
        return values
    tags_text = texts["tags"]
    values["attention"] = TemplateValue(texts["attention"], style=_BOLD + _RED)
    values["tags"] = TemplateValue(
        tags_text, style=_ORANGE, paint=lambda text: text.replace("✓", f"{_GREEN}✓{_ORANGE}")
    )
    values["project"] = TemplateValue(texts["project"], style=_BLUE)
    values["goal"] = TemplateValue(texts["goal"], style=_GREEN)
    values["git.sync"] = TemplateValue(texts["git.sync"], style=_sync_style(texts["git.sync"]))
    if row.ticket and row.ticket_url:
        values["ticket"] = TemplateValue(row.ticket, paint=_link(row.ticket_url))
    if row.pr and row.pr_url:
        values["pr"] = TemplateValue(texts["pr"], paint=_link(row.pr_url))
    return values


def render_title(
    screen: str,
    row: Row,
    settings_ctx: SettingsContext,
    *,
    tree: TreeState | None = None,
    rich: bool = False,
    width: int | None = None,
    now: str = "",
) -> str:
    template, separator = _line_template(screen, settings_ctx, " ")
    line = render_line(
        template, entry_values(row, tree, rich=rich, now=now), separator=separator, width=width or None,
        measure=visible_width if rich else len, measure_is_monotonic=rich,
    )
    return closed_line(line) if rich and width else line


@dataclass(frozen=True)
class ListTable:
    header: str
    lines: list[str]


def _column_label(column: str) -> str:
    labels: list[str] = []
    for field in template_fields(column):
        label = field.key.split(".", 1)[0].replace("_", " ")
        if label and label not in labels:
            labels.append(label)
    if len(labels) > 1 and "attention" in labels:
        labels.remove("attention")
    return "/".join(labels) if labels else column.strip()


def render_list_table(
    rows: Sequence[Row],
    settings_ctx: SettingsContext,
    *,
    now: str,
    row_contexts: Sequence[SettingsContext | None] | None = None,
    header: bool = False,
) -> ListTable:
    """Each entry of the `list_row` template is a column; a column empty on every row is left out."""
    specs: list[tuple[list[str], str, list[str], tuple[str, ...]]] = []
    for number, row in enumerate(rows, start=1):
        ctx = settings_ctx
        if row_contexts is not None and row_contexts[number - 1] is not None:
            ctx = row_contexts[number - 1]  # type: ignore[assignment]
        template, separator = _line_template("list_row", ctx, COLUMN_GAP)
        columns = [template] if isinstance(template, str) else template
        values = {**entry_values(row, now=now), "row": TemplateValue(str(number))}
        cells = [render_line([column], values) for column in columns]
        labels = [_column_label(column) for column in columns]
        specs.append((cells, separator, labels, tuple(columns)))
    if not specs:
        return ListTable("", [])
    # Rows with the same column count and separator share widths, so mixed templates in one table
    # do not shift each other's columns or borrow another template's separator.
    widths_by_shape: dict[tuple[int, str], list[int]] = {}
    for cells, separator, _labels, _columns in specs:
        shape = (len(cells), separator)
        widths = widths_by_shape.setdefault(shape, [0] * len(cells))
        for index, cell in enumerate(cells):
            widths[index] = max(widths[index], len(cell))
    header_keys = {(len(cells), separator, columns) for cells, separator, _labels, columns in specs}
    emit_header = header and len(header_keys) == 1
    header_separator = specs[0][1]
    labels = specs[0][2]
    if emit_header:
        header_widths = widths_by_shape[(len(specs[0][0]), header_separator)]
        for index, label in enumerate(labels):
            if header_widths[index]:
                header_widths[index] = max(header_widths[index], len(label))
    lines: list[str] = []
    for cells, separator, _labels, _columns in specs:
        widths = widths_by_shape[(len(cells), separator)]
        line = separator.join(cell.ljust(width) for cell, width in zip(cells, widths, strict=True) if width).rstrip()
        lines.append(line)
    header_line = ""
    if emit_header:
        widths = widths_by_shape[(len(specs[0][0]), header_separator)]
        header_line = header_separator.join(
            label.ljust(width) for label, width in zip(labels, widths, strict=True) if width
        ).rstrip()
    return ListTable(header_line, lines)


def render_list_rows(
    rows: Sequence[Row],
    settings_ctx: SettingsContext,
    *,
    now: str = "",
    row_contexts: Sequence[SettingsContext | None] | None = None,
) -> list[str]:
    return render_list_table(rows, settings_ctx, now=now, row_contexts=row_contexts).lines
