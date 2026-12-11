"""Read v0 and legacy `.workstream.json` / `<git-dir>/chain` records and convert legacy to v0."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fovea.record.schema import SCHEMA_VERSION

_REVIEW_TAG_RE = re.compile(r"^([LGH])(?:(\d+)(✓)?|(-)|(✓))$")
_TAG_SOURCES = {"L": "local", "G": "github", "H": "human"}
_COUNT_SOURCES = {"local": "local", "remote": "github"}
_SOURCE_LETTERS = {"local": "L", "github": "G", "human": "H"}
_PROVIDER_BRIEF = {"github": "Is", "shortcut": "sc-"}
_BRANCH_KEY_RE = re.compile(r"^(?:Is|sc-)?[0-9]+(?:\+[0-9]+)*-")


def is_legacy(data: dict[str, Any]) -> bool:
    return "schema_version" not in data


def provider_from_branch(branch: str) -> str:
    if re.search(r"(?:^|/)sc-[0-9]+(?:\+[0-9]+)*(?:-|/|$)", branch) or re.search(r"sc-[0-9]+", branch):
        return "shortcut"
    return "github"


def slug_from_branch(branch: str) -> str:
    stem = _BRANCH_KEY_RE.sub("", branch.rsplit("/", 1)[-1])
    return " ".join(part for part in re.split(r"[-_\s]+", stem.lower()) if part)


def load_chain(gitdir: Path, branch: str) -> dict[str, Any] | None:
    """Read a pre-record `<git-dir>/chain` file (one ticket ID per line) as a legacy record."""
    chain = gitdir / "chain"
    try:
        text = chain.read_text(encoding="utf-8")
    except OSError:
        return None
    ids = [line.strip() for line in text.splitlines() if line.strip()]
    if not ids:
        return None
    return {
        "version": 1,
        "kind": "ticket",
        "tickets": [{"id": tid, "url": ""} for tid in ids],
        "ticket_provider": provider_from_branch(branch),
        "tags": [],
    }


def _parse_review_tag(tag: str) -> tuple[str, int, str] | None:
    m = _REVIEW_TAG_RE.match(tag.strip())
    if not m:
        return None
    letter, num, ok_after, dash, ok_bare = m.groups()
    source = _TAG_SOURCES[letter]
    if dash:
        return source, 0, "planned"
    return source, int(num or 0), "accepted" if (ok_after or ok_bare) else "running"


def _int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _convert_reviews(tags: list[str], legacy_reviews: Any, now: str) -> list[dict[str, Any]]:
    entries: dict[str, dict[str, Any]] = {}
    for tag in tags:
        parsed = _parse_review_tag(tag)
        if parsed is None:
            continue
        source, rnd, status = parsed
        entries[source] = {"source": source, "status": status, "round": rnd, "updated_at": now}

    counts = legacy_reviews if isinstance(legacy_reviews, dict) else {}
    for legacy_key, source in _COUNT_SOURCES.items():
        count = _int(counts.get(legacy_key))
        running = bool(counts.get(f"{legacy_key}_running"))
        entry = entries.get(source)
        if entry is not None:
            entry["round"] = max(entry["round"], count)
        elif count > 0 or running:
            entry = {"source": source, "status": "planned", "round": count, "updated_at": now}
            entries[source] = entry
        if running and entry is not None:
            entry["status"] = "running"
    order = ("local", "github", "human")
    return [entries[s] for s in order if s in entries]


def _convert_pr(pr: Any, merged_tag: bool, now: str) -> list[dict[str, Any]]:
    if not isinstance(pr, dict) or not pr.get("number"):
        return []
    try:
        number = int(pr["number"])
    except (TypeError, ValueError):
        return []
    state = pr.get("state")
    if state not in ("open", "merged", "closed"):
        state = "merged" if merged_tag else "open"
    entry: dict[str, Any] = {"number": number, "state": state}
    for key in ("url", "title"):
        if isinstance(pr.get(key), str) and pr[key]:
            entry[key] = pr[key]
    if state == "merged":
        entry["merged_at"] = pr["merged_at"] if isinstance(pr.get("merged_at"), str) else now
    if isinstance(pr.get("head"), str) and pr["head"]:
        entry["head"] = pr["head"]
        if pr.get("head_source") in ("push", "remote"):
            entry["head_source"] = pr["head_source"]
    return [entry]


def convert_legacy(data: dict[str, Any], *, branch: str, now: str, new_id: str) -> dict[str, Any]:
    """Convert a legacy record per the workstream-schema.md migration table."""
    tags = [str(t).strip() for t in (data.get("tags") or []) if str(t).strip()]
    provider = str(data.get("ticket_provider") or "") or provider_from_branch(branch)
    tickets: list[dict[str, Any]] = []
    for raw in data.get("tickets") or []:
        if not isinstance(raw, dict) or not raw.get("id"):
            continue
        ticket: dict[str, Any] = {"provider": provider, "id": str(raw["id"])}
        if raw.get("url"):
            ticket["url"] = str(raw["url"])
        tickets.append(ticket)

    reviews = _convert_reviews(tags, data.get("reviews"), now)
    merged_tag = any(t in ("MERGED", "DONE") for t in tags)
    started = any(r["status"] != "planned" or r["round"] > 0 for r in reviews)
    if started or merged_tag:
        stage = "review"
    elif "PLAN" in tags:
        stage = "plan"
    else:
        stage = "wip"

    slug = (
        str(data.get("desc") or "").strip().lower()
        or slug_from_branch(branch)
        or branch.lower()
        or "-".join(t["id"] for t in tickets)
        or "workstream"
    )
    record: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "id": new_id,
        "slug": slug,
        "tickets": tickets,
        "branch": branch,
        "prs": _convert_pr(data.get("pr"), merged_tag, now),
        "stage": stage,
        "stage_updated_at": now,
        "reviews": reviews,
        "attention": [],
        "updated_at": now,
    }
    if isinstance(data.get("type"), str) and data["type"]:
        record["type"] = data["type"]
    return record


_STAGE_ORDER = ("plan", "wip", "review")
_STATUS_ORDER = ("planned", "running", "accepted")


def _review_progress(review: dict[str, Any]) -> tuple[int, int]:
    status = review.get("status")
    return _int(review.get("round")), _STATUS_ORDER.index(status) if status in _STATUS_ORDER else -1


def _merge_reviews(kept: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Legacy progress is per source, so it advances every reviewer of that source still behind it."""
    merged = [dict(r) for r in kept if isinstance(r, dict)]
    for review in incoming:
        same_source = [r for r in merged if str(r.get("source")) == str(review["source"])]
        if not same_source:
            merged.append(dict(review))
        for current in same_source:
            if _review_progress(review) > _review_progress(current):
                reviewer = current.get("reviewer")
                current.clear()
                current.update(review)
                if reviewer:
                    current["reviewer"] = reviewer
    return merged


