"""`fovea-hook` Claude events and the `fovea phase` / `fovea session` CLI (ADR-0004, ADR-0005, ADR-0010)."""

from __future__ import annotations

import io
import json
import os
import signal
import subprocess
from pathlib import Path
from typing import Any

import pytest

from conftest import stub_landing
from fovea import cli, hook
from fovea.adapters.exec import CommandResult
from fovea.adapters.forge import github as forge
from fovea.commands import session as cmd_session
from fovea.contracts import AgentSessionFacts, PrFacts, StopResult
from fovea.lifecycle import attention
from fovea.lifecycle import pr as pr_lc
from fovea.lifecycle import reviews as reviews_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.ui import tags


def run_hook(event: str, payload: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> str:
    rc = hook.main([event], stdin=io.StringIO(json.dumps(payload)), os_env=dict(os.environ))
    assert rc == 0
    return capsys.readouterr().out


def events(kind: str | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for f in sorted(paths.telemetry_log_dir().glob("*.jsonl")):
        out.extend(json.loads(line) for line in f.read_text(encoding="utf-8").splitlines())
    return [e for e in out if kind is None or e["type"] == kind]


@pytest.fixture
def ws(state_root: Path, worktree: Path) -> dict[str, Any]:
    return workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7"}], branch="Is7-add-widget",
        origin="ticket", env=LifecycleEnv(),
    )


def claude_process_file(native_id: str, pid: int) -> None:
    sessions = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    (sessions / f"{pid}.json").write_text(
        json.dumps({"pid": pid, "sessionId": native_id, "procStart": "Mon Nov 30 10:00:00 2026"}), encoding="utf-8"
    )


def test_session_start_consumes_pending_launch_and_reports_session_id(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session_lc.prepare_launch(
        worktree, tool="claude", workstream_id=ws["id"], role="lead", purpose="implement", env=LifecycleEnv()
    )
    out = run_hook("SessionStart", {"session_id": "c1", "cwd": str(worktree), "source": "startup",
                                    "transcript_path": "/t/c1.jsonl"}, capsys)
    context = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert context.splitlines()[0] == "session_id: claude-c1"
    assert f"role: lead (workstream {ws['id']})" in context
    rec = query.read_session("claude-c1")
    assert rec is not None and rec["transcript_path"] == "/t/c1.jsonl" and rec["purpose"] == "implement"
    [linked] = events("session.linked")
    assert linked["reason"] == "declared" and linked["role"] == "lead"


def test_permission_prompt_reply_and_stop_cycle(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = {"session_id": "c2", "cwd": str(worktree)}
    run_hook("SessionStart", {**base, "source": "startup"}, capsys)
    run_hook("PermissionRequest", {**base, "tool_name": "Bash", "tool_input": {"command": "rm -rf /"}}, capsys)
    run_hook("Notification", {**base, "notification_type": "permission_prompt", "message": "needs permission"}, capsys)
    rec = query.read_session("claude-c2")
    assert rec is not None
    [entry] = attention.open_entries(rec)
    assert entry["cause"] == "permission" and entry["request"] == "Allow Bash?"
    assert "rm -rf" not in json.dumps(rec)
    assert rec["activity"]["value"] == "waiting"

    run_hook("UserPromptSubmit", {**base, "prompt": "yes"}, capsys)
    rec = query.read_session("claude-c2")
    assert rec is not None and attention.open_entries(rec) == [] and rec["activity"]["value"] == "working"
    [opened] = events("attention.opened")
    [closed] = events("attention.closed")
    assert opened["wait_id"] == closed["wait_id"] == entry["wait_id"]
    assert closed["cleared_by"] == "reply"

    run_hook("Stop", base, capsys)
    rec = query.read_session("claude-c2")
    assert rec is not None and rec["activity"]["value"] == "idle"

    run_hook("Notification", {**base, "notification_type": "idle_prompt", "message": "waiting for input"}, capsys)
    rec = query.read_session("claude-c2")
    assert rec is not None and attention.open_entries(rec) == [] and rec["activity"]["value"] == "waiting"


def test_an_answered_dialog_clears_its_alerts_at_once(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = {"session_id": "c9", "cwd": str(worktree)}
    run_hook("SessionStart", {**base, "source": "startup"}, capsys)
    attention.raise_session("claude-c9", cause="question", request="Which one?", env=LifecycleEnv())
    attention.raise_session("claude-c9", cause="quota", request="Low", env=LifecycleEnv())
    run_hook("PermissionRequest", {**base, "tool_name": "AskUserQuestion"}, capsys)

    run_hook("PostToolUse", {**base, "tool_name": "AskUserQuestion"}, capsys)

    rec = query.read_session("claude-c9")
    assert rec is not None and rec["activity"]["value"] == "working"
    assert [e["cause"] for e in attention.open_entries(rec)] == ["quota"]
    assert {e["cleared_by"] for e in events("attention.closed")} == {"reply"}


def test_only_dialog_tools_report_their_completion() -> None:
    root = Path(__file__).parents[1]
    hooks = json.loads((root / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    [group] = hooks["PostToolUse"]
    assert group["matcher"] == "AskUserQuestion|ExitPlanMode"
    assert [h["command"] for h in group["hooks"]] == ["fovea-hook PostToolUse"]


def test_non_dialog_post_tool_use_leaves_open_alerts_alone(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = {"session_id": "c10", "cwd": str(worktree)}
    run_hook("SessionStart", {**base, "source": "startup"}, capsys)
    attention.raise_session("claude-c10", cause="question", request="Which one?", env=LifecycleEnv())

    run_hook("PostToolUse", {**base, "tool_name": "Bash"}, capsys)

    rec = query.read_session("claude-c10")
    assert rec is not None and [e["cause"] for e in attention.open_entries(rec)] == ["question"]
    assert events("attention.closed") == []


def test_end_then_resume_reopens_and_keeps_link(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session_lc.prepare_launch(worktree, tool="claude", workstream_id=ws["id"], role="lead", env=LifecycleEnv())
    base = {"session_id": "c3", "cwd": str(worktree)}
    run_hook("SessionStart", {**base, "source": "startup"}, capsys)
    run_hook("SessionEnd", {**base, "reason": "prompt_input_exit"}, capsys)
    rec = query.read_session("claude-c3")
    assert rec is not None and (rec["state"], rec["end_reason"]) == ("ended", "exit")

    out = run_hook("SessionStart", {**base, "source": "resume"}, capsys)
    assert "session_id: claude-c3" in out
    rec = query.read_session("claude-c3")
    assert rec is not None and rec["state"] == "open" and rec["role"] == "lead" and rec["workstream_id"] == ws["id"]


def test_clear_matched_by_process_carries_lead(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session_lc.prepare_launch(worktree, tool="claude", workstream_id=ws["id"], role="lead", env=LifecycleEnv())
    claude_process_file("old", 31337)
    run_hook("SessionStart", {"session_id": "old", "cwd": str(worktree), "source": "startup"}, capsys)
    run_hook("SessionEnd", {"session_id": "old", "cwd": str(worktree), "reason": "clear"}, capsys)
    claude_process_file("new", 31337)
    out = run_hook("SessionStart", {"session_id": "new", "cwd": str(worktree), "source": "clear"}, capsys)
    assert "session_id: claude-new" in out
    new = query.read_session("claude-new")
    old = query.read_session("claude-old")
    assert new is not None and old is not None
    assert new["previous_id"] == "claude-old" and new["role"] == "lead"
    assert old["role"] == "helper" and old["end_reason"] == "clear"


def test_hook_without_session_record_creates_unlinked_and_never_fails(
    ws: dict[str, Any], state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_hook("UserPromptSubmit", {"session_id": "late", "cwd": str(worktree)}, capsys)
    rec = query.read_session("claude-late")
    assert rec is not None and "workstream_id" not in rec

    pending = session_lc.prepare_launch(worktree, tool="claude", workstream_id=ws["id"], role="lead", env=LifecycleEnv())
    run_hook("SessionEnd", {"session_id": "end-first", "cwd": str(worktree), "reason": "other"}, capsys)
    ended = query.read_session("claude-end-first")
    assert ended is not None and ended["state"] == "ended" and ended["end_reason"] == "unknown"
    assert "workstream_id" not in ended and "purpose" not in ended
    assert pending.is_file()

    run_hook(
        "SessionEnd",
        {"session_id": "exit-first", "cwd": str(worktree), "reason": "prompt_input_exit", "transcript_path": "/t/x.jsonl"},
        capsys,
    )
    assert query.read_session("claude-exit-first") is None
    assert any(e["session_id"] == "claude-exit-first" and e.get("transcript_path") == "/t/x.jsonl" for e in events("session.destroyed"))

    assert hook.main(["Stop"], stdin=io.StringIO("not json"), os_env=dict(os.environ)) == 0
    assert hook.main(["Bogus"], stdin=io.StringIO("{}"), os_env=dict(os.environ)) == 0


def _phase(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    rc = cli.main(["phase", *args])
    out = capsys.readouterr()
    return rc, out.out + out.err


def test_phase_stage_and_review_transitions(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session_lc.start_from_pending(
        AgentSessionFacts(tool="opencode", native_id="ses_1", cwd=str(worktree)), env=LifecycleEnv()
    )
    common = ("--session", "opencode-ses_1", "--dir", str(worktree))
    rc, out = _phase(capsys, "WIP", *common)
    assert rc == 0 and out.splitlines()[0] == "session_id: opencode-ses_1"
    read = query.read_workstream(worktree)
    assert read is not None and read.record["stage"] == "wip"

    assert _phase(capsys, "--plan-reviews", *common)[0] == 0
    read = query.read_workstream(worktree)
    assert read is not None
    assert [(r["source"], r["status"]) for r in read.record["reviews"]] == [("github", "planned"), ("local", "planned")]
    assert read.record["stage"] == "wip"

    assert _phase(capsys, "--review", "L", "1", *common)[0] == 0
    assert _phase(capsys, "--review", "L", "next", *common)[0] == 0
    assert _phase(capsys, "--review", "L", "ok", *common)[0] == 0
    read = query.read_workstream(worktree)
    assert read is not None and read.record["stage"] == "review"
    local = next(r for r in read.record["reviews"] if r["source"] == "local")
    assert (local["status"], local["round"]) == ("accepted", 2)
    changes = [(e["change"], e.get("round")) for e in events("review.state")]
    assert ("round_started", 1) in changes and ("round_started", 2) in changes and ("accepted", 2) in changes

    rc, out = _phase(capsys, "DONE", *common)
    assert rc == 1 and "unknown stage" in out


def test_phase_attn_and_ok_affect_only_the_asking_session(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = LifecycleEnv()
    for native in ("a", "b"):
        session_lc.start(AgentSessionFacts(tool="claude", native_id=native, cwd=str(worktree)), env=env)
    before_b = query.read_session("claude-b")

    rc, out = _phase(capsys, "--attn", "--request", "Which schema?", "--session", "claude-a", "--dir", str(worktree))
    assert rc == 0 and "attention:" in out
    a = query.read_session("claude-a")
    assert a is not None
    [entry] = attention.open_entries(a)
    assert entry["cause"] == "question" and entry["request"] == "Which schema?"
    assert query.read_session("claude-b") == before_b

    rc, out = _phase(capsys, "--ok", "--session", "claude-a", "--dir", str(worktree))
    assert rc == 0
    a = query.read_session("claude-a")
    assert a is not None and attention.open_entries(a) == []
    [opened] = events("attention.opened")
    [closed] = events("attention.closed")
    assert opened["wait_id"] == closed["wait_id"]
    assert query.read_session("claude-b") == before_b


def test_phase_ok_preserves_ended_session(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = LifecycleEnv(clock=lambda: "2026-01-01T00:00:00Z")
    session_lc.start(AgentSessionFacts(tool="claude", native_id="a", cwd=str(worktree)), env=env)
    alert = attention.raise_session("claude-a", cause="question", request="Which schema?", env=env)
    session_lc.set_activity("claude-a", "idle", env=env)
    ended = session_lc.end("claude-a", reason="unknown", env=env)
    assert ended is not None and attention.open_entries(ended) == [alert]

    rc, _ = _phase(capsys, "--ok", "--session", "claude-a", "--dir", str(worktree))

    assert rc == 0
    record = query.read_session("claude-a")
    assert record is not None and attention.open_entries(record) == []
    assert record["activity"] == ended["activity"]
    assert record["state"] == "ended"
    assert record["end_reason"] == "unknown"
    [closed] = events("attention.closed")
    assert closed["wait_id"] == alert["wait_id"]
    assert (closed["cleared_by"], closed["resolution"]) == ("reply", "answered")


def test_phase_ok_with_workstream_reopens_ended_session(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = LifecycleEnv()
    session_lc.start(AgentSessionFacts(tool="claude", native_id="a", cwd=str(worktree)), env=env)
    assert session_lc.end("claude-a", reason="unknown", env=env) is not None
    attention.raise_workstream(worktree, cause="auth", request="gh auth login", env=env)

    rc, out = _phase(
        capsys, "--ok", "--workstream", ws["id"], "--session", "claude-a", "--dir", str(worktree)
    )

    assert rc == 0 and "cleared 1 workstream alert" in out
    record = query.read_session("claude-a")
    assert record is not None and record["state"] == "open"
    assert record["activity"]["value"] == "working"
    assert "end_reason" not in record


@pytest.mark.parametrize("request_args", [(), ("--request", "  ")])
def test_phase_attn_without_request_is_rejected(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], request_args: tuple[str, ...]
) -> None:
    session_lc.start(AgentSessionFacts(tool="claude", native_id="a", cwd=str(worktree)), env=LifecycleEnv())
    rc, out = _phase(capsys, "--attn", *request_args, "--session", "claude-a", "--dir", str(worktree))
    assert rc == 1 and "--attn needs --request" in out
    a = query.read_session("claude-a")
    assert a is not None and attention.open_entries(a) == []
    assert events("attention.opened") == []


def test_phase_review_ok_without_a_started_round_is_rejected(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session_lc.start(AgentSessionFacts(tool="claude", native_id="a", cwd=str(worktree)), env=LifecycleEnv())
    common = ("--session", "claude-a", "--dir", str(worktree))
    assert _phase(capsys, "--plan-reviews", *common)[0] == 0
    rc, out = _phase(capsys, "--review", "G", "ok", *common)
    assert rc == 1 and "no github round started" in out
    read = query.read_workstream(worktree)
    assert read is not None
    github = next(r for r in read.record["reviews"] if r["source"] == "github")
    assert (github["status"], github["round"]) == ("planned", 0)
    assert all(e["change"] != "accepted" for e in events("review.state"))

    assert _phase(capsys, "--review", "G", "1", *common)[0] == 0
    assert _phase(capsys, "--review", "G", "ok", *common)[0] == 0
    read = query.read_workstream(worktree)
    assert read is not None
    github = next(r for r in read.record["reviews"] if r["source"] == "github")
    assert (github["status"], github["round"]) == ("accepted", 1)

    rc, out = _phase(capsys, "--review", "G", "ok", *common)
    assert rc == 1 and "no github round started" in out
    assert _phase(capsys, "--review", "G", "next", *common)[0] == 0
    assert _phase(capsys, "--review", "G", "-", *common)[0] == 0
    rc, out = _phase(capsys, "--review", "G", "ok", *common)
    assert rc == 1 and "no github round started" in out
    accepted = [e for e in events("review.state") if e["change"] == "accepted"]
    assert len(accepted) == 1


def test_phase_review_round_zero_is_rejected(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session_lc.start(AgentSessionFacts(tool="claude", native_id="a", cwd=str(worktree)), env=LifecycleEnv())
    common = ("--session", "claude-a", "--dir", str(worktree))
    assert _phase(capsys, "--plan-reviews", *common)[0] == 0
    rc, out = _phase(capsys, "--review", "G", "0", *common)
    assert rc == 1 and "round must be 1 or more" in out
    read = query.read_workstream(worktree)
    assert read is not None
    github = next(r for r in read.record["reviews"] if r["source"] == "github")
    assert (github["status"], github["round"]) == ("planned", 0)


def test_phase_source_only_review_targets_the_sole_named_entry(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session_lc.start(AgentSessionFacts(tool="claude", native_id="a", cwd=str(worktree)), env=LifecycleEnv())
    common = ("--session", "claude-a", "--dir", str(worktree))
    reviews_lc.plan(worktree, [("github", "copilot")], env=LifecycleEnv())
    assert _phase(capsys, "--review", "G", "next", *common)[0] == 0
    assert _phase(capsys, "--review", "G", "ok", *common)[0] == 0
    read = query.read_workstream(worktree)
    assert read is not None
    github = [r for r in read.record["reviews"] if r["source"] == "github"]
    assert [(r.get("reviewer"), r["status"], r["round"]) for r in github] == [("copilot", "accepted", 1)]


def test_phase_source_only_review_applies_to_every_named_entry(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session_lc.start(AgentSessionFacts(tool="claude", native_id="a", cwd=str(worktree)), env=LifecycleEnv())
    common = ("--session", "claude-a", "--dir", str(worktree))
    reviews_lc.plan(worktree, [("github", "copilot"), ("github", "coderabbit")], env=LifecycleEnv())
    assert _phase(capsys, "--review", "G", "next", *common)[0] == 0
    assert _phase(capsys, "--review", "G", "ok", *common)[0] == 0
    read = query.read_workstream(worktree)
    assert read is not None
    github = sorted(
        (r.get("reviewer"), r["status"], r["round"]) for r in read.record["reviews"] if r["source"] == "github"
    )
    assert github == [("coderabbit", "accepted", 1), ("copilot", "accepted", 1)]
    accepted = sorted(e.get("reviewer") for e in events("review.state") if e["change"] == "accepted")
    assert accepted == ["coderabbit", "copilot"]


def test_phase_source_only_ok_rejected_unless_every_entry_is_running(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session_lc.start(AgentSessionFacts(tool="claude", native_id="a", cwd=str(worktree)), env=LifecycleEnv())
    common = ("--session", "claude-a", "--dir", str(worktree))
    reviews_lc.plan(worktree, [("github", "copilot"), ("github", "coderabbit")], env=LifecycleEnv())
    assert _phase(capsys, "--review", "G", "1", "--reviewer", "copilot", *common)[0] == 0
    rc, out = _phase(capsys, "--review", "G", "ok", *common)
    assert rc == 1 and "no github round started" in out
    read = query.read_workstream(worktree)
    assert read is not None
    assert all(r["status"] != "accepted" for r in read.record["reviews"])


def test_phase_ok_workstream_clears_workstream_alerts(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    attention.raise_workstream(worktree, cause="auth", request="gh auth login", env=LifecycleEnv())
    rc, out = _phase(capsys, "--ok", "--workstream", ws["id"], "--dir", str(worktree))
    assert rc == 0 and "cleared 1 workstream alert" in out
    read = query.read_workstream(worktree)
    assert read is not None and attention.open_entries(read.record) == []


def test_stage_change_clears_workstream_alerts_and_resets_reviews(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = LifecycleEnv()
    from fovea.lifecycle import reviews

    reviews.transition(worktree, "local", "start", env=env)
    attention.raise_workstream(worktree, cause="review-stalled", request="local review stalled", env=env,
                               subject={"source": "github"})
    reviews.set_stage(worktree, "wip", env=env)
    read = query.read_workstream(worktree)
    assert read is not None
    assert attention.open_entries(read.record) == []
    assert [(r["status"], r["round"]) for r in read.record["reviews"]] == [("planned", 1)]


def test_phase_without_identifiable_session_fails_with_guidance(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = _phase(capsys, "WIP", "--tool", "claude", "--dir", str(worktree))
    assert rc == 1 and "pass --session" in out


def test_session_show_lead_check_and_dismiss(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    session_lc.start(AgentSessionFacts(tool="claude", native_id="me", cwd=str(worktree)), env=env)
    assert cli.main(["session", "show", "--session", "claude-me", "--dir", str(worktree)]) == 0
    assert "session_id: claude-me" in capsys.readouterr().out

    monkeypatch.setattr("fovea.adapters.agent.claude.background_session_ids", lambda run=None: set())
    rc = cli.main(["session", "lead-check", "--session", "claude-me", "--dir", str(worktree), "--unattended"])
    out = capsys.readouterr().out
    assert rc == 3 and "lead-check: stopped" in out

    session_lc.start(AgentSessionFacts(tool="claude", native_id="gone", cwd=str(worktree)), env=env)
    assert cli.main(["dismiss", "claude-gone"]) == 0
    assert query.read_session("claude-gone") is None


class _FakeTty(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_dismiss_cascade_claude_rm_then_sigterm_and_pid_reuse_guard(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    decl = {"workstream_id": ws["id"], "role": "helper", "purpose_source": "launcher"}

    # 1. `claude rm` stops a running background session; SIGTERM is not needed.
    session_lc.start(
        AgentSessionFacts(tool="claude", native_id="bg-1", cwd=str(worktree), pid=4100,
                          process_started_at="Mon Nov 30 10:00:00 2026"),
        env=env, declaration=decl,
    )
    attention.raise_session("claude-bg-1", cause="question", request="Proceed?", env=env)
    alive = {4100, 4200, 4300}
    bg_live = {"bg-1"}
    signals: list[tuple[int, int]] = []
    monkeypatch.setattr("fovea.adapters.agent.claude.pid_alive", lambda p: p in alive)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    def fake_run(argv: list[str], **_: Any) -> CommandResult:
        if argv == ["claude", "agents", "--json"]:
            return CommandResult(0, json.dumps([{"sessionId": s} for s in bg_live]), "")
        if argv == ["claude", "rm", "bg-1"]:
            bg_live.discard("bg-1")
            alive.discard(4100)
            return CommandResult(0, "", "")
        if argv[:2] == ["claude", "rm"]:
            return CommandResult(1, "", "No session matching")
        if argv[:3] == ["ps", "-o", "lstart="]:
            pid = int(argv[-1])
            start = "Tue Dec  1 09:00:00 2026\n" if pid == 4300 else "Mon Nov 30 10:00:00 2026\n"
            return CommandResult(0, start, "")
        raise AssertionError(f"unexpected {argv}")

    def fake_kill(pid: int, sig: int) -> None:
        signals.append((pid, sig))
        if sig == signal.SIGTERM:
            alive.discard(pid)

    monkeypatch.setattr("fovea.adapters.agent.claude.ex.run", fake_run)
    monkeypatch.setattr("fovea.adapters.agent.claude.os.kill", fake_kill)

    assert cli.main(["dismiss", "claude-bg-1"]) == 0
    out = capsys.readouterr().out
    assert "dismissed: claude-bg-1 (1 alert(s) cleared)" in out
    assert query.read_session("claude-bg-1") is None
    assert signals == []

    # 2. `claude rm` fails on an interactive session -> verified-PID SIGTERM stops it.
    session_lc.start(
        AgentSessionFacts(tool="claude", native_id="int-1", cwd=str(worktree), pid=4200,
                          process_started_at="Mon Nov 30 10:00:00 2026"),
        env=env, declaration=decl,
    )
    assert cli.main(["dismiss", "claude-int-1"]) == 0
    capsys.readouterr()
    assert query.read_session("claude-int-1") is None
    assert signals == [(4200, signal.SIGTERM)]

    # 3. Reused PID while session still reports running (`claude rm` fails): never signals the reused PID.
    signals.clear()
    bg_live.add("reused")
    session_lc.start(
        AgentSessionFacts(tool="claude", native_id="reused", cwd=str(worktree), pid=4300,
                          process_started_at="Mon Nov 30 10:00:00 2026"),
        env=env,
    )
    rc = cli.main(["dismiss", "claude-reused"])
    err = capsys.readouterr().err
    assert rc == 3 and "is running" in err
    assert signals == []
    assert query.read_session("claude-reused") is not None


def test_dismiss_never_kills_opencode_shared_server(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    session_lc.start(
        AgentSessionFacts(
            tool="opencode",
            native_id="ses_shared",
            cwd=str(worktree),
            pid=8888,
            process_started_at="Mon Nov 30 10:00:00 2026",
        ),
        env=env,
    )
    monkeypatch.setattr("fovea.adapters.agent.opencode.project_native_ids", lambda cwd, run=None: {"ses_shared"})
    monkeypatch.setattr("os.kill", lambda *_: (_ for _ in ()).throw(AssertionError("os.kill must not be called")))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    rc = cli.main(["dismiss", "opencode-ses_shared"])
    assert rc == 3
    assert "possibly running" in capsys.readouterr().err
    assert query.read_session("opencode-ses_shared") is not None

    assert cli.main(["dismiss", "opencode-ses_shared", "--force"]) == 0
    assert query.read_session("opencode-ses_shared") is None
    capsys.readouterr()


def test_dismiss_herdr_seam_short_circuits_agent_stop(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    session_lc.start(AgentSessionFacts(tool="claude", native_id="h1", cwd=str(worktree)), env=env)
    states = ["running", "not_running"]
    monkeypatch.setattr("fovea.commands.runtime.running_check", lambda caller="": (lambda rec: states.pop(0)))
    monkeypatch.setattr(
        "fovea.adapters.agent.claude.stop_session",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("agent stop should not run after herdr stop")),
    )
    monkeypatch.setattr(cmd_session, "_herdr_stop_seam", lambda rec: StopResult(stopped=True, method="herdr"))

    assert cli.main(["dismiss", "claude-h1"]) == 0
    assert "dismissed: claude-h1" in capsys.readouterr().out
    assert query.read_session("claude-h1") is None


def test_dismiss_manual_stop_prompt_and_recheck(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    monkeypatch.setattr(
        "fovea.adapters.agent.claude.stop_session", lambda *a, **kw: StopResult(stopped=False, detail="no_pid")
    )

    # 1. User declines manual stop -> exit 3, record preserved.
    session_lc.start(AgentSessionFacts(tool="claude", native_id="m1", cwd=str(worktree)), env=env)
    monkeypatch.setattr("fovea.commands.runtime.running_check", lambda caller="": (lambda rec: "running"))
    monkeypatch.setattr("sys.stdin", _FakeTty("n\n"))
    assert cli.main(["dismiss", "claude-m1"]) == 3
    assert "Stop it manually" in capsys.readouterr().err
    assert query.read_session("claude-m1") is not None

    # 2. User confirms `y`, but recheck finds session is STILL running -> exit 3, record preserved.
    monkeypatch.setattr("sys.stdin", _FakeTty("y\n"))
    assert cli.main(["dismiss", "claude-m1"]) == 3
    err = capsys.readouterr().err
    assert "still running" in err
    assert query.read_session("claude-m1") is not None

    # 3. User stops session and confirms `y`; fresh recheck sees `not_running` -> dismissed.
    checks = iter(["running", "running", "not_running"])
    monkeypatch.setattr("fovea.commands.runtime.running_check", lambda caller="": (lambda rec: next(checks)))
    monkeypatch.setattr("sys.stdin", _FakeTty("y\n"))
    assert cli.main(["dismiss", "claude-m1"]) == 0
    assert "dismissed: claude-m1" in capsys.readouterr().out
    assert query.read_session("claude-m1") is None

    # 4. OpenCode persisted session (`unknown` before and after manual TUI close): warns and dismisses on `y`.
    session_lc.start(AgentSessionFacts(tool="opencode", native_id="ses_m2", cwd=str(worktree)), env=env)
    monkeypatch.setattr("fovea.commands.runtime.running_check", lambda caller="": (lambda rec: "unknown"))
    monkeypatch.setattr("sys.stdin", _FakeTty("y\n"))
    assert cli.main(["dismiss", "opencode-ses_m2"]) == 0
    captured = capsys.readouterr()
    assert "warning: cannot verify" in captured.err
    assert "dismissed: opencode-ses_m2" in captured.out
    assert query.read_session("opencode-ses_m2") is None


def test_dismiss_does_not_auto_stop_calling_session(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    session_lc.start(
        AgentSessionFacts(tool="claude", native_id="self-1", cwd=str(worktree), pid=5050,
                          process_started_at="Mon Nov 30 10:00:00 2026"),
        env=env,
    )
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "self-1")
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    monkeypatch.setattr(
        "fovea.adapters.agent.claude.stop_session",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not stop calling session")),
    )
    assert cli.main(["dismiss", "claude-self-1"]) == 3
    assert "is running" in capsys.readouterr().err
    assert query.read_session("claude-self-1") is not None


def test_dismiss_guards_the_nearest_host_session_when_both_agents_are_in_env(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    session_lc.start(AgentSessionFacts(tool="opencode", native_id="ses_inner", cwd=str(worktree)), env=LifecycleEnv())
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "outer")
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_inner")
    monkeypatch.setattr("fovea.adapters.agent.detect._nearest_host", lambda *a: "opencode")
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert cli.main(["dismiss", "opencode-ses_inner"]) == 3
    assert "calling session" in capsys.readouterr().err
    assert query.read_session("opencode-ses_inner") is not None


def test_dismiss_explicit_session_guards_the_calling_session(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    session_lc.start(
        AgentSessionFacts(tool="claude", native_id="self-2", cwd=str(worktree), pid=5150,
                          process_started_at="Mon Nov 30 10:00:00 2026"),
        env=env,
    )
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)
    monkeypatch.setattr("sys.stdin", _FakeTty("y\n"))
    monkeypatch.setattr(
        "fovea.adapters.agent.claude.stop_session",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not stop calling session")),
    )
    assert cli.main(["dismiss", "claude-self-2", "--session", "claude-self-2"]) == 3
    err = capsys.readouterr().err
    assert "calling session" in err
    assert "Stop it manually" not in err
    assert query.read_session("claude-self-2") is not None


def test_dismiss_confirms_a_background_session_that_claude_rm_removed(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    session_lc.start(
        AgentSessionFacts(tool="claude", native_id="bgdone", cwd=str(worktree), pid=4500,
                          process_started_at="Mon Nov 30 10:00:00 2026"),
        env=env,
    )
    fetches = {"n": 0}

    def fake_run(argv: list[str], **_: Any) -> CommandResult:
        if argv == ["claude", "agents", "--json"]:
            fetches["n"] += 1
            listed = [{"sessionId": "bgdone"}] if fetches["n"] == 1 else []
            return CommandResult(0, json.dumps(listed), "")
        if argv[:2] == ["claude", "rm"]:
            return CommandResult(0, "", "")
        raise AssertionError(f"unexpected {argv}")

    monkeypatch.setattr("fovea.adapters.agent.claude.ex.run", fake_run)
    monkeypatch.setattr("fovea.adapters.agent.claude.pid_alive", lambda p: False)

    assert cli.main(["dismiss", "claude-bgdone"]) == 0
    assert "dismissed: claude-bgdone" in capsys.readouterr().out
    assert query.read_session("claude-bgdone") is None


def test_dismiss_manual_stop_prompt_names_the_stop_failure(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    session_lc.start(AgentSessionFacts(tool="claude", native_id="p1", cwd=str(worktree)), env=env)
    monkeypatch.setattr(
        "fovea.adapters.agent.claude.stop_session", lambda *a, **kw: StopResult(stopped=False, detail="permission_denied")
    )
    monkeypatch.setattr("fovea.commands.runtime.running_check", lambda caller="": (lambda rec: "running"))
    monkeypatch.setattr("sys.stdin", _FakeTty("n\n"))

    assert cli.main(["dismiss", "claude-p1"]) == 3
    assert "permission denied" in capsys.readouterr().err
    assert query.read_session("claude-p1") is not None


def test_dismiss_help_describes_the_stop_cascade(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as top:
        cli.main(["--help"])
    assert top.value.code == 0
    assert "Stop the session if needed, then destroy its record" in capsys.readouterr().out

    with pytest.raises(SystemExit) as own:
        cli.main(["dismiss", "--help"])
    assert own.value.code == 0
    assert "Skip the manual-stop prompt" in capsys.readouterr().out


def stub_pr_lookup(monkeypatch: pytest.MonkeyPatch, result: PrFacts | None | Exception) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    def find_pr(repo: str, branch: str, **_: Any) -> PrFacts | None:
        calls.append((repo, branch))
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr("fovea.adapters.worktree.git.repo_slug", lambda cwd, remote="origin": "acme/widgets")
    monkeypatch.setattr("fovea.adapters.forge.github.find_pr", find_pr)
    monkeypatch.setattr("fovea.adapters.agent.claude.background_session_ids", lambda run=None: set())
    stub_landing(monkeypatch)
    return calls


def test_finish_after_merge_refreshes_the_pr_and_closes_at_done(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    pr_lc.record_pr(worktree, number=35, state="open", env=env)
    reviews_lc.set_stage(worktree, "review", env=env)
    merged = PrFacts(number=35, state="merged", merged_at="2026-12-10T12:00:00Z")
    calls = stub_pr_lookup(monkeypatch, merged)

    assert cli.main(["finish", "--tool", "claude", "--dir", str(worktree)]) == 0

    assert calls == [("acme/widgets", "Is7-add-widget")]
    tail = [e for e in events() if e["type"] in ("workstream.stage", "workstream.closed")][-2:]
    assert [(e["type"], e.get("stage")) for e in tail] == [("workstream.stage", "done"), ("workstream.closed", "done")]
    closed = tail[1]
    assert closed["prs"] == [{"number": 35, "state": "merged", "merged_at": "2026-12-10T12:00:00Z"}]
    assert closed["pr_state"] == "refreshed"
    assert closed["title"] == "add widget"


def test_finish_with_an_earlier_pr_still_open_does_not_advance_to_done(
    ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    pr_lc.record_pr(worktree, number=40, state="open", env=env)
    pr_lc.record_pr(worktree, number=41, state="open", env=env)
    reviews_lc.set_stage(worktree, "review", env=env)
    stub_pr_lookup(monkeypatch, PrFacts(number=41, state="merged", merged_at="2026-12-10T12:00:00Z"))

    assert cli.main(["finish", "--tool", "claude", "--dir", str(worktree)]) == 0

    [closed] = events("workstream.closed")
    assert closed["stage"] == "review"
    assert [e for e in events("workstream.stage") if e.get("stage") == "done"] == []


def test_finish_when_pr_lookup_fails_closes_with_stale_cached_state(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    pr_lc.record_pr(worktree, number=36, state="open", env=env)
    reviews_lc.set_stage(worktree, "review", env=env)
    stub_pr_lookup(monkeypatch, forge.ForgeError("gh pr list failed: offline"))

    assert cli.main(["finish", "--tool", "claude", "--dir", str(worktree)]) == 0

    out = capsys.readouterr().out
    assert "warning: PR lookup failed" in out and f"closed: {ws['id']}" in out
    assert not (worktree / ".workstream.json").exists()
    [closed] = events("workstream.closed")
    assert closed["stage"] == "review" and closed["pr_state"] == "stale"
    assert closed["prs"] == [{"number": 36, "state": "open"}]
    assert events("workstream.stage") == []


@pytest.mark.parametrize("error", [
    FileNotFoundError("gh"),
    subprocess.TimeoutExpired(["gh"], 60),
    json.JSONDecodeError("bad", "", 0),
])
def test_finish_closes_stale_when_the_pr_lookup_cannot_run(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    stub_pr_lookup(monkeypatch, error)

    assert cli.main(["finish", "--tool", "claude", "--dir", str(worktree)]) == 0

    assert "warning: PR lookup failed" in capsys.readouterr().out
    assert not (worktree / ".workstream.json").exists()
    [closed] = events("workstream.closed")
    assert closed["pr_state"] == "stale"


def test_finish_without_a_branch_skips_the_lookup_and_closes_stale(
    state_root: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workstream_lc.create(worktree, slug="talk", tickets=[], branch="", origin="talk", env=LifecycleEnv())
    calls = stub_pr_lookup(monkeypatch, None)

    assert cli.main(["finish", "--tool", "claude", "--dir", str(worktree)]) == 0

    assert calls == []
    [closed] = events("workstream.closed")
    assert closed["pr_state"] == "stale"


def test_finish_when_lookup_finds_no_pr_marks_cached_prs_stale(
    ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr_lc.record_pr(worktree, number=37, state="open", env=LifecycleEnv())
    stub_pr_lookup(monkeypatch, None)

    assert cli.main(["finish", "--tool", "claude", "--dir", str(worktree)]) == 0

    [closed] = events("workstream.closed")
    assert closed["pr_state"] == "stale"
    assert closed["prs"] == [{"number": 37, "state": "open"}]


def test_closed_title_falls_back_to_the_ticket_title(
    state_root: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7", "title": "Add the widget"}],
        branch="Is7-add-widget", origin="ticket", env=env,
    )
    stub_pr_lookup(monkeypatch, None)

    assert cli.main(["finish", "--tool", "claude", "--dir", str(worktree)]) == 0

    [closed] = events("workstream.closed")
    assert closed["title"] == "Add the widget" and closed["pr_state"] == "refreshed"


def test_finish_closes_the_workstream_and_releases_its_sessions(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    stub_pr_lookup(monkeypatch, None)
    linked = {"workstream_id": ws["id"], "purpose_source": "launcher"}
    session_lc.start(AgentSessionFacts(tool="claude", native_id="me", cwd=str(worktree)), env=env,
                     declaration={**linked, "role": "lead"})
    session_lc.start(AgentSessionFacts(tool="claude", native_id="old", cwd=str(worktree)), env=env,
                     declaration={**linked, "role": "helper"})
    session_lc.end("claude-old", reason="exit", env=env)
    sessions = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    (sessions / f"{os.getpid()}.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "me"}), encoding="utf-8")

    rc = cli.main(["finish", "--session", "claude-me", "--dir", str(worktree)])

    out = capsys.readouterr().out
    assert rc == 0, out
    assert f"closed: {ws['id']}" in out and "destroyed: claude-old" in out and "unlinked: claude-me" in out
    assert not (worktree / ".workstream.json").exists() and query.read_index(ws["id"]) is None
    assert query.read_session("claude-old") is None
    me = query.read_session("claude-me")
    assert me is not None and "workstream_id" not in me
    assert [e["outcome"] for e in events("workstream.closed")] == ["finished"]


def test_finish_in_a_checkout_without_a_workstream_record_is_handed_back(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["finish", "--tool", "claude", "--dir", str(worktree)]) == 3
    assert "handoff=no-record" in capsys.readouterr().out


def test_a_job_forked_from_a_parked_session_takes_over_its_link(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session_lc.prepare_launch(
        worktree, tool="claude", workstream_id=ws["id"], role="lead", purpose="implement", env=LifecycleEnv()
    )
    run_hook("SessionStart", {"session_id": "parked", "cwd": str(worktree), "source": "startup"}, capsys)
    sessions = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    for data in (
        {"pid": os.getpid(), "sessionId": "parked", "kind": "interactive", "parkedJobId": "j1"},
        {"pid": os.getppid(), "sessionId": "job", "kind": "bg", "jobId": "j1"},
    ):
        (sessions / f"{data['pid']}.json").write_text(json.dumps(data), encoding="utf-8")

    run_hook("UserPromptSubmit", {"session_id": "job", "cwd": str(worktree)}, capsys)

    job, parked = query.read_session("claude-job"), query.read_session("claude-parked")
    assert job is not None and parked is not None
    assert (job["workstream_id"], job["role"], job["purpose"]) == (ws["id"], "lead", "implement")
    assert parked["role"] == "helper"


def test_a_prompt_in_the_job_answers_the_parked_alert_and_never_relinks_an_unlinked_job(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session_lc.prepare_launch(worktree, tool="claude", workstream_id=ws["id"], role="lead", env=LifecycleEnv())
    run_hook("SessionStart", {"session_id": "parked", "cwd": str(worktree), "source": "startup"}, capsys)
    run_hook("PermissionRequest", {"session_id": "parked", "cwd": str(worktree), "tool_name": "Bash"}, capsys)
    assert tags.open_attention(query.read_session("claude-parked") or {})
    sessions = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    for data in (
        {"pid": os.getpid(), "sessionId": "parked", "kind": "interactive", "parkedJobId": "j1"},
        {"pid": os.getppid(), "sessionId": "job", "kind": "bg", "jobId": "j1"},
    ):
        (sessions / f"{data['pid']}.json").write_text(json.dumps(data), encoding="utf-8")

    run_hook("UserPromptSubmit", {"session_id": "job", "cwd": str(worktree)}, capsys)

    assert not tags.open_attention(query.read_session("claude-parked") or {})
    session_lc.unlink("claude-job", reason="user", env=LifecycleEnv())
    run_hook("UserPromptSubmit", {"session_id": "job", "cwd": str(worktree)}, capsys)
    assert "workstream_id" not in (query.read_session("claude-job") or {})
