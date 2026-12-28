"""`fovea project-review-record` and `fovea project-review-report`."""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import date
from pathlib import Path
from typing import Any

from fovea.commands import runtime
from fovea.commands.project_review import finding_key, parse_findings_json
from fovea.settings.resolve import resolve_all
from fovea.telemetry import project_review as pr_telemetry
from fovea.telemetry import query as telemetry_query
from fovea.telemetry.events import TelemetryError, clean_context, clean_event_fields


def _read_findings(source: str) -> dict[str, Any]:
    raw = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    return parse_findings_json(raw, source)


def _clean_lens_list(values: list[str]) -> list[str]:
    return list(dict.fromkeys(item.strip() for item in values if item.strip()))


def _finding_lenses(finding: dict[str, Any]) -> list[str]:
    raw = finding.get("lenses")
    if isinstance(raw, list):
        names = [str(item).strip() for item in raw if isinstance(item, str) and item.strip()]
        if names:
            return list(dict.fromkeys(names))
    single = str(finding.get("lens") or "").strip()
    return [single] if single else []


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    record = subparsers.add_parser(
        "project-review-record",
        help="Record telemetry for one /project-review run and its lens findings",
    )
    record.add_argument("findings", nargs="?", default="", help="Findings JSON file (or '-' for stdin)")
    record.add_argument("--outcome", choices=("completed", "skipped", "aborted"), default="completed")
    record.add_argument("--run-id", default="")
    record.add_argument("--repo", default="")
    record.add_argument("--branch", default="")
    record.add_argument("--sha", default="")
    record.add_argument("--window", type=int, default=None)
    record.add_argument("--tracker-status", choices=("ok", "unavailable", "error", "skipped"), default="")
    record.add_argument("--lens-run", action="append", default=[], dest="lenses_run")
    record.add_argument("--lens-skipped", action="append", default=[], dest="lenses_skipped")
    record.add_argument("--session", default="")
    record.add_argument("--dir", default=".")

    report = subparsers.add_parser(
        "project-review-report",
        help="Report /project-review telemetry grouped by lens",
    )
    report.add_argument("--repo", default="")
    report.add_argument("--since", default="", help="Only include events on or after YYYY-MM-DD")
    report.add_argument("--format", choices=("table", "json"), default="table")
    report.add_argument("--dir", default=".")


def handle_record(args: argparse.Namespace) -> int:
    cwd = Path(args.dir).resolve()
    run_id = args.run_id or uuid.uuid4().hex[:12]
    try:
        if args.outcome == "completed" and not args.findings:
            raise ValueError("completed run requires a findings JSON file (or '-')")
        payload = _read_findings(args.findings) if args.findings else {"findings": [], "closures": []}
    except (OSError, ValueError) as exc:
        return runtime.fail(f"project-review-record: {exc}")

    env = runtime.lifecycle_env(cwd)
    if not env.emitter.enabled:
        print(f"skipped\t{run_id}\ttelemetry disabled")
        return 0

    context: dict[str, Any] = {}
    if args.repo:
        context["repo"] = args.repo
    if args.session:
        context["session_id"] = args.session

    findings: list[dict[str, Any]] = payload["findings"]
    closures: list[dict[str, Any]] = payload.get("closures") or []
    run_fields: dict[str, Any] = {
        "run_id": run_id,
        "outcome": args.outcome,
        "lenses_run": _clean_lens_list(args.lenses_run),
        "lenses_skipped": _clean_lens_list(args.lenses_skipped),
        "findings_count": len(findings),
        "closures_count": len(closures),
    }
    if args.branch:
        run_fields["default_branch"] = args.branch
    if args.sha:
        run_fields["head_sha"] = args.sha
    if args.window is not None:
        run_fields["window_days"] = args.window
    if args.tracker_status:
        run_fields["tracker_status"] = args.tracker_status

    try:
        clean_ctx = clean_context(context)
        clean_run = clean_event_fields("project_review.run", run_fields)
        prepared_findings: list[dict[str, Any]] = []
        for item in findings:
            lenses = _finding_lenses(item)
            if not lenses:
                raise TelemetryError("finding missing lens")
            key = str(item.get("key") or finding_key(str(item.get("title") or "")))
            base: dict[str, Any] = {
                "run_id": run_id,
                "severity": item.get("severity"),
                "status": item.get("status"),
                "finding_key": key,
            }
            if isinstance(item.get("recurring"), int) and not isinstance(item.get("recurring"), bool):
                base["recurring"] = item["recurring"]
            for lens in lenses:
                prepared_findings.append(clean_event_fields("project_review.finding", {**base, "lens": lens}))

        env.emitter.emit("project_review.run", clean_run, context=clean_ctx)
        for finding_fields in prepared_findings:
            env.emitter.emit("project_review.finding", finding_fields, context=clean_ctx)
    except TelemetryError as exc:
        return runtime.fail(f"project-review-record: {exc}")

    print(f"recorded\t{run_id}\t{len(prepared_findings)}")
    return 0


def handle_report(args: argparse.Namespace) -> int:
    if args.since:
        try:
            parsed = date.fromisoformat(args.since)
        except ValueError:
            return runtime.fail(f"project-review-report: --since must be YYYY-MM-DD, got {args.since!r}")
        if parsed.isoformat() != args.since:
            return runtime.fail(f"project-review-report: --since must be YYYY-MM-DD, got {args.since!r}")
    cwd = Path(args.dir).resolve()
    values = resolve_all(runtime.settings_for(cwd))
    log_dir = runtime.telemetry_log_dir(values)
    runs = telemetry_query.events(log_dir, "project_review.run")
    findings = telemetry_query.events(log_dir, "project_review.finding")
    summary = pr_telemetry.summarize(runs, findings, repo=args.repo, since=args.since)
    if args.format == "json":
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        print(pr_telemetry.format_table(summary))
    return 0
