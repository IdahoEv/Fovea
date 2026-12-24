"""The rich statusline: template values from agent input and records, rendered with color."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from fovea.contracts import NamingContext, QuotaWindow, StatusInput, TicketFact, TreeSync
from fovea.settings.layers import SettingsContext
from fovea.ui import tags as tag_rules
from fovea.ui.names import surface_name
from fovea.ui.templates import STYLE_RESET, TemplateValue, closed_line, render_line, visible_width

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
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_NAME_TAGS = re.compile(r"^(\[[^\]]*\]\s*)+")


@dataclass(frozen=True)
class StatusFacts:
    status: StatusInput
    session: Mapping[str, Any] | None = None
    workstream: Mapping[str, Any] | None = None
    workstream_unreadable: bool = False
    sync: TreeSync | None = None


def _clean(text: str) -> str:
    """Records and agent input are untrusted: their control characters would drive the terminal."""
    return " ".join(_CONTROL.sub(" ", text).split())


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
    return TemplateValue(
        tag_rules.format_tags(tags), style=ORANGE,
        paint=lambda text: text.replace("✓", f"{GREEN}✓{ORANGE}"),
    )


def _pr(facts: StatusFacts) -> TemplateValue:
    number, url, state = facts.status.pr_number, facts.status.pr_url, facts.status.pr_review_state
    if number is None and facts.workstream:
        record = dict(facts.workstream)
        current = tag_rules.open_pr(record) or tag_rules.latest_pr(record)
        if current:
            number, url = current.get("number"), str(current.get("url", ""))
    if number is None:
        return TemplateValue("")
    label = " ".join(filter(None, [f"PR #{number}", state.replace("_", " ")]))
    url = _CONTROL.sub("", url)
    if not url:
        return TemplateValue(label)
    return TemplateValue(label, paint=lambda text: f"\x1b]8;;{url}\a{text}{_LINK_END}")


def _sync(sync: TreeSync | None) -> TemplateValue:
    if sync is None:
        return TemplateValue("")
    if not sync.readable:
        return _styled("git NA", DIM)
    arrows = (f"↓{sync.behind}" if sync.behind else "") + (f"↑{sync.ahead}" if sync.ahead else "")
    glyphs = ("*" if sync.dirty else "") + arrows
    if not glyphs:
        return _styled("≡", GREEN) if sync.tracked else TemplateValue("")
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
    bar = TemplateValue(
        "█" * filled + "░" * (10 - filled), style=color,
        paint=lambda text: text.replace("░", f"{DIM}░", 1),
    )
    tokens = "" if status.context_tokens is None else f" ({status.context_tokens / 1000:.0f}k)"
    return {"context.bar": bar, "context": TemplateValue(f"{percent}%{tokens}")}


def _quota(window: QuotaWindow | None) -> TemplateValue:
    if window is None:
        return TemplateValue(None)
    percent = int(window.used_percent)
    color = RED if percent >= 95 else AMBER if percent >= 80 else DIM
    return _styled(f"{percent}%", color)


def _clock(at: float | None) -> TemplateValue:
    try:
        return TemplateValue("" if at is None else datetime.fromtimestamp(at).strftime("%H:%M"))
    except (OverflowError, OSError, ValueError, TypeError):
        return TemplateValue("")


def _duration(seconds: float | None) -> TemplateValue:
    if seconds is None or seconds < 0:
        return TemplateValue("")
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return TemplateValue(f"{hours}h{minutes:02d}m")
    return TemplateValue(f"{minutes}m{secs:02d}s" if minutes else f"{secs}s")


def status_values(
    facts: StatusFacts, settings: SettingsContext, *, project_color: str = ""
) -> dict[str, TemplateValue]:
    status = facts.status
    cost = None if status.cost_usd is None else f"${status.cost_usd:.2f}"
    values = {
        "attention": _attention(facts),
        "project": _styled(status.project, PROJECT_COLORS.get(project_color, BLUE)),
        "goal": _styled(_goal(facts, settings), GREEN),
        "tags": _tags(facts),
        "pr": _pr(facts),
        "git.sync": _sync(facts.sync),
        "reviews.long": TemplateValue(_reviews(facts.workstream)),
        "model": TemplateValue(status.model),
        "effort": TemplateValue(status.effort),
        "cost": TemplateValue(cost, unavailable="$NA"),
        "quota_5h": _quota(status.quota_5h),
        "quota_7d": _quota(status.quota_7d),
        "last_output.clock": _clock(status.last_output_at),
        "turn.duration": _duration(status.turn_seconds),
        **_context_values(status),
    }
    return {
        key: value if value.text is None else replace(value, text=_clean(value.text))
        for key, value in values.items()
    }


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
        lines = [closed_line(line) for line in lines]
    return "\n".join(lines)
