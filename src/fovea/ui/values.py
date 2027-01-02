"""The display-template items of one entry, each with the reason it is missing when it is."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from fovea.settings.layers import SettingsContext
from fovea.ui import tags as tag_rules
from fovea.ui.row_names import workstream_key
from fovea.ui.templates import TemplateValue
from fovea.ui.view import (
    GLYPHS,
    Row,
    alert_text,
    current_github,
    disposition,
    outcome,
    row_id,
)

NOT_COLLECTED = "Fovea doesn't collect this yet"
UNCOLLECTED_ITEMS = {
    "model": "NA",
    "effort": "NA",
    "context": "NA",
    "context.bar": "NA",
    "cost": "$NA",
    "quota_5h": "NA",
    "quota_7d": "NA",
    "git.sync": "git NA",
    "last_output.clock": "NA",
    "last_output.text": "NA",
    "turn.duration": "NA",
}


@dataclass(frozen=True)
class Item:
    value: TemplateValue
    reason: str = ""


Items = dict[str, Item]


def _text(text: str, reason: str) -> Item:
    """An item that hides, with its `reason`, when it doesn't apply."""
    return Item(TemplateValue(text), "" if text else reason)


def _unreadable(reason: str, shown: str = "NA") -> Item:
    return Item(TemplateValue(None, unavailable=shown), reason)


def _uncollected() -> Items:
    return {key: _unreadable(NOT_COLLECTED, shown) for key, shown in UNCOLLECTED_ITEMS.items()}


def _pr_items(record: Mapping[str, Any], pr_entry: Mapping[str, Any] | None, now: str) -> Items:
    pr = tag_rules.latest_pr(dict(record))
    if pr is None:
        return {key: _text("", "no PR yet") for key in ("pr", "pr.number", "pr.state")}
    # The GitHub cache covers only open PRs, so a finished one is read from the record.
    if pr.get("state") in ("merged", "closed"):
        state = _text(str(pr["state"]), "")
    else:
        github, why_not = current_github(pr_entry, now)
        state = _unreadable(why_not) if github is None else _text(str(github.get("state", "")), "GitHub gave no state")
    return {"pr": _text(f"#{pr.get('number')}", ""), "pr.number": _text(str(pr.get("number")), ""), "pr.state": state}


def _review_items(record: Mapping[str, Any]) -> Items:
    reviews = tag_rules.effective_reviews(dict(record))
    group = tag_rules.review_group(dict(record))
    rounds = ", ".join(f"{r.get('round', 0)} {r.get('reviewer') or r.get('source')}" for r in reviews)
    reason = "no reviews planned or run"
    return {
        "reviews": _text(f"[{group}]" if group else "", reason),
        "reviews.long": _text(f"reviews: {rounds}" if rounds else "", reason),
    }


def _usage_items(row: Row) -> Items:
    """Reading-backed usage values; agents without a reading keep the `NA` forms from `_uncollected`."""
    stale = row.quota_stale
    out: Items = {}
    if row.model:
        out["model"] = Item(TemplateValue(row.model), "")
    if row.effort:
        out["effort"] = Item(TemplateValue(row.effort), "")
    if row.context_percent is not None:
        out["context"] = Item(TemplateValue(f"{int(row.context_percent)}%", stale=stale), "")
        out["context.bar"] = Item(TemplateValue(None, unavailable="NA"), "no bar for a stored reading")
    if row.cost_usd is not None:
        out["cost"] = Item(TemplateValue(f"${row.cost_usd:.2f}", stale=stale), "")
    if row.quota_5h_pct is not None:
        out["quota_5h"] = Item(TemplateValue(f"{int(row.quota_5h_pct)}%", stale=stale), "")
    if row.quota_7d_pct is not None:
        out["quota_7d"] = Item(TemplateValue(f"{int(row.quota_7d_pct)}%", stale=stale), "")
    return out


def _memory_item(row: Row) -> Item:
    if row.memory and row.memory != "NA":
        return Item(TemplateValue(row.memory), "")
    if row.kind == "workstream":
        return _unreadable("workstreams have no single session", "NA")
    return _unreadable("no attributable session memory sample", "NA")


