"""Read-only display tags generated from records: [!], PLAN/WIP, review group, PR, DONE, TALK/ITERATE/WALK."""

from __future__ import annotations

from typing import Any

SOURCE_LETTERS = {"local": "L", "github": "G", "human": "H"}
SOURCE_ORDER = ("local", "github", "human")
PURPOSE_TAGS = {"talk": "TALK", "iterate": "ITERATE", "walkthrough": "WALK"}


def open_attention(record: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not record:
        return []
    return [e for e in record.get("attention", []) if isinstance(e, dict) and not e.get("cleared_at")]


def prs(record: dict[str, Any]) -> list[dict[str, Any]]:
    return [p for p in record.get("prs", []) if isinstance(p, dict)]


def latest_pr(record: dict[str, Any]) -> dict[str, Any] | None:
    items = prs(record)
    return items[-1] if items else None


def open_pr(record: dict[str, Any]) -> dict[str, Any] | None:
    return next((p for p in reversed(prs(record)) if p.get("state") == "open"), None)


def latest_merged_at(record: dict[str, Any]) -> str:
    times = [str(p["merged_at"]) for p in prs(record) if p.get("state") == "merged" and p.get("merged_at")]
    return max(times) if times else ""


def effective_reviews(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Reviews as displays count them: an acceptance not later than the latest merge counts as planned."""
    merged = latest_merged_at(record)
    out: list[dict[str, Any]] = []
    for review in record.get("reviews", []):
        if not isinstance(review, dict):
            continue
        entry = dict(review)
        if merged and entry.get("status") == "accepted" and str(entry.get("updated_at", "")) <= merged:
            entry["status"] = "planned"
        out.append(entry)
    return out


def is_done(record: dict[str, Any]) -> bool:
    """Awaiting cleanup: no PR open, the latest PR merged, and no stage or review write after the merge."""
    if record.get("stage") == "done":
        return True
    latest = latest_pr(record)
    if latest is None or latest.get("state") != "merged" or open_pr(record) is not None:
        return False
    merged_at = str(latest.get("merged_at", ""))
    if not merged_at or str(record.get("stage_updated_at", "")) > merged_at:
        return False
    return all(str(r.get("updated_at", "")) <= merged_at for r in record.get("reviews", []) if isinstance(r, dict))


def review_group(record: dict[str, Any]) -> str:
    """One tag per source: highest round; ✓ if all accepted, - if all planned, else in progress."""
    by_source: dict[str, list[dict[str, Any]]] = {}
    for review in effective_reviews(record):
        by_source.setdefault(str(review.get("source", "")), []).append(review)
    ordered = [s for s in SOURCE_ORDER if s in by_source] + sorted(s for s in by_source if s not in SOURCE_ORDER)
    parts: list[str] = []
    for source in ordered:
        entries = by_source[source]
        letter = SOURCE_LETTERS.get(source, source[:1].upper() or "?")
        statuses = {e.get("status") for e in entries}
        top = max(int(e.get("round", 0) or 0) for e in entries)
        if statuses == {"planned"}:
            parts.append(f"{letter}-")
        elif statuses == {"accepted"}:
            parts.append(f"{letter}{top or ''}✓")
        else:
            parts.append(f"{letter}{top or ''}")
    return " ".join(parts)


def workstream_tags(record: dict[str, Any], *, attention: bool, ready_to_merge: bool = False) -> list[str]:
    tags: list[str] = []
    if attention or ready_to_merge:
        tags.append("!")
    if is_done(record):
        tags.append("DONE")
        return tags
    stage = record.get("stage")
    if stage in ("plan", "wip"):
        tags.append(str(stage).upper())
    elif stage == "review":
        tags.append(review_group(record) or "REVIEW")
    if open_pr(record) is not None:
        tags.append("PR")
    return tags


def session_tags(session: dict[str, Any], *, attention: bool | None = None) -> list[str]:
    tags: list[str] = []
    flagged = bool(open_attention(session)) if attention is None else attention
    if flagged:
        tags.append("!")
    purpose_tag = PURPOSE_TAGS.get(str(session.get("purpose", "")))
    if purpose_tag:
        tags.append(purpose_tag)
    return tags


def format_tags(tags: list[str]) -> str:
    return "".join(f"[{t}]" for t in tags)
