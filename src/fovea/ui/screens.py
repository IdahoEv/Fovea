"""Triage List entries rendered through each screen's `ui.templates.<screen>` setting."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fovea.contracts import TreeState
from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import resolve
from fovea.ui import tags as tag_rules
from fovea.ui.templates import TemplateValue, render_line
from fovea.ui.view import Row, sync_glyphs

COLUMN_GAP = "  "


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


def entry_values(row: Row, tree: TreeState | None = None) -> dict[str, TemplateValue]:
    """Items an entry can supply; any other item hides."""
    texts = {
        "agent": row.agent,
        "attention": tag_rules.format_tags([t for t in row.tags if t == "!"]),
        "git.sync": sync_glyphs(tree) if tree else "",
        "goal": row.goal or row.name,
        "host": row.host,
        "kind": row.glyph,
        "kind.helper": row.glyph if row.kind == "helper" else "",
        "kind.long": row.kind,
        "pr": f"PR #{row.pr}" if row.pr else "",
        "project": row.project.rsplit("/", 1)[-1],
        "status": row.status,
        "summary": row.summary,
        "tags": tag_rules.format_tags([t for t in row.tags if t != "!"]),
        "ticket": row.ticket,
    }
    return {key: TemplateValue(text) for key, text in texts.items()}


def render_title(screen: str, row: Row, settings_ctx: SettingsContext, *, tree: TreeState | None = None) -> str:
    template, separator = _line_template(screen, settings_ctx, " ")
    return render_line(template, entry_values(row, tree), separator=separator)


def render_list_rows(rows: Sequence[Row], settings_ctx: SettingsContext) -> str:
    """Each entry of the `list_row` template is a column; a column empty on every row is left out."""
    template, separator = _line_template("list_row", settings_ctx, COLUMN_GAP)
    columns = [template] if isinstance(template, str) else template
    table = []
    for number, row in enumerate(rows, start=1):
        values = {**entry_values(row), "row": TemplateValue(str(number))}
        table.append([render_line([column], values) for column in columns])
    widths = [max(map(len, cells)) for cells in zip(*table, strict=True)]
    return "\n".join(
        separator.join(cell.ljust(width) for cell, width in zip(cells, widths, strict=True) if width).rstrip()
        for cells in table
    )
