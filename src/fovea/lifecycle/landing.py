"""Merge proof for a finishing or pruned branch: the verdict ladder over facts the commands collect."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from fovea.contracts import PrFacts

READY = "ready"
STOP_VERDICTS = ("no-pr", "not-merged", "local-commits", "not-on-base")
HANDOFF_VERDICTS = ("squash-merged", "unknown")

# What each non-ready verdict means for the person finishing, in the words the refusal prints.
REASONS = {
    "no-pr": "no pull request exists for this branch; nothing has landed",
    "not-merged": "the pull request has not merged (or another PR for this branch is still open); unmerged work",
    "local-commits": "unpushed local commits the PR never contained",
    "not-on-base": "the PR is merged but its merge commit is not on the base; the base was rewritten or the merge reverted",
    "squash-merged": "the PR says merged but the landing could not be proven (merge commit or base ref unavailable)",
    "unknown": "GitHub or the base branch could not be read, so the merge is unproven",
}


@dataclass(frozen=True)
class Facts:
    branch: str = ""
    head: str = ""
    pr: PrFacts | None = None
    pr_lookup_failed: bool = False
    pr_open_other: tuple[int, ...] = ()
    base: str = ""
    base_source: str = "default"
    base_fetch: str = "skipped"
    shallow: bool = False
    merged: str = "unknown"
    merge_commit_landed: str = "unknown"
    head_matches: str = "unknown"
    local_commits_in_base: str = ""


def choose_pr(prs: Sequence[PrFacts]) -> PrFacts | None:
    """A merged PR outranks a newer one that was not: the merge facts and the base must come from the same PR,
    or an open PR against a throwaway base could supply the base for work that never reached the real one."""
    merged = sorted((p for p in prs if p.state == "merged"), key=lambda p: p.number)
    if merged:
        return merged[-1]
    rest = sorted(prs, key=lambda p: p.number)
    return rest[-1] if rest else None


def open_other(prs: Sequence[PrFacts], chosen: PrFacts | None) -> tuple[int, ...]:
    """Open PRs besides the chosen one: an undelivered destination for the branch."""
    return tuple(p.number for p in prs if p.state == "open" and (chosen is None or p.number != chosen.number))


def verdict(f: Facts) -> str:
    if not f.head:
        return "unknown"
    if f.pr is None:
        return "unknown" if f.pr_lookup_failed else "no-pr"
    if f.merged == "unknown":
        return "unknown"
    if f.pr.state != "merged":
        return "not-merged"
    # Behind is a stale checkout with nothing to lose; ahead or diverged is work the PR never held, safe
    # only when provably on a fresh, non-shallow base.
    if f.head_matches in ("ahead", "diverged") and not (
        f.local_commits_in_base == "yes" and f.base_fetch == "ok" and not f.shallow
    ):
        return "local-commits"
    if f.head_matches == "unknown":
        return "unknown"
    if f.pr_open_other:
        return "not-merged"
    if f.merged == "yes" or (f.merged == "no" and f.merge_commit_landed == "yes"):
        # Both positive proofs read origin/<base>, which is only current when this run's fetch succeeded.
        return READY if f.base_fetch == "ok" else "unknown"
    if (
        f.merged == "no"
        and f.merge_commit_landed == "no"
        and f.base_fetch == "ok"
        and not f.shallow
        and f.base_source != "default_pr_base_gone"
    ):
        return "not-on-base"
    return "squash-merged" if f.merged == "no" else "unknown"


def claims_ticket(pr_body: str, ticket_id: str) -> bool:
    """Whether the PR body closes the ticket, so finishing may close it without taking an unfinished one."""
    return bool(re.search(rf"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#{re.escape(ticket_id)}\b", pr_body))
