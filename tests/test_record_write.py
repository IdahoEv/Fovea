"""v0 validation, schema_version refusal, updated_at, atomic writes, and lock concurrency (ADR-0003, A2, B10)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from fovea.lifecycle import workstream
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.record import write as record_write
from fovea.record.schema import RecordValidationError, SchemaVersionError, validate


def _session(**over: Any) -> dict[str, Any]:
    rec: dict[str, Any] = {
        "schema_version": 0,
        "id": "claude-abc",
        "tool": "claude",
        "native_id": "abc",
        "state": "open",
        "started_at": "2026-11-27T19:02:11Z",
        "updated_at": "2026-11-27T19:02:11Z",
    }
    rec.update(over)
    return rec


def _workstream(**over: Any) -> dict[str, Any]:
    rec: dict[str, Any] = {
        "schema_version": 0,
        "id": "ws-9c41e07a52bd",
        "slug": "record lifecycles",
        "tickets": [{"provider": "github", "id": "274"}],
        "branch": "Is274-record-lifecycles",
        "prs": [],
        "stage": "plan",
        "stage_updated_at": "2026-11-27T21:00:00Z",
        "reviews": [],
        "updated_at": "2026-11-27T21:00:00Z",
    }
    rec.update(over)
    return rec


@pytest.mark.parametrize(
    ("over", "fragment"),
    [
        ({"id": "claude-other"}, "'id' must be"),
        ({"state": "paused"}, "'state' must be one of"),
        ({"state": "ended"}, "missing required field 'end_reason'"),
        ({"end_reason": "exit"}, "only allowed when state is 'ended'"),
        ({"workstream_id": "ws-xyz", "role": "lead"}, "ws-<12 hex>"),
        ({"workstream_id": "ws-0123456789ab"}, "missing required field 'role'"),
        ({"role": "lead"}, "'role' requires 'workstream_id'"),
        ({"purpose": "talk"}, "missing required field 'purpose_source'"),
        ({"started_at": "yesterday"}, "UTC time"),
        ({"activity": {"value": "busy", "updated_at": "2026-11-27T19:02:11Z"}}, "activity"),
        ({"attention": [{"wait_id": "w1", "cause": "question", "since": "2026-11-27T19:02:11Z"}]}, "request"),
        ({"schema_version": "0"}, "schema_version must be 0"),
    ],
)
def test_session_validation_rejects_bad_fields(over: dict[str, Any], fragment: str) -> None:
    with pytest.raises(RecordValidationError) as exc:
        validate("session", _session(**over))
    assert fragment in str(exc.value)


@pytest.mark.parametrize(
    ("over", "fragment"),
    [
        ({"id": "ws-NOTHEX"}, "ws-<12 hex>"),
        ({"stage": "merged"}, "'stage' must be one of"),
        ({"prs": [{"number": 3, "state": "merged"}]}, "merged_at"),
        ({"reviews": [{"source": "local", "status": "planned", "round": 0}]}, "updated_at"),
        (
            {
                "reviews": [
                    {"source": "local", "status": "planned", "round": 0, "updated_at": "2026-11-27T21:00:00Z"},
                    {"source": "local", "status": "running", "round": 1, "updated_at": "2026-11-27T21:00:00Z"},
                ]
            },
            "duplicate review entry",
        ),
        ({"tickets": [{"id": "274"}]}, "provider"),
        ({"slug": ""}, "'slug' must be a non-empty string"),
    ],
)
def test_workstream_validation_rejects_bad_fields(over: dict[str, Any], fragment: str) -> None:
    with pytest.raises(RecordValidationError) as exc:
        validate("workstream", _workstream(**over))
    assert fragment in str(exc.value)


def test_index_validation_requires_absolute_path() -> None:
    validate("index", {"schema_version": 0, "id": "ws-0123456789ab", "path": "/x", "updated_at": "2026-11-27T21:00:00Z"})
    with pytest.raises(RecordValidationError):
        validate("index", {"schema_version": 0, "id": "ws-0123456789ab", "path": "rel", "updated_at": "2026-11-27T21:00:00Z"})


def test_newer_schema_version_is_reported_and_never_written(state_root: Path, worktree: Path) -> None:
    with pytest.raises(SchemaVersionError, match="schema_version 1"):
        record_write.write_session(_session(schema_version=1))
    assert not paths.session_path("claude-abc").exists()

    future = _session(schema_version=3)
    paths.sessions_dir().mkdir(parents=True)
    paths.session_path("claude-abc").write_text(json.dumps(future), encoding="utf-8")
    with pytest.raises(SchemaVersionError):
        record_write.update_session("claude-abc", lambda r: r)
    assert json.loads(paths.session_path("claude-abc").read_text(encoding="utf-8"))["schema_version"] == 3

    with pytest.raises(SchemaVersionError):
        record_write.destroy_session("claude-abc", before_delete=None)
    assert paths.session_path("claude-abc").exists()

    ws_file = worktree / ".workstream.json"
    ws_file.write_text(json.dumps(_workstream(schema_version=2)), encoding="utf-8")
    before = ws_file.read_text(encoding="utf-8")
    with pytest.raises(SchemaVersionError):
        workstream.update(worktree, lambda r: {**r, "title": "x"}, env=LifecycleEnv())
    assert ws_file.read_text(encoding="utf-8") == before


def test_every_write_bumps_updated_at(state_root: Path, worktree: Path) -> None:
    times = iter(["2026-11-30T10:00:00Z", "2026-11-30T10:05:00Z", "2026-11-30T10:09:00Z"])
    env = LifecycleEnv(clock=lambda: next(times))
    rec = workstream.create(
        worktree, slug="add widget", tickets=[], branch="Is7-add-widget", origin="request", env=env
    )
    assert rec["updated_at"] == "2026-11-30T10:00:00Z"
    index = query.read_index(rec["id"])
    assert index is not None and index["updated_at"] == "2026-11-30T10:00:00Z"
    rec2 = workstream.update(worktree, lambda r: {**r, "title": "Widget"}, env=env)
    assert rec2 is not None and rec2["updated_at"] == "2026-11-30T10:05:00Z"

    s = record_write.write_session(_session(), now="2026-11-30T11:00:00Z")
    assert s["updated_at"] == "2026-11-30T11:00:00Z"
    s2 = record_write.update_session("claude-abc", lambda r: r, now="2026-11-30T11:01:00Z")
    assert s2 is not None and s2["updated_at"] == "2026-11-30T11:01:00Z"


def test_atomic_write_leaves_no_partial_file_on_failure(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record_write.write_session(_session())
    original = paths.session_path("claude-abc").read_text(encoding="utf-8")

    def boom(src: str, dst: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("fovea.record.files.os.replace", boom)
    with pytest.raises(OSError):
        record_write.write_session(_session(state="ended", end_reason="exit"))
    assert paths.session_path("claude-abc").read_text(encoding="utf-8") == original
    leftovers = [p.name for p in paths.sessions_dir().iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


_SESSION_WORKER = """
import sys
from fovea.record import write
sid = sys.argv[1]
for _ in range(int(sys.argv[2])):
    def bump(rec):
        rec["goal"] = str(int(rec.get("goal", "0")) + 1)
        rec["goal_source"] = "agent"
        return rec
    write.update_session(sid, bump)
