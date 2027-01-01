"""#258: the sweep cancels dead permission alerts and destroys scratch-folder records."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from fovea.adapters.telemetry.jsonl import JsonlSink
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import attention, sweep
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.record import write as record_write
from fovea.telemetry.emitter import Emitter


@pytest.fixture
def env() -> LifecycleEnv:
    return LifecycleEnv(emitter=Emitter(JsonlSink(paths.telemetry_dir())))


def started(env: LifecycleEnv, native_id: str, cwd: str) -> None:
    session_lc.start(AgentSessionFacts(tool="claude", native_id=native_id, cwd=cwd), env=env)


def legacy(env: LifecycleEnv, native_id: str, cwd: str) -> None:
    """A record written before the skip rule, so its scratch-folder cwd is already on disk."""
    record_write.write_session(
        {
            "schema_version": 0,
            "id": f"claude-{native_id}",
            "tool": "claude",
            "native_id": native_id,
            "state": "open",
            "started_at": env.now(),
            "cwd": cwd,
        },
        root=env.state_root,
        now=env.now(),
    )


def sweep_events() -> list[dict[str, Any]]:
    import json

    out: list[dict[str, Any]] = []
    for f in sorted(paths.telemetry_log_dir().glob("*.jsonl")):
        out.extend(json.loads(line) for line in f.read_text(encoding="utf-8").splitlines())
    return [e for e in out if e["type"] == "attention.closed"]


def test_dead_permission_alert_is_cancelled_and_the_record_destroyed(env: LifecycleEnv, worktree: Path) -> None:
    started(env, "dead", str(worktree))
    attention.raise_session("claude-dead", cause="permission", request="Allow Bash?", env=env)
    report = sweep.run(running_check=lambda r: session_lc.NOT_RUNNING, env=env)

    assert report.destroyed == ["claude-dead"]
    assert query.read_session("claude-dead") is None
    [closed] = sweep_events()
    assert closed["cleared_by"] == "sweep" and closed["resolution"] == "cancelled"


def test_running_or_unknown_sessions_keep_their_permission_alerts(env: LifecycleEnv, worktree: Path) -> None:
    for native, state in (("live", session_lc.RUNNING), ("mystery", session_lc.UNKNOWN)):
        started(env, native, str(worktree))
        attention.raise_session(f"claude-{native}", cause="permission", request="Allow Bash?", env=env)
        report = sweep.run(running_check=lambda r, s=state: s, env=env)
        assert report.destroyed == [] and report.cancelled == []
        rec = query.read_session(f"claude-{native}")
        assert rec is not None and attention.open_entries(rec)


def test_other_alert_causes_survive_a_dead_session(env: LifecycleEnv, worktree: Path) -> None:
    started(env, "asking", str(worktree))
    attention.raise_session("claude-asking", cause="question", request="Which DB?", env=env)
    report = sweep.run(running_check=lambda r: session_lc.NOT_RUNNING, env=env)
    assert report.destroyed == [] and report.cancelled == []
    rec = query.read_session("claude-asking")
    assert rec is not None and attention.open_entries(rec)


def test_a_derived_alert_beside_a_dead_permission_keeps_the_record(env: LifecycleEnv, worktree: Path) -> None:
    started(env, "capped", str(worktree))
    attention.raise_session("claude-capped", cause="quota", request="quota", env=env)
    attention.raise_session("claude-capped", cause="permission", request="Allow Bash?", env=env)
    report = sweep.run(running_check=lambda r: session_lc.NOT_RUNNING, env=env)

    assert [e["cause"] for e in report.cancelled] == ["permission"]
    assert report.destroyed == []
    rec = query.read_session("claude-capped")
    assert rec is not None and [e["cause"] for e in attention.open_entries(rec)] == ["quota"]


def test_a_removed_session_is_destroyed_even_with_an_open_alert(env: LifecycleEnv, worktree: Path) -> None:
    started(env, "gone", str(worktree))
    attention.raise_session("claude-gone", cause="question", request="Which DB?", env=env)
    report = sweep.run(running_check=lambda r: session_lc.REMOVED, env=env)
    assert report.destroyed == ["claude-gone"]


def test_temp_folder_records_go_even_when_the_check_can_only_say_unknown(env: LifecycleEnv, worktree: Path) -> None:
    legacy(env, "replay", str(Path(os.environ["TMPDIR"]) / "job" / "tmp"))
    started(env, "settled", str(worktree))
    report = sweep.run(running_check=lambda r: session_lc.UNKNOWN, env=env)

    assert report.destroyed == ["claude-replay"]
    assert query.read_session("claude-replay") is None
    assert query.read_session("claude-settled") is not None


def test_a_running_temp_folder_session_stays(env: LifecycleEnv) -> None:
    legacy(env, "hot", str(Path(os.environ["TMPDIR"]) / "job" / "tmp"))
    report = sweep.run(running_check=lambda r: session_lc.RUNNING, env=env)
    assert report.destroyed == [] and query.read_session("claude-hot") is not None


def test_a_temp_folder_record_with_an_open_question_alert_stays(env: LifecycleEnv) -> None:
    cwd = str(Path(os.environ["TMPDIR"]) / "job" / "tmp")
    legacy(env, "asking", cwd)
    attention.raise_session("claude-asking", cause="question", request="Which DB?", env=env)
    report = sweep.run(running_check=lambda r: session_lc.NOT_RUNNING, env=env)
    assert report.destroyed == [] and query.read_session("claude-asking") is not None


def test_linked_sessions_are_never_swept(env: LifecycleEnv, worktree: Path) -> None:
    from fovea.lifecycle import workstream as workstream_lc

    started(env, "lead", str(worktree))
    ws = workstream_lc.create(
        worktree, slug="sweep proof", tickets=[{"provider": "github", "id": "9"}], branch="Is9-sweep-proof",
        origin="ticket", env=env,
    )
    session_lc.link("claude-lead", ws["id"], "lead", reason="declared", env=env)
    report = sweep.run(running_check=lambda r: session_lc.NOT_RUNNING, env=env)
    assert report.destroyed == [] and query.read_session("claude-lead") is not None


def test_a_stale_marker_free_record_is_not_swept_by_guesswork(env: LifecycleEnv, worktree: Path) -> None:
    # `unknown` outside a temp folder is out of scope: no age or guesswork destroys it here.
    started(env, "parked", str(worktree))
    report = sweep.run(running_check=lambda r: session_lc.UNKNOWN, env=env)
    assert report.destroyed == [] and query.read_session("claude-parked") is not None


def test_the_sweep_command_prints_cancellations_and_destroyed_records(
    env: LifecycleEnv, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse

    from fovea.commands import session as cmd_session

    started(env, "dead", str(worktree))
    attention.raise_session("claude-dead", cause="permission", request="Allow Bash?", env=env)
    monkeypatch.setattr(
        "fovea.commands.session.runtime.running_check", lambda *a, **k: (lambda r: session_lc.NOT_RUNNING)
    )
    args = argparse.Namespace(session_cmd="sweep", dir=str(worktree))
    assert cmd_session._sweep(args) == 0
    out = capsys.readouterr().out
    assert "destroyed: claude-dead" in out and out.count("cancelled:") == 1
