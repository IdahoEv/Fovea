"""`fovea pending-actions`, `project-review-config` and `project-review-apply`."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from fovea.adapters.tracker import LabelRejected, TrackerError, Unsupported
from fovea.commands import runtime
from fovea.commands.tracker import Tracker
from fovea.record import pending

_SEVERITY = re.compile(r"P[0-3]")
_KEY_MARKER = re.compile(r"project-review-key: ([0-9a-f]{12})")


class ConfigError(Exception):
    pass


# --- project-review.md -------------------------------------------------------


def _section(text: str, name: str) -> list[str]:
    lines: list[str] = []
    on = False
    for line in text.splitlines():
        if line.startswith("## "):
            on = line.rstrip() == f"## {name}"
        elif on:
            lines.append(line)
    return lines


def _clean(value: str) -> str:
    """Backticks dropped; a `<placeholder>` or `a | b` choice list counts as unset."""
    value = value.replace("`", "").strip()
    return "" if re.search(r"<.*>|\|", value) else value


def _field(lines: Sequence[str], key: str) -> str:
    for line in lines:
        match = re.match(rf"- *{re.escape(key)}: *(.*)", line)
        if match:
            return _clean(match.group(1))
    return ""


def _on_off(key: str, value: str) -> bool:
    if value not in ("", "on", "off"):
        raise ConfigError(f"{key} must be on or off, got '{value}'")
    return value == "on"


def _file_tickets(value: str) -> dict[str, str] | None:
    if value in ("", "off"):
        return None
    words = value.split()
    if len(words) != 2 or not _SEVERITY.fullmatch(words[0]) or words[1] not in ("NEW", "ANY"):
        raise ConfigError(f"file-tickets needs '<P0..P3> <NEW|ANY>' or off, got '{value}'")
    return {"severity": words[0], "status": words[1]}


def _actions(lines: Sequence[str]) -> dict[str, Any] | None:
    if not any(line.startswith("- ") for line in lines):
        return None
    return {
        "file_tickets": _file_tickets(_field(lines, "file-tickets")),
        "labels": [label.strip() for label in _field(lines, "ticket-labels").split(",") if label.strip()],
        "queue_closures": _on_off("queue-ticket-closures", _field(lines, "queue-ticket-closures")),
        "doc_pr": _on_off("doc-pr", _field(lines, "doc-pr")),
    }


def _channel(value: str) -> dict[str, str]:
    kind, _, target = value.partition(":")
    if value == "inline" or (kind in ("file", "email") and target):
        return {"kind": kind, "target": target}
    raise ConfigError(f"Delivery must be inline, file:<path> or email:<address>, got '{value}'")


def _delivery(lines: Sequence[str]) -> dict[str, Any]:
    inline = {"kind": "inline", "target": ""}
    primary = next(
        (line for line in lines if line.strip() and not line.startswith("<!--") and not re.match(r"- *fallback:", line)),
        "",
    )
    value = _clean(re.sub(r"^- *", "", primary))
    delivery: dict[str, Any] = dict(_channel(value)) if value else dict(inline)
    fallback = _field(lines, "fallback")
    if fallback.startswith("email:"):
        raise ConfigError(f"Delivery fallback must be inline or file:<path>, got '{fallback}'")
    delivery["fallback"] = _channel(fallback) if fallback else inline
    return delivery


def parse_config(text: str) -> dict[str, Any]:
    state = _section(text, "Review state")
    return {
        "actions": _actions(_section(text, "Actions")),
        "delivery": _delivery(_section(text, "Delivery")),
        "review_state": {
            name.replace("-", "_"): _field(state, name) or None for name in ("backlog", "archive", "pending-actions")
        },
    }


# --- apply -------------------------------------------------------------------


def finding_key(title: str) -> str:
    """Stable across sweeps; the lens is excluded because the first one to report a finding can change."""
    lower = title.lower()
    normalized = re.sub(r"[^a-z0-9]+", " ", lower).strip()
    return hashlib.sha1((normalized or lower).encode()).hexdigest()[:12]


def _one_line(text: object) -> str:
    return re.sub(r"[\n\r\t]", " ", str(text or ""))


def _candidates(findings: Sequence[dict[str, Any]], rule: dict[str, str]) -> Iterator[dict[str, Any]]:
    threshold = int(rule["severity"][1:])
    for finding in findings:
        severity, status = str(finding.get("severity") or ""), finding.get("status")
        if not _SEVERITY.fullmatch(severity) or int(severity[1:]) > threshold or status == "ALREADY TICKETED":
            continue
        if rule["status"] == "ANY" or status == "NEW":
            yield finding


class Applier:
    """Acts on a findings block. Tickets are only ever created; closures and redefinitions are queued."""

    def __init__(self, tracker: Tracker, queue_file: Path | None, labels: Sequence[str] = ()) -> None:
        self.tracker = tracker
        self.queue_file = queue_file
        self.labels = list(labels)
        self.failed = False

    def queue(self, issue: str, action: str, detail: str, command: str = "") -> None:
        if self.queue_file is None:
            print(f"skipped\t{issue}\tno pending-actions path in § Review state")
            return
        try:
            pending.upsert(self.queue_file, pending.Action(issue, action, detail, command))
        except (ValueError, OSError) as exc:
            runtime.fail(str(exc))
            print(f"failed\t{issue}\tpending-actions upsert")
            self.failed = True
            return
        print(f"queued\t{issue}\t{action}")

    def known_keys(self) -> dict[str, Any] | None:
        """Ticket id by finding key, or None when dedup is impossible (cannot list, or a partial list)."""
        known: dict[str, Any] = {}
        for state in ("open", "closed"):
            try:
                page = self.tracker.list_issues(state)
            except Unsupported:
                return None
            if page["truncated"]:
                return None
            for issue in page["issues"]:
                for key in _KEY_MARKER.findall(issue["body"] or ""):
                    known.setdefault(key, issue["id"])
        return known

    def _create(self, title: str, body: str) -> dict[str, Any]:
        try:
            return self.tracker.create_issue(title, body, self.labels)
        except LabelRejected:
            return self.tracker.create_issue(title, body)

    def file(self, finding: dict[str, Any], known: dict[str, Any] | None) -> None:
        title = _one_line(finding.get("title"))
        key = finding_key(title)
        detail = f"{finding['severity']} {_one_line(finding.get('lens'))}: {title}"
        if known is not None:
            if key in known:
                print(f"duplicate\t{key}\t#{known[key]}")
                return
            body = f"{finding.get('body') or ''}\n\n<!-- project-review-key: {key} -->\n"
            try:
                made = self._create(title, body)
            except Unsupported:
                pass
            except TrackerError as exc:
                runtime.fail(str(exc))
                print(f"failed\t{key}\t{detail}")
                self.failed = True
                return
            else:
                known[key] = made["id"]
                print(f"filed\t{key}\t{made['url']}")
                return
        self.queue(f"new-{key}", "file-ticket", detail)

    def apply(self, report: dict[str, Any], actions: dict[str, Any]) -> None:
        rule = actions.get("file_tickets")
        candidates = list(_candidates(report["findings"], rule)) if rule else []
        if candidates:
            known = self.known_keys()
            for finding in candidates:
                self.file(finding, known)
        if actions.get("queue_closures"):
            for closure in report.get("closures") or []:
                self.queue(
                    str(closure.get("issue")), str(closure.get("action")),
                    _one_line(closure.get("detail")), _one_line(closure.get("command")),
                )


def _read_object(path: str) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object")
    return data


def parse_findings_json(raw: str, source: str) -> dict[str, Any]:
    """Parse and validate a `project-review-findings` JSON payload."""
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"{source} is not a JSON object")
    if not isinstance(data.get("findings"), list):
        raise ValueError(f"{source} needs a .findings array")
    closures = data.get("closures") or []
    if not isinstance(closures, list) or not all(isinstance(item, dict) for item in (*data["findings"], *closures)):
        raise ValueError(f"{source} .findings and .closures must be arrays of objects")
    return data


def apply_findings(findings_path: str, config_path: str, directory: Path) -> int:
    report = parse_findings_json(Path(findings_path).read_text(encoding="utf-8"), findings_path)
    config = _read_object(config_path)
    actions = config.get("actions") or {}
    queue_path = (config.get("review_state") or {}).get("pending_actions")
    applier = Applier(
        Tracker(directory), directory / queue_path if queue_path else None, actions.get("labels") or []
    )
    applier.apply(report, actions)
    return 1 if applier.failed else 0


# --- CLI ---------------------------------------------------------------------


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    queue = subparsers.add_parser("pending-actions", help="Queue tracker actions for a person to run")
    sub = queue.add_subparsers(dest="pending_cmd", required=True)
    for name in ("upsert", "has", "list"):
        p = sub.add_parser(name)
        p.add_argument("file")
        if name != "list":
            p.add_argument("--issue", required=True)
            p.add_argument("--action", required=True)
        if name == "upsert":
            p.add_argument("--detail", required=True)
            # `command` is the top-level subcommand's own dest.
            p.add_argument("--command", default="", dest="queued_command")
    config = subparsers.add_parser("project-review-config", help="Parse project-review.md into JSON")
    config.add_argument("file")
    apply = subparsers.add_parser("project-review-apply", help="File and queue a review's findings")
    apply.add_argument("findings")
    apply.add_argument("config")
    apply.add_argument("--dir", default=".")


def handle_pending(args: argparse.Namespace) -> int:
    path = Path(args.file)
    try:
        if args.pending_cmd == "list":
            for row in pending.rows(path):
                print("\t".join((row.issue, row.action, row.detail, row.command)))
            return 0
        if args.pending_cmd == "has":
            return 0 if pending.has(path, args.issue, args.action) else 1
        pending.upsert(path, pending.Action(args.issue, args.action, args.detail, args.queued_command))
        return 0
    except (ValueError, OSError) as exc:
        # Not 1, which `has` uses for "not queued".
        return runtime.fail(str(exc), 2)


def handle_config(args: argparse.Namespace) -> int:
    try:
        parsed = parse_config(Path(args.file).read_text(encoding="utf-8"))
    except (ConfigError, OSError, ValueError) as exc:
        return runtime.fail(f"project-review-config: {exc}")
    print(json.dumps(parsed, ensure_ascii=False))
    return 0


def handle_apply(args: argparse.Namespace) -> int:
    try:
        return apply_findings(args.findings, args.config, Path(args.dir).resolve())
    except (TrackerError, OSError, ValueError) as exc:
        return runtime.fail(f"project-review-apply: {exc}")
