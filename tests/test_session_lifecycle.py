"""Launch linking, calling-session cascade, reconciliation, takeover, and end/destroy rules (ADR-0004, ADR-0005)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from fovea.adapters.telemetry.jsonl import JsonlSink
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import attention, lead, sweep
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.telemetry.emitter import Emitter


class Clock:
    def __init__(self, start: str = "2026-11-30T10:00:00Z") -> None:
        self.t = datetime.fromisoformat(start.replace("Z", "+00:00"))

    def __call__(self) -> str:
        return self.t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def advance(self, seconds: float) -> None:
        self.t += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def env(state_root: Path, clock: Clock) -> LifecycleEnv:
    return LifecycleEnv(emitter=Emitter(JsonlSink(paths.telemetry_dir())), clock=clock)


def events(state_root: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for f in sorted(paths.telemetry_log_dir().glob("*.jsonl")):
        out.extend(json.loads(line) for line in f.read_text(encoding="utf-8").splitlines())
    return out


def facts(tool: str, native: str, cwd: Path | str, **kw: Any) -> AgentSessionFacts:
    return AgentSessionFacts(tool=tool, native_id=native, cwd=str(cwd), **kw)


@pytest.fixture
def ws(worktree: Path, env: LifecycleEnv) -> dict[str, Any]:
    return workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7"}], branch="Is7-add-widget",
        origin="ticket", env=env,
    )


class FakeProbe:
    def __init__(self, tool: str, *, env_id: str = "", listed: list[str] | None = None, headless: bool = False) -> None:
        self.tool = tool
        self._env_id = env_id
        self._listed = listed
        self._headless = headless

    def env_native_id(self) -> str:
        return self._env_id

    def headless_run(self) -> bool:
        return self._headless

    def listed_native_ids(self, cwd: str) -> list[str] | None:
        return self._listed

    def running_state(self, record: dict[str, Any], caller_native_id: str = "") -> str:
        return session_lc.UNKNOWN


# --- AC1: launch registration & pending-launch file -------------------------------------------


def test_known_native_id_creates_linked_record_directly(env: LifecycleEnv, worktree: Path, ws: dict[str, Any]) -> None:
    result = session_lc.start(
        facts("claude", "n1", worktree),
        env=env,
        declaration={"workstream_id": ws["id"], "role": "lead", "purpose": "implement", "purpose_source": "launcher"},
        link_reason="created",
    )
    rec = query.read_session("claude-n1")
    assert rec is not None and result.created and result.linked
    assert (rec["workstream_id"], rec["role"], rec["purpose"], rec["purpose_source"]) == (
        ws["id"], "lead", "implement", "launcher",
    )
    assert rec["repo"] == "acme/widget" and rec["state"] == "open"


def test_pending_launch_is_written_before_spawn_and_consumed_once(
    env: LifecycleEnv, worktree: Path, ws: dict[str, Any], clock: Clock
) -> None:
    target = session_lc.prepare_launch(
        worktree, tool="opencode", workstream_id=ws["id"], role="lead", purpose="implement", env=env, launch_id="l1"
    )
    pending = json.loads(target.read_text(encoding="utf-8"))
    assert target == paths.pending_launch_path(worktree, env.state_root)
    assert paths.state_root() in target.parents
    assert pending == {
        "tool": "opencode", "purpose_source": "launcher", "created_at": clock(),
        "workstream_id": ws["id"], "role": "lead", "purpose": "implement", "launch_id": "l1",
    }

    clock.advance(30)
    first = session_lc.start_from_pending(facts("opencode", "ses_a", worktree), env=env)
    assert first.linked and first.record["role"] == "lead"
    assert not target.exists()

    second = session_lc.start_from_pending(facts("opencode", "ses_b", worktree), env=env)
    assert not second.linked and "workstream_id" not in second.record and "role" not in second.record


def test_pending_launch_never_records_the_callers_terminal(
    env: LifecycleEnv, worktree: Path, ws: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HC_TERMINAL_ID", "caller-terminal")
    target = session_lc.prepare_launch(worktree, tool="claude", workstream_id=ws["id"], role="lead", env=env)
    assert "herdr" not in json.loads(target.read_text(encoding="utf-8"))


def test_expired_pending_launch_is_deleted_without_linking(
    env: LifecycleEnv, worktree: Path, ws: dict[str, Any], clock: Clock
) -> None:
    target = session_lc.prepare_launch(worktree, tool="claude", workstream_id=ws["id"], role="lead", env=env)
    clock.advance(61)
    result = session_lc.start_from_pending(facts("claude", "late", worktree), env=env)
    assert not result.linked
    assert not target.exists()


def test_pending_for_another_tool_is_left_for_its_target(
    env: LifecycleEnv, worktree: Path, ws: dict[str, Any]
) -> None:
    target = session_lc.prepare_launch(worktree, tool="opencode", workstream_id=ws["id"], role="lead", env=env)
    hand_started = session_lc.start_from_pending(facts("claude", "adhoc", worktree), env=env)
    assert not hand_started.linked
    assert target.exists()
    launched = session_lc.start_from_pending(facts("opencode", "ses_x", worktree / "sub"), env=env)
    assert launched.linked


def test_session_cwd_never_links_without_a_declaration(env: LifecycleEnv, worktree: Path, ws: dict[str, Any]) -> None:
    result = session_lc.start_from_pending(facts("claude", "c9", worktree), env=env)
    assert "workstream_id" not in result.record and "role" not in result.record


# --- AC2: calling-session cascade --------------------------------------------------------------


def test_cascade_prefers_flag_then_env(env: LifecycleEnv, worktree: Path) -> None:
    probe = FakeProbe("claude", env_id="from-env")
    by_flag = session_lc.resolve_calling(cwd=str(worktree), probe=probe, env=env, explicit_id="claude-from-flag")
    assert by_flag.record["id"] == "claude-from-flag" and by_flag.via == "flag"
    by_env = session_lc.resolve_calling(cwd=str(worktree), probe=probe, env=env)
    assert by_env.record["id"] == "claude-from-env" and by_env.via == "env"
    with pytest.raises(session_lc.CallingSessionError, match="opencode session"):
        session_lc.resolve_calling(cwd=str(worktree), probe=probe, env=env, explicit_id="opencode-x")


def test_cascade_links_newest_unrecorded_opencode_session_to_pending_launch(
    env: LifecycleEnv, worktree: Path, ws: dict[str, Any]
) -> None:
    session_lc.start(facts("opencode", "ses_old", worktree), env=env)
    session_lc.prepare_launch(worktree, tool="opencode", workstream_id=ws["id"], role="lead", purpose="implement", env=env)
    probe = FakeProbe("opencode", listed=["ses_new", "ses_old"])
    res = session_lc.resolve_calling(cwd=str(worktree), probe=probe, env=env)
    assert res.via == "pending" and res.record["id"] == "opencode-ses_new"
    assert res.record["role"] == "lead" and res.record["workstream_id"] == ws["id"]


def test_cascade_creates_unlinked_record_for_unrecorded_opencode_session(env: LifecycleEnv, worktree: Path) -> None:
    probe = FakeProbe("opencode", listed=["ses_q"])
    res = session_lc.resolve_calling(cwd=str(worktree), probe=probe, env=env)
    assert res.via == "agent-list" and res.created and "workstream_id" not in res.record


def test_cascade_falls_back_to_single_open_record_but_never_to_lead_by_cwd(
    env: LifecycleEnv, worktree: Path, ws: dict[str, Any]
) -> None:
    probe = FakeProbe("claude")
    with pytest.raises(session_lc.CallingSessionError, match="cannot identify"):
        session_lc.resolve_calling(cwd=str(worktree), probe=probe, env=env)

    session_lc.start(facts("claude", "only", worktree), env=env)
    assert session_lc.resolve_calling(cwd=str(worktree), probe=probe, env=env).record["id"] == "claude-only"

    session_lc.start(
        facts("claude", "lead1", worktree), env=env,
        declaration={"workstream_id": ws["id"], "role": "lead", "purpose_source": "launcher"},
    )
    with pytest.raises(session_lc.CallingSessionError) as exc:
        session_lc.resolve_calling(cwd=str(worktree), probe=probe, env=env)
    assert exc.value.candidates == ("claude-lead1", "claude-only")


# --- AC3: end and destroy rules ----------------------------------------------------------------


def _linked(env: LifecycleEnv, worktree: Path, ws: dict[str, Any], tool: str, native: str, role: str = "helper") -> str:
    session_lc.start(
        facts(tool, native, worktree, transcript_path=f"/t/{native}.jsonl" if tool == "claude" else ""),
        env=env,
        declaration={"workstream_id": ws["id"], "role": role, "purpose_source": "launcher"},
    )
    return session_lc.session_id_of(tool, native)


def test_release_destroys_stopped_and_unknown_and_unlinks_running(
    env: LifecycleEnv, worktree: Path, ws: dict[str, Any], state_root: Path
) -> None:
    stopped = _linked(env, worktree, ws, "claude", "stopped", "lead")
    running = _linked(env, worktree, ws, "claude", "running")
    removed = _linked(env, worktree, ws, "opencode", "ses_gone")
    unsure = _linked(env, worktree, ws, "opencode", "ses_unsure")
    states = {stopped: session_lc.NOT_RUNNING, running: session_lc.RUNNING, removed: session_lc.REMOVED, unsure: session_lc.UNKNOWN}

    report = session_lc.release_for_close(
        ws["id"], outcome="finished", running_check=lambda r: states[r["id"]], env=env,
        tickets=[{"provider": "github", "id": "7"}],
    )
    assert sorted(report.destroyed) == sorted([stopped, removed, unsure])
    assert report.unlinked == [running]
    for sid in (stopped, removed, unsure):
        assert query.read_session(sid) is None
    rec = query.read_session(running)
    assert rec is not None and "workstream_id" not in rec and "role" not in rec

    by_type: dict[str, list[dict[str, Any]]] = {}
    for e in events(state_root):
        by_type.setdefault(e["type"], []).append(e)
    destroyed = {e["session_id"]: e for e in by_type["session.destroyed"]}
    assert destroyed[stopped]["transcript_path"] == "/t/stopped.jsonl"
    assert destroyed[removed]["transcript_gap"] == "unsupported"
    assert destroyed[unsure]["transcript_gap"] == "unsupported"
    assert destroyed[stopped]["tickets"] == [{"provider": "github", "id": "7"}]
    assert {e["session_id"] for e in by_type["session.unlinked"]} == {running}
    assert all(e["reason"] == "finished" for e in by_type["session.unlinked"])


def test_release_keeps_the_caller_and_alerted_sessions_when_their_state_is_unknown(
    env: LifecycleEnv, worktree: Path, ws: dict[str, Any]
) -> None:
    caller = _linked(env, worktree, ws, "claude", "printing", "lead")
    asking = _linked(env, worktree, ws, "opencode", "ses_asking")
    attention.raise_session(asking, cause="question", request="Which DB?", env=env)

    report = session_lc.release_for_close(
        ws["id"], outcome="finished", running_check=lambda r: session_lc.UNKNOWN, env=env, caller_id=caller
    )

    assert report.unlinked == [caller] and report.kept == [asking] and report.destroyed == []
    assert query.read_session(caller) is not None and query.read_session(asking) is not None


def test_release_keeps_the_finished_cwd_until_the_session_links_again(
    env: LifecycleEnv, worktree: Path, ws: dict[str, Any], tmp_path: Path
) -> None:
    sid = _linked(env, worktree, ws, "claude", "stays", "lead")
    session_lc.release_for_close(ws["id"], outcome="finished", running_check=lambda r: session_lc.RUNNING, env=env)
    elsewhere = tmp_path / "subagents"
    elsewhere.mkdir()
    session_lc.start(facts("claude", "stays", elsewhere), env=env)
    rec = query.read_session(sid)
    assert rec is not None and rec["cwd"] == str(elsewhere) and rec["finished_cwd"] == str(worktree)

    session_lc.link(sid, ws["id"], "lead", reason="takeover", env=env)
    relinked = query.read_session(sid)
    assert relinked is not None and "finished_cwd" not in relinked


def test_unlink_for_purpose_keeps_following_the_cwd(env: LifecycleEnv, worktree: Path, ws: dict[str, Any]) -> None:
    sid = _linked(env, worktree, ws, "claude", "talker", "helper")
    session_lc.set_purpose(sid, "talk", source="user", env=env)
    rec = query.read_session(sid)
    assert rec is not None and "workstream_id" not in rec and "finished_cwd" not in rec


def test_unlinked_session_with_open_alert_survives_end(env: LifecycleEnv, worktree: Path) -> None:
    session_lc.start(facts("claude", "asker", worktree), env=env)
    attention.raise_session("claude-asker", cause="question", request="Which DB?", env=env)
    session_lc.end("claude-asker", reason="unknown", env=env)
    rec = query.read_session("claude-asker")
    assert rec is not None and rec["state"] == "ended" and attention.open_entries(rec)
    assert sweep.run(running_check=lambda r: session_lc.NOT_RUNNING, env=env).destroyed == []

    session_lc.start(facts("claude", "quiet", worktree), env=env)
    session_lc.end("claude-quiet", reason="exit", env=env)
    assert query.read_session("claude-quiet") is None


def test_exit_clears_alerts_and_linked_session_only_ends(env: LifecycleEnv, worktree: Path, ws: dict[str, Any]) -> None:
    sid = _linked(env, worktree, ws, "claude", "l1", "lead")
    attention.raise_session(sid, cause="permission", request="Allow Bash?", env=env)
    session_lc.end(sid, reason="exit", env=env)
    rec = query.read_session(sid)
    assert rec is not None and rec["state"] == "ended" and rec["end_reason"] == "exit"
    assert attention.open_entries(rec) == []
    assert rec["workstream_id"] == ws["id"]


# --- AC4: reconciliation and takeover -------------------------------------------------------------


def test_reconcile_reopens_clears_alerts_and_updates_activity(
    env: LifecycleEnv, worktree: Path, ws: dict[str, Any], state_root: Path
) -> None:
    sid = _linked(env, worktree, ws, "opencode", "ses_1", "lead")
    entry = attention.raise_session(sid, cause="question", request="Ship it?", env=env)
    session_lc.end(sid, reason="unknown", env=env)

    result = session_lc.reconcile(sid, env=env, clear_attention=True)
    rec = result.record
    assert result.reopened and rec["state"] == "open" and "end_reason" not in rec
    assert rec["activity"]["value"] == "working"
    assert attention.open_entries(rec) == []
    assert result.messages[0] == f"role: lead (workstream {ws['id']})"
    closed = [e for e in events(state_root) if e["type"] == "attention.closed"]
    assert [e["wait_id"] for e in closed] == [entry["wait_id"]]


def test_reconcile_with_attn_keeps_alerts(env: LifecycleEnv, worktree: Path) -> None:
    session_lc.start(facts("claude", "a", worktree), env=env)
    attention.raise_session("claude-a", cause="question", request="?", env=env)
    result = session_lc.reconcile("claude-a", env=env, clear_attention=False)
    assert len(attention.open_entries(result.record)) == 1


def test_takeover_keeps_old_lead_until_successor_links_then_demotes(
    env: LifecycleEnv, worktree: Path, ws: dict[str, Any], clock: Clock
) -> None:
    old = _linked(env, worktree, ws, "claude", "old", "lead")
    attention.raise_session(old, cause="question", request="still there?", env=env)
    clock.advance(5)

    [replaced] = lead.begin_takeover(ws["id"], env=env)
    assert replaced["id"] == old
    rec = query.read_session(old)
    assert rec is not None
    assert (rec["state"], rec["end_reason"], rec["role"]) == ("ended", "replaced", "lead")
    assert attention.open_entries(rec) == []

    session_lc.prepare_launch(worktree, tool="opencode", workstream_id=ws["id"], role="lead", purpose="implement", env=env)
    new = session_lc.start_from_pending(facts("opencode", "ses_new", worktree), env=env)
    assert new.record["role"] == "lead"
    old_rec = query.read_session(old)
    assert old_rec is not None and old_rec["role"] == "helper"
    assert [r["id"] for r in lead.leads_of(ws["id"], env)] == ["opencode-ses_new"]

    resumed = session_lc.reconcile(old, env=env, clear_attention=True)
    assert resumed.demoted
    assert any("now a helper" in m for m in resumed.messages)


def test_lead_check_takes_role_from_stopped_lead_and_asks_when_unsure(
    env: LifecycleEnv, worktree: Path, ws: dict[str, Any]
) -> None:
    old = _linked(env, worktree, ws, "claude", "old", "lead")
    session_lc.start(facts("claude", "me", worktree), env=env)

    unsure = lead.check(ws["id"], caller_session_id="claude-me", running_check=lambda r: session_lc.UNKNOWN, env=env)
    assert unsure.outcome == "ask" and unsure.message == lead.ASK_RESUME
    unattended = lead.check(
        ws["id"], caller_session_id="claude-me", running_check=lambda r: session_lc.UNKNOWN, env=env, unattended=True
    )
    assert unattended.outcome == "stopped"
    running = lead.check(ws["id"], caller_session_id="claude-me", running_check=lambda r: session_lc.RUNNING, env=env)
    assert running.outcome == "running"

    took = lead.check(ws["id"], caller_session_id="claude-me", running_check=lambda r: session_lc.NOT_RUNNING, env=env)
    assert took.outcome == "took" and took.lead_id == old
    me = query.read_session("claude-me")
    assert me is not None and me["role"] == "lead" and me["workstream_id"] == ws["id"]
    old_rec = query.read_session(old)
    assert old_rec is not None and old_rec["role"] == "helper"


def test_talk_purpose_unlinks_but_agent_guess_never_overrides_user(
    env: LifecycleEnv, worktree: Path, ws: dict[str, Any]
) -> None:
    sid = _linked(env, worktree, ws, "claude", "t", "helper")
    rec = session_lc.set_purpose(sid, "talk", source="user", env=env)
    assert rec["purpose"] == "talk" and "workstream_id" not in rec
    rec = session_lc.set_purpose(sid, "implement", source="agent", env=env)
    assert rec["purpose"] == "talk"


def test_agent_governor_purpose_unlinks_a_linked_session(
    env: LifecycleEnv, worktree: Path, ws: dict[str, Any]
) -> None:
    sid = _linked(env, worktree, ws, "claude", "gov-agent", "helper")
    rec = session_lc.set_purpose(sid, "governor", source="agent", env=env)
    assert rec["purpose"] == "governor" and rec["purpose_source"] == "agent"
    assert "workstream_id" not in rec and "role" not in rec


# --- /clear and fork carry-over ------------------------------------------------------------------


def test_clear_carries_link_to_new_record_and_demotes_old_lead(env: LifecycleEnv, worktree: Path, ws: dict[str, Any]) -> None:
    session_lc.start(
        facts("claude", "before", worktree, pid=4242, process_started_at="Mon Nov 30 10:00:00 2026"),
        env=env,
        declaration={"workstream_id": ws["id"], "role": "lead", "purpose": "implement", "purpose_source": "launcher"},
    )
    session_lc.end("claude-before", reason="clear", env=env, destroy_unlinked=False)
    result = session_lc.start_after_clear(facts("claude", "after", worktree, pid=4242, entry="clear"), env=env)
    new = result.record
    assert new["previous_id"] == "claude-before"
    assert (new["workstream_id"], new["role"], new["purpose"]) == (ws["id"], "lead", "implement")
    old = query.read_session("claude-before")
    assert old is not None and old["state"] == "ended" and old["end_reason"] == "clear" and old["role"] == "helper"


def test_clear_on_unlinked_session_keeps_only_talk_purpose(env: LifecycleEnv, worktree: Path) -> None:
    session_lc.start(facts("claude", "t1", worktree, pid=77), env=env)
    session_lc.set_purpose("claude-t1", "talk", source="user", env=env)
    result = session_lc.start_after_clear(facts("claude", "t2", worktree, pid=77, entry="clear"), env=env)
    assert result.record["purpose"] == "talk" and "workstream_id" not in result.record
    assert query.read_session("claude-t1") is None

    unmatched = session_lc.start_after_clear(facts("claude", "t3", worktree, pid=99, entry="clear"), env=env)
    assert "purpose" not in unmatched.record and "previous_id" not in unmatched.record


def test_clear_on_unlinked_session_keeps_the_walkthrough_purpose(env: LifecycleEnv, worktree: Path) -> None:
    session_lc.start(facts("claude", "w1", worktree, pid=78), env=env)
    session_lc.set_purpose("claude-w1", "walkthrough", source="agent", env=env)
    result = session_lc.start_after_clear(facts("claude", "w2", worktree, pid=78, entry="clear"), env=env)
    assert result.record["purpose"] == "walkthrough"


def test_fork_of_linked_session_is_a_helper(env: LifecycleEnv, worktree: Path, ws: dict[str, Any]) -> None:
    _linked(env, worktree, ws, "claude", "orig", "lead")
    forked = session_lc.start_fork(facts("claude", "fork1", worktree, previous_native_id="orig", entry="fork"), env=env)
    assert forked.record["role"] == "helper" and forked.record["workstream_id"] == ws["id"]
    orig = query.read_session("claude-orig")
    assert orig is not None and orig["role"] == "lead"