def _merge_prs(kept: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged = [dict(p) for p in kept if isinstance(p, dict)]
    for pr in incoming:
        match = next((p for p in merged if p.get("number") == pr["number"]), None)
        if match is None:
            merged.append(pr)
        else:
            match.update(pr)
    return merged


def recover_clobbered(converted: dict[str, Any], last_good: dict[str, Any]) -> dict[str, Any]:
    """Lay a converted legacy rewrite of a v0 record over Fovea's last write of it.

    The dotfiles writer rewrites v0 records in legacy shape, dropping id, title and reviews[];
    only its review, PR and stage changes are taken.
    """
    record = dict(last_good)
    record["reviews"] = _merge_reviews(list(last_good.get("reviews") or []), converted["reviews"])
    record["prs"] = _merge_prs(list(last_good.get("prs") or []), converted["prs"])
    if not record.get("tickets"):
        record["tickets"] = converted["tickets"]
    stage = last_good.get("stage")
    if stage in _STAGE_ORDER and _STAGE_ORDER.index(converted["stage"]) > _STAGE_ORDER.index(stage):
        record["stage"] = converted["stage"]
        record["stage_updated_at"] = converted["stage_updated_at"]
    return record


def legacy_reader_view(record: dict[str, Any]) -> dict[str, Any]:
    """Project a v0 record onto the fields the dotfiles readers query from legacy records.

    `workstream.py`/`repo_facts.py`/`repo-facts.sh` read `ticket_provider` and `tickets`,
    `open-pr.sh` reads `ticket_provider` and `desc`, `github-review-state.sh` reads `pr.head`.
    """
    tickets = [t for t in record.get("tickets", []) if isinstance(t, dict)]
    provider = str(tickets[0].get("provider", "")) if tickets else ""
    prs = [p for p in record.get("prs", []) if isinstance(p, dict)]
    latest = prs[-1] if prs else None
    pr_view: dict[str, Any] | None = None
    if latest is not None:
        pr_view = {k: latest[k] for k in ("number", "url", "state", "head", "head_source") if k in latest}
    ids = [str(t.get("id", "")) for t in tickets]
    key = f"{_PROVIDER_BRIEF.get(provider, '')}{'+'.join(ids)}" if ids else str(record.get("slug", ""))
    tags: list[str] = []
    stage = record.get("stage")
    if stage in ("plan", "wip"):
        tags.append(stage.upper())
    elif stage == "review":
        for review in record.get("reviews", []):
            letter = _SOURCE_LETTERS.get(str(review.get("source")), "")
            if not letter:
                continue
            status = review.get("status")
            if status == "planned":
                tags.append(f"{letter}-")
            else:
                rnd = review.get("round") or ""
                tags.append(f"{letter}{rnd}{'✓' if status == 'accepted' else ''}")
    if latest is not None and latest.get("state") == "open":
        tags.append("PR")
    return {
        "ticket_provider": provider,
        "tickets": [{"id": str(t.get("id", "")), "url": str(t.get("url", ""))} for t in tickets],
        "key": key,
        "desc": str(record.get("slug", "")),
        "type": str(record.get("type", "")),
        "tags": tags,
        "pr": pr_view,
    }
