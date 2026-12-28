"""Aggregate `project_review.run` and `project_review.finding` events by lens."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

SEVERITIES = ("P0", "P1", "P2", "P3")
STATUSES = ("NEW", "KNOWN", "ALREADY TICKETED")
OUTCOMES = ("completed", "skipped", "aborted")


def _matches(event: dict[str, Any], *, repo: str, since: str) -> bool:
    if repo and event.get("repo") != repo:
        return False
    if since and str(event.get("time") or "")[:10] < since:
        return False
    return True


def summarize(
    run_events: Sequence[dict[str, Any]],
    finding_events: Sequence[dict[str, Any]],
    *,
    repo: str = "",
    since: str = "",
) -> dict[str, Any]:
    """Summarize project review telemetry grouped by lens.

    `findings_total` counts lens-attributed finding events from completed runs
    (a cross-lens finding counts once per contributing lens).
    """
    runs = [e for e in run_events if _matches(e, repo=repo, since=since)]
    outcome_counts = {outcome: 0 for outcome in OUTCOMES}
    lens_runs: dict[str, int] = {}
    completed_run_ids: set[str] = set()
    for run in runs:
        outcome = str(run.get("outcome") or "")
        if outcome in outcome_counts:
            outcome_counts[outcome] += 1
        if outcome == "completed":
            run_id = run.get("run_id")
            if isinstance(run_id, str) and run_id:
                completed_run_ids.add(run_id)
            seen_lenses = dict.fromkeys(
                lens for lens in (run.get("lenses_run") or []) if isinstance(lens, str) and lens
            )
            for lens in seen_lenses:
                lens_runs[lens] = lens_runs.get(lens, 0) + 1

    findings = [
        e
        for e in finding_events
        if _matches(e, repo=repo, since=since) and e.get("run_id") in completed_run_ids
    ]

    lens_data: dict[str, dict[str, Any]] = {}

    def _entry(name: str) -> dict[str, Any]:
        if name not in lens_data:
            lens_data[name] = {
                "lens": name,
                "runs": lens_runs.get(name, 0),
                "findings": 0,
                "per_run": None,
                "severity": {sev: 0 for sev in SEVERITIES},
                "status": {st: 0 for st in STATUSES},
            }
        return lens_data[name]

    for name in lens_runs:
        _entry(name)

    for finding in findings:
        name = str(finding.get("lens") or "")
        if not name:
            continue
        row = _entry(name)
        row["findings"] += 1
        sev = str(finding.get("severity") or "")
        if sev in row["severity"]:
            row["severity"][sev] += 1
        st = str(finding.get("status") or "")
        if st in row["status"]:
            row["status"][st] += 1

    for row in lens_data.values():
        if row["runs"]:
            row["per_run"] = round(row["findings"] / row["runs"], 2)

    lenses = sorted(lens_data.values(), key=lambda r: (-int(r["findings"]), str(r["lens"])))
    return {
        "runs": {"total": len(runs), **outcome_counts},
        "findings_total": sum(int(r["findings"]) for r in lenses),
        "lenses": lenses,
    }


def format_table(report: dict[str, Any]) -> str:
    """Render a project review telemetry summary as a concise Markdown table."""
    runs = report["runs"]
    header = (
        f"Runs: {runs['total']} "
        f"(completed: {runs['completed']}, skipped: {runs['skipped']}, aborted: {runs['aborted']})"
    )
    lenses = report["lenses"]
    if not lenses:
        return f"{header}\n\nNo lens data recorded."
    lines = [
        header,
        "",
        "| lens | runs | findings | /run | P0 | P1 | P2 | P3 | NEW | KNOWN | ALREADY TICKETED |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in lenses:
        per_run = "-" if row["per_run"] is None else f"{row['per_run']:.2f}"
        sev = row["severity"]
        st = row["status"]
        lines.append(
            f"| {row['lens']} | {row['runs']} | {row['findings']} | {per_run}"
            f" | {sev['P0']} | {sev['P1']} | {sev['P2']} | {sev['P3']}"
            f" | {st['NEW']} | {st['KNOWN']} | {st['ALREADY TICKETED']} |"
        )
    return "\n".join(lines)