"""

_WORKSTREAM_WORKER = """
import sys
from fovea.record import write
wt = sys.argv[1]
for _ in range(int(sys.argv[2])):
    def bump(rec):
        rec["group"] = str(int(rec.get("group", "0")) + 1)
        return rec
    write.update_workstream(wt, bump)
"""


def _run_workers(code: str, target: str, workers: int, iterations: int) -> None:
    procs = [
        subprocess.Popen([sys.executable, "-c", code, target, str(iterations)])
        for _ in range(workers)
    ]
    for proc in procs:
        assert proc.wait(timeout=120) == 0


def test_concurrent_session_writers_lose_no_updates(state_root: Path) -> None:
    record_write.write_session(_session())
    _run_workers(_SESSION_WORKER, "claude-abc", workers=6, iterations=15)
    final = query.read_session("claude-abc")
    assert final is not None and final["goal"] == str(6 * 15)


def test_concurrent_workstream_writers_lose_no_updates(state_root: Path, worktree: Path) -> None:
    workstream.create(worktree, slug="w", tickets=[], branch="Is7-add-widget", origin="request", env=LifecycleEnv())
    _run_workers(_WORKSTREAM_WORKER, str(worktree), workers=6, iterations=15)
    read = query.read_workstream(worktree)
    assert read is not None and read.record["group"] == str(6 * 15)


@pytest.mark.parametrize("content", ['{"schema_version": 1, "projects": {"/a/.git": {}}}', "{not json"])
def test_registration_never_overwrites_unreadable_or_newer_projects_file(
    state_root: Path, repo: Path, content: str
) -> None:
    projects_file = paths.projects_path(state_root)
    projects_file.parent.mkdir(parents=True, exist_ok=True)
    projects_file.write_text(content, encoding="utf-8")

    record_write.write_session(_session(cwd=str(repo)), root=state_root)

    assert projects_file.read_text(encoding="utf-8") == content
