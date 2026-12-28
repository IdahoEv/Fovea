"""`fovea project-review-record` and `fovea project-review-report`."""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Any

from fovea.adapters.telemetry.jsonl import JsonlSink
from fovea.commands import runtime
from fovea.commands.project_review import finding_key
from fovea.lifecycle.context import build_env
from fovea.settings.resolve import resolve_all
from fovea.telemetry import project_review as pr_telemetry
from fovea.telemetry import query as telemetry_query
from fovea.telemetry.events import TelemetryError


def _read_findings(source: str) -> dict[str, Any]:
    raw = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"{source} is not a JSON object")
    if not isinstance(data.get("findings"), list):
        raise ValueError(f"{source} needs a .findings array")
    closures = data.get("closures") or []
    if not isinstance(closures, list) or not all(isinstance(item, dict) for item in (*data["findings"], *closures)):
        raise ValueError(f"{source} .findings and .closures must be arrays of objects")
    return data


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

    env = build_env(cwd, sink_factory=JsonlSink)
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
        "lenses_run": list(args.lenses_run),
        "lenses_skipped": list(args.lenses_skipped),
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
        env.emitter.emit("project_review.run", run_fields, context=context)
        emitted = 0
        for item in findings:
            lenses = _finding_lenses(item)
            if not lenses:
                raise TelemetryError("project-review-record: finding missing lens")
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
                env.emitter.emit("project_review.finding", {**base, "lens": lens}, context=context)
                emitted += 1
    except TelemetryError as exc:
        return runtime.fail(f"project-review-record: {exc}")

    print(f"recorded\t{run_id}\t{emitted}")
    return 0


def handle_report(args: argparse.Namespace) -> int:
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
