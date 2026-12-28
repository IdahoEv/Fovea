"""Post-merge commit check evaluation for `fovea finish`."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from fovea.contracts import CommitCheck

PASSING = "passing"
FAILED = "pipeline_failed"
PENDING = "pipeline_pending"

DEFAULT_TIMEOUT_SECONDS = 1200
DEFAULT_INTERVAL_SECONDS = 60


@dataclass(frozen=True)
class PipelineVerdict:
    status: str
    failing: tuple[CommitCheck, ...] = ()
    pending: tuple[CommitCheck, ...] = ()


def evaluate(checks: Sequence[CommitCheck]) -> PipelineVerdict:
    """Evaluate a commit's checks. No checks configured counts as passing; any failure outranks pending."""
    if not checks:
        return PipelineVerdict(status=PASSING)
    failing = tuple(c for c in checks if c.status == "failing")
    pending = tuple(c for c in checks if c.status in ("pending", "unknown"))
    if failing:
        return PipelineVerdict(status=FAILED, failing=failing, pending=pending)
    if pending:
        return PipelineVerdict(status=PENDING, pending=pending)
    return PipelineVerdict(status=PASSING)


def _format_check(check: CommitCheck) -> str:
    return f"{check.name} ({check.url})" if check.url else check.name


def format_detail(verdict: PipelineVerdict) -> str:
    if verdict.status == FAILED:
        return ", ".join(_format_check(c) for c in verdict.failing)
    if verdict.status == PENDING:
        names = ", ".join(_format_check(c) for c in verdict.pending)
        return f"still pending: {names}"
    return ""
