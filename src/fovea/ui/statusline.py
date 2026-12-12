"""The rich statusline: template values from agent input and records, rendered with color."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from fovea.contracts import NamingContext, QuotaWindow, StatusInput, TicketFact, TreeSync
from fovea.settings.layers import SettingsContext
from fovea.ui import tags as tag_rules
from fovea.ui.names import surface_name
from fovea.ui.templates import STYLE_RESET, TemplateValue, render_line

SCREEN = "claude_statusline"


def _rgb(red: int, green: int, blue: int) -> str:
    return f"\x1b[38;2;{red};{green};{blue}m"


BOLD = "\x1b[1m"
DIM = _rgb(140, 140, 140)
GREEN = _rgb(55, 133, 4)
AMBER = _rgb(169, 116, 0)
RED = _rgb(200, 50, 50)
BLUE = _rgb(0, 135, 175)
ORANGE = _rgb(215, 95, 0)
PROJECT_COLORS = {
    "red": RED, "green": GREEN, "blue": BLUE, "yellow": AMBER, "orange": ORANGE,
    "magenta": _rgb(175, 0, 135), "cyan": _rgb(0, 160, 160), "purple": _rgb(120, 80, 190),
}

_LINK_END = "\x1b]8;;\a"
_ESCAPE = re.compile(r"\x1b\[[0-9;]*m|\x1b\]8;;[^\a]*\a")
_CUT_ESCAPE = re.compile(r"\x1b(\[[0-9;]*|\][^\a]*)?$")
_NAME_TAGS = re.compile(r"^(\[[^\]]*\]\s*)+")


@dataclass(frozen=True)
class StatusFacts:
    status: StatusInput
    session: Mapping[str, Any] | None = None
    workstream: Mapping[str, Any] | None = None
    workstream_unreadable: bool = False
    sync: TreeSync | None = None


def visible_width(text: str) -> int:
    return len(_ESCAPE.sub("", text))


def _styled(text: str, style: str) -> TemplateValue:
    return TemplateValue(text, style=style)


def _attention(facts: StatusFacts) -> TemplateValue:
    records = (facts.session, facts.workstream)
    flagged = any(tag_rules.open_attention(dict(r)) for r in records if r)
    return _styled("[!]" if flagged else "", BOLD + RED)


def _goal(facts: StatusFacts, settings: SettingsContext) -> str:
    if facts.workstream_unreadable:
        return "workstream unreadable"
    if facts.workstream:
        tickets = tuple(
            TicketFact(provider=str(t.get("provider", "")), id=str(t.get("id", "")))
            for t in facts.workstream.get("tickets", [])
        )
        slug = str(facts.workstream.get("slug", ""))
        return surface_name("base", NamingContext(tickets=tickets, slug=slug), settings)
    session = facts.session or {}
    named = _NAME_TAGS.sub("", facts.status.session_name)
    return str(session.get("goal") or session.get("summary") or named)


def _tags(facts: StatusFacts) -> TemplateValue:
    if facts.workstream:
        tags = tag_rules.workstream_tags(dict(facts.workstream), attention=False)
    elif facts.session:
        tags = tag_rules.session_tags(dict(facts.session), attention=False)
    else:
        tags = []
    return _styled(tag_rules.format_tags(tags).replace("✓", f"{GREEN}✓{ORANGE}"), ORANGE)


def _pr(facts: StatusFacts) -> str:
    number, url, state = facts.status.pr_number, facts.status.pr_url, facts.status.pr_review_state
    if number is None and facts.workstream:
        record = dict(facts.workstream)
        current = tag_rules.open_pr(record) or tag_rules.latest_pr(record)
        if current:
            number, url = current.get("number"), str(current.get("url", ""))
    if number is None:
        return ""
    label = " ".join(filter(None, [f"PR #{number}", state.replace("_", " ")]))
    return f"\x1b]8;;{url}\a{label}{_LINK_END}" if url else label


def _sync(sync: TreeSync | None) -> TemplateValue:
    if sync is None:
        return TemplateValue("")
    if not sync.readable:
        return _styled("git NA", DIM)
    arrows = (f"↓{sync.behind}" if sync.behind else "") + (f"↑{sync.ahead}" if sync.ahead else "")
    glyphs = ("*" if sync.dirty else "") + arrows
    if not glyphs:
        return _styled("≡", GREEN)
    return _styled(glyphs, RED if sync.behind else AMBER)


def _reviews(workstream: Mapping[str, Any] | None) -> str:
    if not workstream:
        return ""
    counts = [
        f"{review['round']} {review.get('reviewer') or review.get('source')}"
        for review in tag_rules.effective_reviews(dict(workstream))
        if review.get("round")
    ]
    return f"reviews: {', '.join(counts)}" if counts else ""


def _context_values(status: StatusInput) -> dict[str, TemplateValue]:
    used = status.context_percent
    if used is None:
        return {"context": TemplateValue(None, unavailable="ctx NA")}
    percent = int(used)
    color = RED if percent >= 90 else AMBER if percent >= 70 else GREEN
    filled = max(0, min(10, percent // 10))
    bar = f"{color}{'█' * filled}{DIM}{'░' * (10 - filled)}{STYLE_RESET}"
    tokens = "" if status.context_tokens is None else f" ({status.context_tokens / 1000:.0f}k)"
    return {"context.bar": TemplateValue(bar), "context": TemplateValue(f"{percent}%{tokens}")}


def _quota(window: QuotaWindow | None) -> TemplateValue:
    if window is None:
        return TemplateValue(None)
    percent = int(window.used_percent)
    color = RED if percent >= 95 else AMBER if percent >= 80 else DIM
    return _styled(f"{percent}%", color)


def status_values(
    facts: StatusFacts, settings: SettingsContext, *, project_color: str = ""
) -> dict[str, TemplateValue]:
    status = facts.status
    cost = None if status.cost_usd is None else f"${status.cost_usd:.2f}"
    return {
        "attention": _attention(facts),
        "project": _styled(status.project, PROJECT_COLORS.get(project_color, BLUE)),
        "goal": _styled(_goal(facts, settings), GREEN),
        "tags": _tags(facts),
        "pr": TemplateValue(_pr(facts)),
        "git.sync": _sync(facts.sync),
        "reviews.long": TemplateValue(_reviews(facts.workstream)),
        "model": TemplateValue(status.model),
        "effort": TemplateValue(status.effort),
        "cost": TemplateValue(cost, unavailable="$NA"),
        "quota_5h": _quota(status.quota_5h),
        "quota_7d": _quota(status.quota_7d),
        **_context_values(status),
    }


def _closed(line: str) -> str:
    """A width cut can land inside an escape sequence or leave a color or link open."""
    whole = _CUT_ESCAPE.sub("", line)
    open_link = whole.count("\x1b]8;;") % 2
    return whole + (_LINK_END if open_link else "") + (STYLE_RESET if "\x1b" in whole else "")


def render_statusline(
    values: Mapping[str, TemplateValue], spec: Any, *, width: int | None = None
) -> str:
    """Render a `{separator, lines}` screen template."""
    if not isinstance(spec, Mapping) or not isinstance(spec.get("lines"), list):
        raise TypeError(f"ui.templates.{SCREEN} must be a mapping with a list of lines")
    separator = f"{DIM}{spec.get('separator', ' | ')}{STYLE_RESET}"
    lines = [
        render_line(
            line, values, separator=separator, width=width,
            measure=visible_width, measure_is_monotonic=True,
        )
        for line in spec["lines"]
    ]
    if width is not None:
        lines = [_closed(line) for line in lines]
    return "\n".join(lines)