def _memory_dot(row: Row) -> str:
    memory = row.memory if row.memory and row.memory != "NA" else None
    goal = row.goal or row.name
    return f"· {memory}" if memory and goal else (memory or "")


def _common_items(row: Row, now: str) -> Items:
    flagged = bool(row.alerts) or row.ready_to_merge
    helper = row.kind == "helper"
    return {
        **_uncollected(),
        **_usage_items(row),
        "memory": _memory_item(row),
        "memory.blank": _text(row.memory if row.memory and row.memory != "NA" else "", "no memory sample"),
        "memory.dot": _text(_memory_dot(row), "no memory sample"),
        "id": _text(row_id(row), "no identifier"),
        "alerts": _text("; ".join(alert_text(alert, now) for alert in row.alerts), "no open alert"),
        "outcome": _text(outcome(row), "no readiness, remaining checks, or note"),
        "disposition": _text(disposition(row, now), "shown only for ended or stale entries"),
        "kind": _text(row.glyph, ""),
        "kind.long": _text(row.kind, ""),
        "kind.helper": _text(GLYPHS["helper"] if helper else "", "shown only for helpers"),
        "attention": _text("[!]" if flagged else "", "no open alert"),
        "tags": _text(tag_rules.format_tags([t for t in row.tags if t != "!"]), "no tags"),
        "status": _text(row.status, "no status"),
        "agent": _text(row.agent, "no agent running"),
        "project": _text(row.project, "no project recorded"),
        "host": _text(row.host_display, "read from this host"),
        "path": _text(row.path, "no folder recorded"),
    }


def workstream_items(
    row: Row,
    record: Mapping[str, Any],
    settings_ctx: SettingsContext | None,
    pr_entry: Mapping[str, Any] | None,
    now: str,
) -> Items:
    return {
        **_common_items(row, now),
        **_pr_items(record, pr_entry, now),
        **_review_items(record),
        "ticket": _text(workstream_key(record, settings_ctx), "no tickets on this workstream"),
        "goal": _text(str(record.get("slug", "")), "no slug recorded"),
        "title": _text(str(record.get("title", "")), "no title recorded"),
        "summary": _text(
            str(record.get("summary", "")),
            "none set; a default comes only at creation, from a single ticket whose title fits; use `fovea summary`",
        ),
        "branch": _text(str(record.get("branch", "")), "no branch recorded"),
    }


def session_items(row: Row, session: Mapping[str, Any], now: str = "") -> Items:
    workstream_only = {
        "ticket": "tickets",
        "title": "a title",
        "branch": "a branch",
        "pr": "PRs",
        "pr.number": "PRs",
        "pr.state": "PRs",
        "reviews": "reviews",
        "reviews.long": "reviews",
    }
    return {
        **_common_items(row, now),
        **{key: _text("", f"only workstreams have {what}") for key, what in workstream_only.items()},
        "goal": _text(str(session.get("goal", "")), "no goal set for this session"),
        "summary": _text(str(session.get("summary", "")), "no summary set; use `fovea summary`"),
    }


SAMPLE_TEXT = {
    "id": "ws-4f1c2a9e70a1",
    "kind": GLYPHS["workstream"],
    "kind.long": "workstream",
    "attention": "[!]",
    "tags": "[L2✓ G1][PR]",
    "status": "waiting",
    "agent": "claude",
    "project": "acme/widget",
    "host": "laptop",
    "path": "/work/Is123-design-workflow-list",
    "ticket": "Is123",
    "goal": "design the workflow list",
    "title": "Design the workflow list",
    "summary": "Design the list that shows which work needs attention first",
    "branch": "Is123-design-workflow-list",
    "pr": "#45",
    "pr.number": "45",
    "pr.state": "open",
    "reviews": "[L2✓ G1]",
    "reviews.long": "reviews: 2 local, 1 github",
    "alerts": 'question "Proceed?" 2m',
    "outcome": "remains: checks pending",
    "disposition": "ended (waiting 2m ago)",
    "memory.dot": "· 42 MB",
}


def sample_items() -> Items:
    return {
        **_uncollected(),
        **{key: _text(text, "") for key, text in SAMPLE_TEXT.items()},
        "memory": _unreadable("sample data has no session memory", "NA"),
        "kind.helper": _text("", "shown only for helpers"),
    }
