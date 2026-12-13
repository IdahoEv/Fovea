"""`fovea clear-alert` and `fovea clear-stale`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from fovea import cli
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import attention
from fovea.lifecycle import pr as pr_lc
from fovea.lifecycle import reviews as reviews_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query, store
from fovea.record.schema import utc_now

ENV = LifecycleEnv()
OLD = "2020-01-01T00:00:00Z"


@pytest.fixture
def ws(state_root: Path, worktree: Path) -> dict[str, Any]:
    return workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7"}], branch=worktree.name,
        origin="ticket", env=ENV,
    )


def lead(worktree: Path, ws_id: str) -> str:
    session_lc.prepare_launch(
        worktree, tool="claude", workstream_id=ws_id, role="lead", purpose="implement", env=ENV
    )
    facts = AgentSessionFacts(tool="claude", native_id="a", cwd=str(worktree))
    return str(session_lc.start_from_pending(facts, env=ENV).record["id"])


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    rc = cli.main(list(args))
    out = capsys.readouterr()
    return rc, out.out + out.err


def workstream_alerts(worktree: Path) -> list[dict[str, Any]]:
    read = query.read_workstream(worktree)
    assert read is not None
    return list(read.record["attention"])


def session_alerts(sid: str) -> list[dict[str, Any]]:
    record = query.read_session(sid)
    assert record is not None
    return list(record.get("attention", []))


@pytest.mark.parametrize("cause", attention.SESSION_CAUSES)
def test_clears_a_session_alert_and_keeps_the_question(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], cause: str
) -> None:
    sid = lead(worktree, ws["id"])
    attention.raise_session(sid, cause=cause, request="may I?", env=ENV)
    rc, out = run(capsys, "clear-alert", ws["id"])
    assert rc == 0, out
    [alert] = session_alerts(sid)
    assert alert["request"] == "may I?" and alert["cleared_at"]
    record = query.read_session(sid)
    assert record is not None and record["state"] == "open"
    assert worktree.is_dir() and query.read_workstream(worktree) is not None


@pytest.mark.parametrize("cause", attention.WORKSTREAM_CAUSES)
def test_clears_a_workstream_alert(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], cause: str
) -> None:
    attention.raise_workstream(worktree, cause=cause, request="broken", env=ENV)
    rc, out = run(capsys, "clear-alert", ws["id"])
    assert rc == 0, out
    [alert] = workstream_alerts(worktree)
    assert alert["request"] == "broken" and alert["cleared_at"]


def test_a_session_id_clears_only_that_session(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = lead(worktree, ws["id"])
    attention.raise_session(sid, cause="question", request="q", env=ENV)
    attention.raise_workstream(worktree, cause="auth", request="log in", env=ENV)
    rc, out = run(capsys, "clear-alert", sid)
    assert rc == 0, out
    assert session_alerts(sid)[0]["cleared_at"]
    assert "cleared_at" not in workstream_alerts(worktree)[0]
    assert f"clear-alert {ws['id']}" in out


def test_a_lead_session_id_points_at_the_workstreams_own_alert(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = lead(worktree, ws["id"])
    attention.raise_workstream(worktree, cause="auth", request="log in", env=ENV)
    rc, out = run(capsys, "clear-alert", sid)
    assert rc == 1
    assert f"clear-alert {ws['id']}" in out


def test_a_new_request_raises_again(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    attention.raise_workstream(worktree, cause="auth", request="one", env=ENV)
    run(capsys, "clear-alert", ws["id"])
    attention.raise_workstream(worktree, cause="auth", request="two", env=ENV)
    rc, out = run(capsys, "list", "--no-refresh")
    assert "[!]" in out and "two" in out


def ready_to_merge(worktree: Path) -> None:
    pr_lc.record_pr(worktree, number=12, state="open", env=ENV)
    reviews_lc.plan(worktree, [("local", "")], env=ENV)
    reviews_lc.transition(worktree, "local", "start", env=ENV)
    reviews_lc.transition(worktree, "local", "accept", env=ENV)
    pr = {"state": "open", "checks": "passing", "conflicts": "clean", "approval": "approved", "draft": False}
    store.write_cache_pr("acme", "widget", 12, {"read_at": utc_now(), "pr": pr})


@pytest.fixture
def only_local_review(tmp_path: Path) -> None:
    config = tmp_path / "xdg-config" / "fovea" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        "reviews:\n  github:\n    enabled: false\n  human:\n    enabled: false\n", encoding="utf-8"
    )


def test_ready_to_merge_refuses(
    ws: dict[str, Any], worktree: Path, only_local_review: None, capsys: pytest.CaptureFixture[str]
) -> None:
    ready_to_merge(worktree)
    rc, out = run(capsys, "clear-alert", ws["id"])
    assert rc == 1
    assert "ready to merge" in out


def test_a_stored_alert_clears_beside_ready_to_merge(
    ws: dict[str, Any], worktree: Path, only_local_review: None, capsys: pytest.CaptureFixture[str]
) -> None:
    ready_to_merge(worktree)
    attention.raise_workstream(worktree, cause="auth", request="log in", env=ENV)
    rc, out = run(capsys, "clear-alert", ws["id"])
    assert rc == 0, out
    assert "ready to merge" in out


def test_a_lead_session_id_reports_ready_to_merge(
    ws: dict[str, Any], worktree: Path, only_local_review: None, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = lead(worktree, ws["id"])
    ready_to_merge(worktree)
    rc, out = run(capsys, "clear-alert", sid)
    assert rc == 1
    assert "ready to merge" in out


@pytest.mark.parametrize("cause", attention.DERIVED_CAUSES)
def test_derived_causes_refuse(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], cause: str
) -> None:
    sid = lead(worktree, ws["id"])
    attention.raise_session(sid, cause=cause, request="derived", env=ENV)
    for target in (ws["id"], sid):
        rc, out = run(capsys, "clear-alert", target)
        assert rc == 1, out
        assert "can't be cleared by hand" in out
    assert "cleared_at" not in session_alerts(sid)[0]


def test_nothing_to_clear_fails(ws: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(capsys, "clear-alert", ws["id"])
    assert rc == 1
    assert "no alert" in out


def test_a_gone_worktree_still_clears_its_sessions(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = lead(worktree, ws["id"])
    attention.raise_session(sid, cause="question", request="q", env=ENV)
    worktree.rename(worktree.with_name("moved"))
    rc, out = run(capsys, "clear-alert", ws["id"])
    assert rc == 0, out
    assert session_alerts(sid)[0]["cleared_at"]


def snapshot(host_id: str, read_at: str) -> dict[str, Any]:
    record = {"id": "ws-bbbbbbbbbbb1", "slug": f"remote {host_id}", "tickets": [], "prs": [], "reviews": []}
    return {
        "schema_version": 0, "host_id": host_id, "read_at": read_at, "sessions": [], "running_checks": [],
        "workstreams": [{"id": record["id"], "path": "/w", "status": "ok", "record": record}],
    }


def put_host(state_root: Path, host_id: str, data: dict[str, Any]) -> Path:
    path = store.write_cache_host(host_id, data)
    assert path.is_relative_to(state_root)
    return path


def test_clear_stale_removes_only_stale_cache_entries(
    ws: dict[str, Any], state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old = put_host(state_root, "oldhost", snapshot("oldhost", OLD))
    fresh = put_host(state_root, "newhost", snapshot("newhost", utc_now()))
    newer = put_host(state_root, "v99host", {**snapshot("v99host", utc_now()), "schema_version": 99})
    broken = old.with_name("broken.json")
    broken.write_text("{", encoding="utf-8")
    record = (worktree / ".workstream.json").read_text(encoding="utf-8")

    rc, out = run(capsys, "clear-stale")
    assert rc == 0, out
    assert "cleared 3" in out
    assert fresh.exists() and not (old.exists() or newer.exists() or broken.exists())
    assert (worktree / ".workstream.json").read_text(encoding="utf-8") == record
    _, listed = run(capsys, "list", "--no-refresh")
    assert "Stale" not in listed and "remote newhost" in listed and "add widget" in listed


def test_cleared_entries_return_with_their_host(
    state_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    put_host(state_root, "oldhost", snapshot("oldhost", OLD))
    run(capsys, "clear-stale")
    assert "remote oldhost" not in run(capsys, "list", "--no-refresh")[1]
    put_host(state_root, "oldhost", snapshot("oldhost", utc_now()))
    assert "remote oldhost" in run(capsys, "list", "--no-refresh")[1]


def test_clear_stale_with_nothing_stale(state_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(capsys, "clear-stale")
    assert rc == 0 and "no stale entries" in out
