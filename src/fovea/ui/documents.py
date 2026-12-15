"""Generated documents: the `/start` kickoff and the PR body."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from fovea.contracts import TicketFact

STOPWORDS = frozenset(
    {"a", "an", "the", "and", "or", "of", "to", "for", "in", "on", "with", "by", "from", "into", "as", "at",
     "is", "be", "it", "this", "that", "update", "misc"}
)
MAX_SLUG_WORDS = 5
_SLUG_LINE_RE = re.compile(r"^\s*Fovea Workstream Slug:\s*(.*?)\s*$")
_SUGGESTED_SLUG_RE = re.compile(r"^[a-z0-9]{1,30}(?: [a-z0-9]{1,30}){1,4}$")
_TICKET_KEY_RE = re.compile(r"^[a-z]{1,4}\d+$")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def slug_from_title(title: str) -> str:
    """2–5 lowercase words distilled from a ticket title (ticket prefixes like `F3:` dropped)."""
    text = re.sub(r"^[A-Za-z]{0,4}\d+[:.)\]-]\s*", "", title.strip())
    words = [w[:30] for w in re.split(r"[^a-z0-9]+", text.lower()) if w and w not in STOPWORDS]
    return " ".join(words[:MAX_SLUG_WORDS])


def _indent_columns(line: str) -> int:
    col = 0
    for ch in line:
        if ch == " ":
            col += 1
        elif ch == "\t":
            col += 4 - col % 4
        else:
            break
    return col


def slug_from_body(body: str) -> str:
    """Suggested slug from the first plain-text `Fovea Workstream Slug:` line, or '' when absent or malformed."""
    fence = ""
    for line in body.splitlines():
        if fence:
            close = _FENCE_OPEN_RE.match(line)
            if (
                close is not None
                and close.group(1)[0] == fence[0]
                and len(close.group(1)) >= len(fence)
                and not close.group(2).strip()
            ):
                fence = ""
            continue
        opening = _FENCE_OPEN_RE.match(line)
        if opening is not None and not (opening.group(1)[0] == "`" and "`" in opening.group(2)):
            fence = opening.group(1)
            continue
        if _indent_columns(line) >= 4:
            continue
        match = _SLUG_LINE_RE.match(line)
        if match is None:
            continue
        slug = match.group(1)
        if not _SUGGESTED_SLUG_RE.fullmatch(slug):
            return ""
        if any(
            word in STOPWORDS or word.isdigit() or _TICKET_KEY_RE.fullmatch(word)
            for word in slug.split()
        ):
            return ""
        return slug
    return ""


@dataclass(frozen=True)
class KickoffTemplates:
    session: str
    sequence: str
    chain: str = ""
    design_gate: str = ""
    unattended: str = ""


def _ticket_sections(tickets: Sequence[TicketFact]) -> str:
    parts: list[str] = []
    for ticket in tickets:
        body = ticket.body.strip() or "(no description)"
        section = f"## {ticket.id} — {ticket.title or 'untitled'}\n\n{body}\n"
        if ticket.url:
            section += f"\n<{ticket.url}>\n"
        parts.append(section)
    return "\n".join(parts)


def render_kickoff(
    templates: KickoffTemplates,
    *,
    ref: str,
    branch: str,
    tickets: Sequence[TicketFact],
    design_gate: str = "",
    unattended: bool = False,
) -> str:
    chain = len(tickets) > 1
    ids = ", ".join(t.id for t in tickets)
    chain_line = f"This session is a chain of {len(tickets)} tickets, in order: {ids}.\n" if chain else ""
    text = templates.session.format(ref=ref, branch=branch, chain_line=chain_line, tickets=_ticket_sections(tickets))
    if chain and templates.chain:
        text = text.rstrip("\n") + "\n" + templates.chain.format(chain=ids)
    text = text.rstrip("\n") + "\n" + templates.sequence
    if design_gate and templates.design_gate:
        text = text.rstrip("\n") + "\n" + templates.design_gate.format(criteria=design_gate)
    if unattended and templates.unattended:
        text = text.rstrip("\n") + "\n" + templates.unattended
    return text.rstrip("\n") + "\n"


@dataclass(frozen=True)
class ReviewLine:
    source: str
    rounds: int
    fixed: int | None = None
    dismissed: int | None = None
    deferred: int | None = None
    status: str = ""


@dataclass(frozen=True)
class PrBodyInputs:
    tickets: Sequence[Mapping[str, Any]]
    summary: Sequence[str] = ()
    judgment: Sequence[str] = ()
    reviews: Sequence[ReviewLine] = ()
    source_line: str = ""
    disclosure: str = ""
    draft_note: str = ""
    extra: Sequence[str] = field(default_factory=tuple)


def closing_line(ticket: Mapping[str, Any]) -> str:
    provider = str(ticket.get("provider", ""))
    ident = str(ticket.get("id", ""))
    if provider in ("github", "github-mcp"):
        return f"Closes #{ident}"
    if provider == "shortcut":
        return f"[sc-{ident}]"
    return f"Ticket: {provider} {ident}"


def review_lines_from(
    reviews: Sequence[Mapping[str, Any]],
    report: Mapping[str, Any] | None,
    summaries: Sequence[Mapping[str, Any]] = (),
) -> list[ReviewLine]:
    """Local totals from `review-report.json` (else the latest `review.state` summary), rounds from the record."""
    lines: list[ReviewLine] = []
    latest_summary: dict[str, Mapping[str, Any]] = {}
    for event in summaries:
        latest_summary[str(event.get("source", ""))] = event
    by_source: dict[str, list[Mapping[str, Any]]] = {}
    for review in reviews:
        by_source.setdefault(str(review.get("source", "")), []).append(review)
    for source in sorted(set(by_source) | set(latest_summary) | ({"local"} if report else set())):
        entries = by_source.get(source, [])
        rounds = max((int(e.get("round", 0) or 0) for e in entries), default=0)
        statuses = {str(e.get("status", "")) for e in entries}
        status = "accepted" if statuses == {"accepted"} else ("running" if "running" in statuses else "")
        counts: Mapping[str, Any] = latest_summary.get(source, {})
        if source == "local" and report:
            counts = report
            rounds = max(rounds, int(report.get("rounds", 0) or 0))
        lines.append(
            ReviewLine(
                source=source,
                rounds=rounds,
                fixed=counts.get("fixed"),
                dismissed=counts.get("dismissed"),
                deferred=counts.get("deferred"),
                status=status,
            )
        )
    return lines


def _review_text(line: ReviewLine) -> str:
    parts = [f"{line.rounds} round{'s' if line.rounds != 1 else ''}"]
    counts = [(n, v) for n, v in (("fixed", line.fixed), ("dismissed", line.dismissed), ("deferred", line.deferred))
              if v is not None]
    if counts:
        parts.append(", ".join(f"{v} {n}" for n, v in counts))
    if line.status:
        parts.append(line.status)
    return f"- {line.source}: " + "; ".join(parts)


def render_pr_body(inputs: PrBodyInputs) -> str:
    out: list[str] = []
    if inputs.draft_note:
        out += [inputs.draft_note, ""]
    out += ["## Summary", ""]
    summary = list(inputs.summary) or [
        f"- {t.get('title') or t.get('id')}" for t in inputs.tickets if isinstance(t, Mapping)
    ] or ["- (no summary)"]
    out += [s if s.startswith("- ") else f"- {s}" for s in summary]
    out += ["", "## Needs your judgment", ""]
    judgment = list(inputs.judgment) or ["none"]
    out += [j if j.startswith("- ") or j == "none" else f"- {j}" for j in judgment]
    if inputs.reviews:
        out += ["", "## Review", ""]
        out += [_review_text(line) for line in inputs.reviews]
    out += list(inputs.extra)
    closing = [closing_line(t) for t in inputs.tickets]
    if closing:
        out += ["", *closing]
    footer = [line for line in (inputs.source_line, inputs.disclosure) if line]
    if footer:
        out += ["", "---", *footer]
    return "\n".join(out).rstrip("\n") + "\n"
