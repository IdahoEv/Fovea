"""Usage values read from each agent's own records, from recorded and invented samples."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from fovea.adapters import exec as ex
from fovea.adapters.agent import agy_usage, claude_usage, codex_usage, opencode_usage, tail
from fovea.adapters.exec import CommandResult
from fovea.commands import collect, readings
from fovea.contracts import QuotaWindow, StatusInput

AT = "2026-12-20T10:00:00+00:00"
EPOCH = 1797760800.0
RECORDED = Path(__file__).parent / "fixtures" / "usage"


def recorded(name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (RECORDED / name).read_text(encoding="utf-8").splitlines()]


def jsonl(path: Path, *entries: Any) -> Path:
    path.write_text("".join(f"{e if isinstance(e, str) else json.dumps(e)}\n" for e in entries), encoding="utf-8")
    return path


def test_claude_times_skip_side_chains_and_bad_lines(tmp_path: Path) -> None:
    path = jsonl(
        tmp_path / "t.jsonl",
        {"type": "assistant", "timestamp": AT},
        {"type": "assistant", "isSidechain": True, "timestamp": "2026-12-20T11:00:00+00:00"},
        "not json",
    )

    assert claude_usage.turn_times(str(path)) == (EPOCH, None)


def test_claude_turn_is_the_last_finished_one(tmp_path: Path) -> None:
    path = jsonl(
        tmp_path / "t.jsonl",
        {"type": "assistant", "timestamp": AT},
        {"type": "system", "subtype": "turn_duration", "durationMs": 72000},
    )

    assert claude_usage.turn_times(str(path)) == (EPOCH, 72.0)


@pytest.mark.parametrize("path", ["", "/nonexistent/t.jsonl", "bad\0path"])
def test_an_unreadable_transcript_says_nothing(path: str) -> None:
    assert claude_usage.turn_times(path) == (None, None)


def test_a_long_transcript_is_read_from_its_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tail, "TAIL_BYTES", 40)
    path = jsonl(tmp_path / "t.jsonl", {"n": 1, "pad": "x" * 100}, {"n": 2})

    assert list(tail.newest_first(path)) == [{"n": 2}]


def codex_home(tmp_path: Path, *entries: Any) -> Path:
    rollout = jsonl(tmp_path / "rollout.jsonl", *entries)
    conn = sqlite3.connect(tmp_path / "state_5.sqlite")
    conn.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT, model TEXT, reasoning_effort TEXT)")
    conn.execute("INSERT INTO threads VALUES ('c1', ?, 'gpt-x', 'low')", (str(rollout),))
    conn.commit()
    conn.close()
    (tmp_path / "models_cache.json").write_text(json.dumps({"models": [{"slug": "gpt-x", "display_name": "GPT-X"}]}))
    return tmp_path


def token_count(resets: int) -> dict[str, Any]:
    window = {"used_percent": 9.0, "window_minutes": 300, "resets_at": resets}
    weekly = {"used_percent": 3.0, "window_minutes": 10080, "resets_at": resets}
    info = {"last_token_usage": {"input_tokens": 25000}, "model_context_window": 100000}
    return {"timestamp": AT, "type": "event_msg", "payload": {
        "type": "token_count", "info": info, "rate_limits": {"primary": window, "secondary": weekly}}}


def test_codex_values(tmp_path: Path) -> None:
    home = codex_home(
        tmp_path,
        {"type": "turn_context", "payload": {"model": "gpt-x", "effort": "high"}},
        token_count(2000),
        {"type": "event_msg", "payload": {"type": "task_complete", "duration_ms": 36000}},
    )

    assert codex_usage.status_input("c1", home, now=1000) == StatusInput(
        tool="codex", native_id="c1", model_id="gpt-x", model="GPT-X", effort="high",
        context_percent=25.0, context_tokens=25000, quota_5h=QuotaWindow(9.0, 2000),
        quota_7d=QuotaWindow(3.0, 2000), last_output_at=EPOCH, turn_seconds=36.0,
    )


def test_codex_reads_a_recorded_rollout(tmp_path: Path) -> None:
    home = codex_home(tmp_path, *recorded("codex-rollout.jsonl"))

    found = codex_usage.status_input("c1", home, now=1797647000)

    assert (found.model_id, found.effort, found.context_tokens, found.turn_seconds) == (
        "gpt-6.2-sol", "medium", 23280, 36.367)
    assert found.quota_5h == QuotaWindow(9.0, 1797663603) and found.quota_7d == QuotaWindow(3.0, 1798183311)


def test_claude_reads_a_recorded_transcript() -> None:
    last, turn = claude_usage.turn_times(str(RECORDED / "claude-transcript.jsonl"))

    assert last == tail.epoch("2026-12-23T02:08:08.499Z") and turn == 7.73


def test_opencode_reads_recorded_messages_and_responses(tmp_path: Path) -> None:
    db = opencode_db(tmp_path)
    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM session_message")
    for seq, row in enumerate(recorded("opencode-messages.jsonl")):
        conn.execute("INSERT INTO session_message VALUES ('s1', ?, ?, ?)", (row["type"], seq, json.dumps(row["data"])))
    conn.execute("UPDATE session_v2 SET model = ?", (json.dumps(row["data"]["model"]),))
    conn.commit()
    conn.close()

    def replay(argv: list[str], **_: Any) -> CommandResult:
        name = "opencode-limits.json" if argv[-1].endswith("limits") else "opencode-models.json"
        return CommandResult(0, (RECORDED / name).read_text(encoding="utf-8"), "")

    found = opencode_usage.status_input("s1", replay, db)

    assert found.model == "DeepSeek V4.1 Flash 1214" and found.effort == ""
    assert found.context_tokens == 327575 and found.context_percent == pytest.approx(32.7575)
    assert found.quota_5h == QuotaWindow(3, 1798006456) and found.turn_seconds == pytest.approx(9.338)


def test_codex_drops_a_window_that_has_reset(tmp_path: Path) -> None:
    home = codex_home(tmp_path, token_count(500))

    assert codex_usage.status_input("c1", home, now=1000).quota_5h is None


def test_a_missing_codex_source_says_nothing(tmp_path: Path) -> None:
    assert codex_usage.status_input("c1", tmp_path) == StatusInput(tool="codex", native_id="c1")
    (tmp_path / "state_5.sqlite").write_text("not a database")
    assert codex_usage.status_input("c1", tmp_path) == StatusInput(tool="codex", native_id="c1")


@pytest.mark.parametrize("columns", ["id TEXT, rollout_path TEXT", "id TEXT, rollout_path TEXT, model TEXT"])
def test_codex_reads_the_rollout_without_the_optional_columns(tmp_path: Path, columns: str) -> None:
    rollout = jsonl(tmp_path / "rollout.jsonl", token_count(2000))
    conn = sqlite3.connect(tmp_path / "state_5.sqlite")
    conn.execute(f"CREATE TABLE threads ({columns})")
    conn.execute("INSERT INTO threads (id, rollout_path) VALUES ('c1', ?)", (str(rollout),))
    conn.commit()
    conn.close()

    assert codex_usage.status_input("c1", tmp_path, now=1000).context_percent == 25.0


def opencode_db(tmp_path: Path, provider: str = "opencode-go", cost: float = 0.0) -> Path:
    model = {"id": "m1", "providerID": provider, "variant": "high"}
    path = tmp_path / "opencode.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE session_v2 (id TEXT, model TEXT, cost REAL, title TEXT)")
    conn.execute("CREATE TABLE session_message (session_id TEXT, type TEXT, seq INTEGER, data TEXT)")
    conn.execute("INSERT INTO session_v2 VALUES ('s1', ?, ?, 'pane rows')", (json.dumps(model), cost))
    messages = [
        ("user", {"time": {"created": 1000000}}),
        ("assistant", {"time": {"created": 1001000, "completed": 1002000}, "finish": "tool-calls"}),
        ("assistant", {"time": {"created": 1003000, "completed": 1065000}, "finish": "stop", "model": model,
                       "tokens": {"input": 1000, "cache": {"read": 8000, "write": 1000}}}),
        ("user", {"time": {"created": 1070000}}),
    ]
    for seq, (kind, data) in enumerate(messages):
        conn.execute("INSERT INTO session_message VALUES ('s1', ?, ?, ?)", (kind, seq, json.dumps(data)))
    conn.commit()
    conn.close()
    return path


def server(argv: list[str], **_: Any) -> CommandResult:
    data: Any = [{"id": "m1", "providerID": "opencode-go", "name": "Model One", "limit": {"context": 100000}}]
    if argv[-1].endswith("limits"):
        data = {"go": {"rolling": {"percent": 2, "resetsAt": 5000000}, "weekly": {"percent": 3}}}
    return CommandResult(0, json.dumps({"data": data}), "")


def test_opencode_values(tmp_path: Path) -> None:
    assert opencode_usage.status_input("s1", server, opencode_db(tmp_path)) == StatusInput(
        tool="opencode", native_id="s1", model_id="m1", model="Model One", effort="high",
        context_percent=10.0, context_tokens=10000, quota_5h=QuotaWindow(2, 5000), quota_7d=QuotaWindow(3, None),
        last_output_at=1065.0, turn_seconds=65.0, session_name="pane rows",
    )


def test_opencode_off_the_go_plan_keeps_its_cost_and_has_no_quota(tmp_path: Path) -> None:
    found = opencode_usage.status_input("s1", server, opencode_db(tmp_path, "other", 0.25))

    assert found.cost_usd == 0.25 and found.quota_5h is None


@pytest.mark.parametrize("stdout", ["", "[]", '{"data": 7}', '{"data": {"go": 1}}'])
def test_a_changed_opencode_server_keeps_what_the_database_says(tmp_path: Path, stdout: str) -> None:
    found = opencode_usage.status_input("s1", lambda *a, **k: CommandResult(0, stdout, ""), opencode_db(tmp_path))

    assert found.model == "m1" and found.context_tokens == 10000 and found.context_percent is None


def test_a_missing_or_changed_opencode_database_says_nothing(tmp_path: Path) -> None:
    empty = StatusInput(tool="opencode", native_id="s1")
    assert opencode_usage.status_input("s1", server, tmp_path / "none.db") == empty
    sqlite3.connect(tmp_path / "other.db").close()
    assert opencode_usage.status_input("s1", server, tmp_path / "other.db") == empty


def test_agy_payload(tmp_path: Path) -> None:
    transcript = jsonl(
        tmp_path / "t.jsonl",
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": "2026-12-20T09:59:00+00:00"},
        {"type": "PLANNER_RESPONSE", "source": "MODEL", "created_at": AT},
    )
    payload = {
        "conversation_id": "a1", "cwd": "/work/widget", "agent_state": "idle", "transcript_path": str(transcript),
        "model": {"id": "Gemini 4 (Medium)", "display_name": "Gemini 4 (Medium)"},
        "context_window": {"used_percentage": 14.2, "total_input_tokens": 88000},
        "cost": {"total_usd": 0.42},
        "quota": {"gemini-5h": {"remaining_fraction": 0.75, "reset_time": AT},
                  "gemini-weekly": {"remaining_fraction": 0.5}, "3p-5h": {"remaining_fraction": 0.1}},
    }

    assert agy_usage.status_input(payload) == StatusInput(
        tool="agy", native_id="a1", cwd="/work/widget", model_id="Gemini 4 (Medium)", model="Gemini 4",
        effort="medium", context_percent=14.2, context_tokens=88000, cost_usd=0.42,
        quota_5h=QuotaWindow(25.0, int(EPOCH)), quota_7d=QuotaWindow(50.0, None),
        last_output_at=EPOCH, turn_seconds=60.0,
    )


def test_an_empty_agy_payload_says_nothing() -> None:
    assert agy_usage.status_input({}) == StatusInput(tool="agy", native_id="")


def test_a_running_agy_turn_shows_the_previous_one(tmp_path: Path) -> None:
    path = jsonl(
        tmp_path / "t.jsonl",
        {"type": "USER_INPUT", "created_at": "2026-12-20T09:59:30+00:00"},
        {"source": "MODEL", "created_at": AT},
        {"type": "USER_INPUT", "created_at": "2026-12-20T10:05:00+00:00"},
        {"source": "MODEL", "created_at": "2026-12-20T10:06:00+00:00"},
    )

    assert agy_usage.turn_times(str(path), idle=False) == (EPOCH + 360, 30.0)


def test_a_reading_round_trips() -> None:
    status = StatusInput(
        tool="codex", native_id="c1", model="M", context_percent=1.5, quota_5h=QuotaWindow(2.0, 3),
        last_output_at=4.0, turn_seconds=5.0,
    )

    assert readings.from_reading({"tool": "codex", "native_id": "c1"}, readings.to_reading(status), "") == status


def test_agy_reads_a_recorded_transcript() -> None:
    last, turn = agy_usage.turn_times(str(RECORDED / "agy-transcript.jsonl"), idle=True)

    assert last == tail.epoch("2026-12-23T02:04:49Z") and turn == 32.0


def test_opencode_takes_the_model_from_the_messages_when_the_session_has_none(tmp_path: Path) -> None:
    db = opencode_db(tmp_path)
    conn = sqlite3.connect(db)
    conn.execute("UPDATE session_v2 SET model = NULL")
    conn.commit()
    conn.close()

    found = opencode_usage.status_input("s1", server, db)

    assert (found.model, found.effort, found.context_percent, found.turn_seconds) == ("Model One", "high", 10.0, 65.0)


def test_a_reading_keeps_the_pr_and_session_name() -> None:
    status = StatusInput(
        tool="claude", native_id="c1", session_name="n", pr_number=7, pr_url="https://x/7", pr_review_state="approved",
    )

    assert readings.from_reading({"tool": "claude", "native_id": "c1"}, readings.to_reading(status), "") == status


def test_a_pulled_reading_is_dated_by_its_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_usage, "status_input", lambda native: StatusInput("codex", native, last_output_at=EPOCH))

    found = readings.pulled({"tool": "codex", "native_id": "c1"})

    assert found is not None and found["read_at"] == "2026-12-20T10:00:00Z"


def test_a_hung_opencode_server_is_asked_once_within_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = opencode_db(tmp_path)
    monkeypatch.setattr(opencode_usage, "db_path", lambda: db)
    clock, calls = [0.0], []

    def hung(argv: list[str], **kwargs: Any) -> CommandResult:
        calls.append(argv[-1])
        clock[0] += kwargs["timeout"]
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(ex, "run", hung)
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    sessions = [{"id": f"o{n}", "tool": "opencode", "native_id": "s1"} for n in range(5)]

    found = readings.pulled_for(sessions, {s["id"] for s in sessions})

    assert calls and len(calls) == len(set(calls)) and clock[0] <= collect.DEFAULT_TIMEOUT / 2
    assert [r["context"]["input_tokens"] for r in found.values()] == [10000] * 5


def test_a_reader_that_breaks_gives_no_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any) -> StatusInput:
        raise KeyError("changed")

    monkeypatch.setattr(codex_usage, "status_input", broken)

    assert readings.pulled({"tool": "codex", "native_id": "c1"}) is None
