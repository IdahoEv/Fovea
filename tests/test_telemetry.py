"""M1a 10-event telemetry subset, JSONL sink, privacy caps, and record-destruction gate (ADR-0010)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from fovea.adapters.telemetry.jsonl import JsonlSink
from fovea.lifecycle import session, workstream
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.record import write as record_write
from fovea.telemetry.emitter import Emitter
from fovea.telemetry.events import EVENT_TYPES, TelemetryError

VALID_EVENTS: dict[str, dict[str, Any]] = {
    "workstream.created": {
        "origin": "ticket",
        "slug": "add widget",
        "repo": "acme/widget",
        "branch": "Is7-add-widget",
        "tickets": [{"provider": "github", "id": "7", "title": "Add widget"}],
    },
    "workstream.updated": {
        "slug": "add widget",
        "repo": "acme/widget",
        "branch": "Is7-add-widget",
        "tickets": [{"provider": "github", "id": "7"}],
        "title": "Add the widget",
    },
    "workstream.stage": {"stage": "wip"},
    "workstream.closed": {
        "outcome": "dropped",
        "stage": "wip",
        "repo": "acme/widget",
        "slug": "add widget",
        "title": "Add widget",
        "tickets": [{"provider": "github", "id": "7"}],
        "prs": [{"number": 3, "state": "closed"}],
        "pr_state": "stale",
        "drop_reason": "superseded",
    },
    "session.linked": {"role": "lead", "reason": "created"},
    "session.unlinked": {"reason": "finished"},
    "session.destroyed": {"tool": "opencode", "native_id": "ses_1", "transcript_gap": "unsupported"},
    "attention.opened": {"wait_id": "w-1", "scope": "session", "cause": "question", "request": "Approve?"},
    "attention.closed": {"wait_id": "w-1", "cleared_by": "reply", "resolution": "answered"},
    "review.state": {"source": "local", "change": "round_started", "status": "running", "round": 1},
    "project_review.run": {
        "run_id": "run-1",
        "outcome": "completed",
        "default_branch": "main",
        "head_sha": "abc1234",
        "window_days": 7,
        "tracker_status": "ok",
        "lenses_run": ["quality", "architecture"],
        "lenses_skipped": ["docs"],
        "findings_count": 1,
        "closures_count": 0,
    },
    "project_review.finding": {
        "run_id": "run-1",
        "lens": "quality",
        "severity": "P1",
        "status": "NEW",
        "finding_key": "0123456789ab",
        "recurring": 3,
    },
}


def _emitter(state_root: Path, **kw: Any) -> Emitter:
    return Emitter(JsonlSink(paths.telemetry_dir(state_root)), pool=kw.pop("pool", "work"), **kw)


def _log_lines(state_root: Path) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    for file in sorted(paths.telemetry_log_dir(state_root).glob("*.jsonl")):
        lines.extend(json.loads(line) for line in file.read_text(encoding="utf-8").splitlines())
    return lines


def test_catalog_is_the_expected_event_types() -> None:
    assert sorted(EVENT_TYPES) == sorted(VALID_EVENTS)
    assert len(EVENT_TYPES) == 12


def test_every_type_persists_with_common_fields_host_id_and_monotonic_seq(state_root: Path) -> None:
    em = _emitter(state_root)
    for event_type, fields in VALID_EVENTS.items():
        em.emit(event_type, fields, context={"tool": "claude", "session_id": "claude-abc", "repo": "acme/widget"})

    events = _log_lines(state_root)
    assert [e["type"] for e in events] == list(VALID_EVENTS)
    assert [e["seq"] for e in events] == list(range(1, 13))
    host = json.loads(paths.telemetry_host_path(state_root).read_text(encoding="utf-8"))
    assert host["seq"] == 12
    assert re.fullmatch(r"[0-9a-f]{32}", host["host_id"])
    import socket

    assert socket.gethostname() not in host["host_id"]
    for e in events:
        assert e["schema_version"] == 0
        assert re.fullmatch(r"[0-9a-f]{32}", e["event_id"])
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", e["time"])
        assert e["pool"] == "work"
        assert e["host_id"] == host["host_id"]
        assert e["producer"] == "fovea" and e["quality"] == "measured"
    assert len({e["event_id"] for e in events}) == 12

    em2 = _emitter(state_root)
    stored = em2.emit("workstream.stage", {"stage": "plan"})
    assert stored is not None and stored["seq"] == 13 and stored["host_id"] == host["host_id"]


def test_jsonl_append_refuses_symlinked_log_and_telemetry_dir(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    telemetry = tmp_path / "telemetry"
    log_dir = telemetry / "log"
    log_dir.mkdir(parents=True)
    victim = tmp_path / "victim"
    victim.write_text("keep\n", encoding="utf-8")
    month = datetime.now(UTC).strftime("%Y-%m")
    (log_dir / f"{month}.jsonl").symlink_to(victim)
    sink = JsonlSink(telemetry)
    with pytest.raises(OSError):
        sink.append({"type": "x"})
    assert victim.read_text(encoding="utf-8") == "keep\n"

    linked_telemetry = tmp_path / "linked-telemetry"
    linked_telemetry.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(OSError):
        JsonlSink(linked_telemetry).append({"type": "x"})


def test_jsonl_append_follows_an_explicit_symlinked_log_dir(tmp_path: Path) -> None:
    real = tmp_path / "real-log"
    real.mkdir()
    linked = tmp_path / "linked-log"
    linked.symlink_to(real, target_is_directory=True)
    sink = JsonlSink(tmp_path / "telemetry", linked)
    stored = sink.append({"type": "x"})
    assert stored["seq"] == 1
    assert list(real.glob("*.jsonl"))


def test_concurrent_writers_never_duplicate_seq(state_root: Path) -> None:
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from fovea.adapters.telemetry.jsonl import JsonlSink\n"
        "from fovea.telemetry.emitter import Emitter\n"
        "em = Emitter(JsonlSink(Path(sys.argv[1])))\n"
        "for _ in range(20):\n"
        "    em.emit('workstream.stage', {'stage': 'wip'})\n"
    )
    tdir = str(paths.telemetry_dir(state_root))
    procs = [subprocess.Popen([sys.executable, "-c", code, tdir]) for _ in range(5)]
    assert all(p.wait(timeout=120) == 0 for p in procs)
    seqs = sorted(e["seq"] for e in _log_lines(state_root))
    assert seqs == list(range(1, 101))


@pytest.mark.parametrize(
    ("event_type", "fields", "fragment"),
    [
        ("session.linked", {"role": "boss", "reason": "created"}, "role must be one of"),
        ("session.linked", {"role": "lead", "reason": "created", "prompt": "secret"}, "disallowed fields"),
        ("workstream.stage", {}, "missing required field 'stage'"),
        ("session.destroyed", {"tool": "claude", "native_id": "x"}, "exactly one of"),
        (
            "session.destroyed",
            {"tool": "claude", "native_id": "x", "transcript_path": "/t", "transcript_gap": "unsupported"},
            "exactly one of",
        ),
        ("review.state", {"source": "local", "change": "accepted"}, "'status' is required"),
        (
            "project_review.run",
            {"run_id": "r1", "outcome": "completed", "lenses_run": [123]},
            "must be a list of strings",
        ),
        (
            "project_review.finding",
            {"run_id": "r1", "lens": "quality", "severity": "P9", "status": "NEW", "finding_key": "abc"},
            "severity must be one of",
        ),
        ("session.started", {}, "unknown telemetry event type"),
    ],
)
def test_validation_rejects_bad_events(state_root: Path, event_type: str, fields: dict[str, Any], fragment: str) -> None:
    with pytest.raises(TelemetryError, match=re.escape(fragment)):
        _emitter(state_root).emit(event_type, fields)
    assert _log_lines(state_root) == []


def test_review_summary_needs_no_status_or_round(state_root: Path) -> None:
    stored = _emitter(state_root).emit(
        "review.state", {"source": "local", "change": "summary", "fixed": 3, "dismissed": 5, "deferred": 3}
    )
    assert stored is not None and "status" not in stored


def test_free_text_caps_and_uncapped_transcript_path(state_root: Path) -> None:
    em = _emitter(state_root)
    opened = em.emit(
        "attention.opened",
        {"wait_id": "w", "scope": "session", "cause": "question", "request": "r" * 500, "effort": "e" * 90},
    )
    assert opened is not None and len(opened["request"]) == 200 and len(opened["effort"]) == 40

    closed = em.emit(
        "workstream.closed",
        {
            "outcome": "dropped",
            "stage": "plan",
            "repo": "acme/widget",
            "slug": "s",
            "tickets": [{"provider": "github", "id": "1", "title": "t" * 300, "type": "y" * 300, "labels": ["l" * 300]}],
            "prs": [],
            "pr_state": "stale",
            "title": "T" * 300,
            "workstream_type": "w" * 300,
            "drop_reason": "d" * 300,
        },
    )
    assert closed is not None
    assert len(closed["title"]) == 120 and len(closed["workstream_type"]) == 100 and len(closed["drop_reason"]) == 200
    ticket = closed["tickets"][0]
    assert len(ticket["title"]) == 120 and len(ticket["type"]) == 100 and len(ticket["labels"][0]) == 100

    long_path = "/Users/me/.claude/projects/" + "x" * 400 + "/session.jsonl"
    destroyed = em.emit("session.destroyed", {"tool": "claude", "native_id": "n", "transcript_path": long_path})
    assert destroyed is not None and destroyed["transcript_path"] == long_path


def test_context_rejects_absolute_repo_paths(state_root: Path) -> None:
    with pytest.raises(TelemetryError, match="not a path"):
        _emitter(state_root).emit("workstream.stage", {"stage": "plan"}, context={"repo": "/home/me/widget"})


class FailingSink:
    def append(self, event: dict[str, Any]) -> dict[str, Any]:
        raise OSError("telemetry disk full")


def _make_session(session_id: str = "claude-abc", **over: Any) -> None:
    rec: dict[str, Any] = {
        "schema_version": 0,
        "id": session_id,
        "tool": session_id.split("-", 1)[0],
        "native_id": session_id.split("-", 1)[1],
        "state": "ended",
        "end_reason": "exit",
        "started_at": "2026-11-27T19:02:11Z",
        "updated_at": "2026-11-27T19:02:11Z",
    }
    rec.update(over)
    record_write.write_session(rec)


def test_failed_session_destroyed_write_keeps_record_for_retry(state_root: Path) -> None:
    _make_session(transcript_path="/t/abc.jsonl")
    failing = LifecycleEnv(emitter=Emitter(FailingSink()))
    with pytest.raises(TelemetryError):
        session.destroy("claude-abc", env=failing)
    assert paths.session_path("claude-abc").exists()

    session.destroy("claude-abc", env=LifecycleEnv(emitter=_emitter(state_root)))
    assert not paths.session_path("claude-abc").exists()
    [event] = _log_lines(state_root)
    assert event["type"] == "session.destroyed" and event["transcript_path"] == "/t/abc.jsonl"
    assert event["session_id"] == "claude-abc"


def test_session_without_transcript_logs_gap(state_root: Path) -> None:
    _make_session("opencode-ses_9")
    session.destroy("opencode-ses_9", env=LifecycleEnv(emitter=_emitter(state_root)))
    [event] = _log_lines(state_root)
    assert event["transcript_gap"] == "unsupported" and "transcript_path" not in event


def test_disabled_telemetry_destroys_immediately(state_root: Path) -> None:
    _make_session()
    env = LifecycleEnv(emitter=Emitter(FailingSink(), enabled=False))
    session.destroy("claude-abc", env=env)
    assert not paths.session_path("claude-abc").exists()


def test_failed_workstream_closed_write_keeps_record_and_index(state_root: Path, worktree: Path) -> None:
    rec = workstream.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7"}], branch="Is7-add-widget",
        origin="ticket", env=LifecycleEnv(),
    )
    with pytest.raises(TelemetryError):
        workstream.close(worktree, outcome="finished", env=LifecycleEnv(emitter=Emitter(FailingSink())))
    assert (worktree / ".workstream.json").exists()
    assert query.read_index(rec["id"]) is not None

    workstream.close(worktree, outcome="finished", env=LifecycleEnv(emitter=_emitter(state_root)))
    assert not (worktree / ".workstream.json").exists()
    assert query.read_index(rec["id"]) is None
    [event] = _log_lines(state_root)
    assert event["type"] == "workstream.closed"
    assert event["outcome"] == "finished" and event["workstream_id"] == rec["id"]
    assert event["repo"] == "acme/widget" and event["tickets"] == [{"provider": "github", "id": "7"}]
    assert event["pr_state"] == "stale"


def test_workstream_created_is_logged(state_root: Path, worktree: Path) -> None:
    rec = workstream.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7", "title": "Add widget"}],
        branch="Is7-add-widget", origin="ticket", env=LifecycleEnv(emitter=_emitter(state_root)),
    )
    [event] = _log_lines(state_root)
    assert event["type"] == "workstream.created" and event["workstream_id"] == rec["id"]
    assert event["tickets"] == [{"provider": "github", "id": "7", "title": "Add widget"}]
