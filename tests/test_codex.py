"""Codex hook events, thread discovery and writer-lock liveness (B9, ADR-0005)."""

from __future__ import annotations

import fcntl
import io
import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from fovea import cli, hook
from fovea.adapters.agent import codex, detect
from fovea.adapters.exec import CommandResult
from fovea.commands import runtime
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query

SCHEMA = (
    "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT NOT NULL, created_at INTEGER NOT NULL, "
    "updated_at INTEGER NOT NULL, source TEXT NOT NULL, cwd TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0)"
)


def make_home(
    root: Path, rows: list[tuple[str, str, int, int]] = (), version: int = 5  # type: ignore[assignment]
) -> Path:
    """`rows` are `(id, cwd, updated_at, archived)`; every thread gets a lock file."""
    home = root / "codex"
    (home / codex.LOCKS_DIR).mkdir(parents=True)
    conn = sqlite3.connect(home / f"state_{version}.sqlite")
    conn.execute(SCHEMA)
    for tid, cwd, updated, archived in rows:
        conn.execute(
            "INSERT INTO threads VALUES (?, ?, 1, ?, 'cli', ?, ?)", (tid, f"/rollouts/{tid}.jsonl", updated, cwd, archived)
        )
        (home / codex.LOCKS_DIR / f"{tid}.lock").touch()
    conn.commit()
    conn.close()
    return home


@contextmanager
def writer(home: Path, native_id: str) -> Iterator[None]:
    """What a live Codex thread does: hold an exclusive flock on its lock file."""
    fd = os.open(codex.lock_path(native_id, home), os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        yield
    finally:
        os.close(fd)


def holders(table: dict[str, list[int]]) -> Any:
    return lambda paths: {path: table.get(path.stem, []) for path in paths}


def test_threads_reads_unarchived_newest_first_from_the_highest_state_db(tmp_path: Path) -> None:
    home = make_home(tmp_path, [("t-old", "/w", 10, 0), ("t-new", "/w", 20, 0), ("t-gone", "/w", 30, 1)], version=5)
    stale = sqlite3.connect(home / "state_4.sqlite")
    stale.execute(SCHEMA)
    stale.execute("INSERT INTO threads VALUES ('t-v4', '/r', 1, 99, 'cli', '/w', 0)")
    stale.commit()
    stale.close()
    found = codex.threads(home)
    assert found is not None
    assert [t.id for t in found] == ["t-new", "t-old"]
    assert found[0].transcript_path == "/rollouts/t-new.jsonl" and found[0].cwd == "/w"


def test_threads_is_none_without_a_readable_database(tmp_path: Path) -> None:
    assert codex.threads(tmp_path / "nowhere") is None
    broken = tmp_path / "home"
    broken.mkdir()
    (broken / "state_5.sqlite").write_text("not sqlite", encoding="utf-8")
    assert codex.threads(broken) is None


def test_live_no_daemon_thread_is_running_with_its_exact_pid(tmp_path: Path) -> None:
    home = make_home(tmp_path, [("t1", "/w", 1, 0)])
    with writer(home, "t1"):
        live = codex.liveness("t1", home, finder=holders({"t1": [4242]}), per_thread=lambda pid: True)
    assert live == codex.Liveness(codex.RUNNING, pid=4242)


def test_shared_daemon_pid_is_running_but_never_attributed(tmp_path: Path) -> None:
    home = make_home(tmp_path, [("t1", "/w", 2, 0), ("t2", "/w", 1, 0)])
    daemon = holders({"t1": [37846], "t2": [37846]})
    finder = lambda paths: daemon(paths)  # noqa: E731
    with writer(home, "t1"), writer(home, "t2"):
        live = codex.liveness("t1", home, finder=finder)
        found = {t.id: state for t, state in codex.discover(home, finder=finder)}
    assert live == codex.Liveness(codex.RUNNING, shared=True)
    assert found["t1"] == found["t2"] == codex.Liveness(codex.RUNNING, shared=True)


def test_discover_attributes_a_pid_held_by_one_thread_only(tmp_path: Path) -> None:
    home = make_home(tmp_path, [("t1", "/w", 2, 0), ("t2", "/w", 1, 0)])
    with writer(home, "t1"), writer(home, "t2"):
        found = {t.id: s for t, s in codex.discover(home, finder=holders({"t1": [11], "t2": [22]}), per_thread=lambda pid: True)}
    assert found["t1"].pid == 11 and found["t2"].pid == 22


def test_unlocked_lock_file_is_a_stale_lock(tmp_path: Path) -> None:
    home = make_home(tmp_path, [("t1", "/w", 1, 0)])
    assert codex.liveness("t1", home).state == codex.NOT_RUNNING
    assert dict((t.id, s.state) for t, s in codex.discover(home)) == {"t1": codex.NOT_RUNNING}


def test_missing_lock_file_and_unreadable_lock_stay_unknown(tmp_path: Path) -> None:
    home = make_home(tmp_path, [("t1", "/w", 1, 0)])
    codex.lock_path("t1", home).unlink()
    assert codex.liveness("t1", home).state == codex.UNKNOWN
    assert codex.liveness("t1", home, prober=lambda p: None).state == codex.UNKNOWN
    assert [s.state for _, s in codex.discover(home)] == [codex.UNKNOWN]


def test_held_lock_with_unknown_holder_is_running_without_a_pid(tmp_path: Path) -> None:
    home = make_home(tmp_path, [("t1", "/w", 1, 0)])
    with writer(home, "t1"):
        assert codex.liveness("t1", home, finder=lambda paths: None) == codex.Liveness(codex.RUNNING)


def lsof(stdout: str, returncode: int = 0) -> Any:
    return lambda argv, **_: CommandResult(returncode, stdout, "")


def test_one_lsof_finds_the_holders_of_every_path(tmp_path: Path) -> None:
    no_proc, real = tmp_path / "no-proc", tmp_path.resolve() / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    a, b, gone = tmp_path / "link" / "a.lock", real / "b.lock", real / "gone.lock"
    a.touch()
    b.touch()
    seen: list[list[str]] = []

    def run(argv: list[str], **_: Any) -> CommandResult:
        seen.append(argv)
        # What the real one prints: the resolved name, and exit 1 because one path is missing.
        text = f"p31\nf3\nn{real}/a.lock\nf4\nn{real}/b.lock\np7\nf9\nn{real}/a.lock\n"
        return CommandResult(1, text, f"lsof: status error on {gone}: No such file or directory\n")

    assert codex.holder_pids_many([a, b, gone], run, no_proc) == {a: [7, 31], b: [31], gone: []}
    assert seen == [["lsof", "-Fpn", "--", f"{real}/a.lock", f"{real}/b.lock", f"{real}/gone.lock"]]


def test_no_holder_is_told_apart_from_no_answer(tmp_path: Path) -> None:
    lock, no_proc = tmp_path / "x.lock", tmp_path / "no-proc"

    def missing(argv: list[str], **_: Any) -> CommandResult:
        raise FileNotFoundError("lsof")

    assert codex.holder_pids_many([lock], lsof("", 1), no_proc) == {lock: []}
    assert codex.holder_pids_many([lock], lsof("", 2), no_proc) is None
    assert codex.holder_pids_many([lock], missing, no_proc) is None
    assert codex.holder_pids_many([], missing, no_proc) == {}


def test_names_lsof_escapes_in_the_c_locale_still_match(tmp_path: Path) -> None:
    lock = tmp_path.resolve() / "é" / "x.lock"
    name = str(lock).replace("é", r"\xc3\xa9")
    assert codex.holder_pids_many([lock], lsof(f"p5\nf3\nn{name}\n"), tmp_path / "no-proc") == {lock: [5]}


def test_one_proc_pass_finds_the_holders_of_every_path(tmp_path: Path) -> None:
    a, b, free = (tmp_path.resolve() / name for name in ("a.lock", "b.lock", "free.lock"))
    proc = tmp_path / "proc"
    for pid, targets in (("501", (a, b)), ("502", (tmp_path / "other",)), ("503", (a,))):
        fd_dir = proc / pid / "fd"
        fd_dir.mkdir(parents=True)
        for number, target in enumerate(targets):
            (fd_dir / str(number)).symlink_to(target)
    (proc / "self").mkdir()
    (proc / "504").mkdir()

    def no_lsof(argv: list[str], **_: Any) -> CommandResult:
        raise AssertionError(argv)

    assert codex.holder_pids_many([a, b, free], no_lsof, proc) == {a: [501, 503], b: [501], free: []}


def test_facts_from_session_start_capture_native_id_transcript_and_exact_pid(tmp_path: Path) -> None:
    payload = {"session_id": "t1", "transcript_path": "/r/t1.jsonl", "cwd": "/w", "source": "startup"}
    facts = codex.facts_from_payload(
        payload, {}, liveness_of=lambda nid: codex.Liveness(codex.RUNNING, pid=4242),
        run=lambda argv, **_: CommandResult(0, "Mon Nov 30 10:00:00 2026\n", ""),
    )
    assert (facts.tool, facts.native_id, facts.transcript_path, facts.cwd) == ("codex", "t1", "/r/t1.jsonl", "/w")
    assert (facts.pid, facts.process_started_at) == (4242, "Mon Nov 30 10:00:00 2026")


def test_facts_fall_back_to_the_thread_env_and_record_no_shared_pid() -> None:
    facts = codex.facts_from_payload(
        {"cwd": "/w"}, {"CODEX_THREAD_ID": "t9"}, liveness_of=lambda nid: codex.Liveness(codex.RUNNING, shared=True)
    )
    assert facts.native_id == "t9" and facts.pid is None


def test_calling_tool_recognizes_a_codex_thread_and_resolves_nested_hosts() -> None:
    assert detect.calling_tool({"CODEX_THREAD_ID": "t1"}) == "codex"
    assert detect.native_session_id("codex", {"CODEX_THREAD_ID": " t1 "}) == "t1"
    both = {"CODEX_THREAD_ID": "t1", "CLAUDECODE": "1"}
    assert detect.calling_tool(both, lineage=lambda: [(9, "/bin/zsh"), (8, "codex"), (7, "claude")]) == "codex"


def test_config_dir_resolves_a_relative_codex_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = make_home(tmp_path, [("t1", str(tmp_path), 5, 0)])
    monkeypatch.chdir(tmp_path)
    config = codex.config_dir({"CODEX_HOME": home.name})
    assert config == home.resolve()
    assert [t.id for t in codex.threads(config) or []] == ["t1"]


@pytest.fixture
def codex_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state_root: Path) -> Path:
    home = make_home(tmp_path, [("t1", str(tmp_path), 5, 0)])
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setattr(codex, "is_per_thread_process", lambda pid, run=None: True)
    return home


def run_hook(event: str, payload: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> str:
    rc = hook.main([event, "--tool", "codex"], stdin=io.StringIO(json.dumps(payload)), os_env=dict(os.environ))
    assert rc == 0
    return capsys.readouterr().out


def test_wrapper_round_trip_links_the_thread_and_resolves_it_from_the_env(
    codex_home: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7"}], branch="Is7-add-widget",
        origin="ticket", env=LifecycleEnv(),
    )
    session_lc.prepare_launch(
        worktree, tool="codex", workstream_id=ws["id"], role="lead", purpose="implement", env=LifecycleEnv()
    )
    with writer(codex_home, "t1"):
        out = run_hook(
            "SessionStart",
            {"session_id": "t1", "cwd": str(worktree), "source": "startup", "transcript_path": "/r/t1.jsonl"},
            capsys,
        )
        context = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        assert context.splitlines()[0] == "session_id: codex-t1"
        rec = query.read_session("codex-t1")
        assert rec is not None and rec["transcript_path"] == "/r/t1.jsonl" and rec["role"] == "lead"
        assert rec["workstream_id"] == ws["id"]

        run_hook("UserPromptSubmit", {"session_id": "t1", "cwd": str(worktree)}, capsys)
        run_hook("Stop", {"session_id": "t1", "cwd": str(worktree)}, capsys)

        monkeypatch.setenv("CODEX_THREAD_ID", "t1")
        assert cli.main(["session", "show", "--dir", str(worktree)]) == 0
        assert "codex-t1" in capsys.readouterr().out
        assert runtime.CodexProbe().running_state(rec) == session_lc.RUNNING
    assert runtime.CodexProbe().running_state(rec) == session_lc.NOT_RUNNING


def test_scoped_state_dir_receives_every_codex_write(
    codex_home: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scoped = tmp_path / "scoped"
    monkeypatch.setenv("FOVEA_STATE_DIR", str(scoped))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "real-xdg"))
    run_hook("SessionStart", {"session_id": "t1", "cwd": str(worktree), "source": "startup"}, capsys)
    assert (scoped / "sessions" / "codex-t1.json").is_file()
    assert paths.state_root() == scoped
    assert not (tmp_path / "real-xdg").exists()


def test_a_hook_never_breaks_codex_on_an_empty_payload(codex_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_hook("SessionStart", {}, capsys) == ""


def test_session_discover_lists_threads_with_liveness_and_tracking(
    codex_home: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with writer(codex_home, "t1"):
        assert cli.main(["session", "discover", "--dir", str(worktree)]) == 0
        line = capsys.readouterr().out.strip()
        assert line.startswith(f"t1\trunning pid={os.getpid()}\tuntracked\t")
        run_hook("SessionStart", {"session_id": "t1", "cwd": str(worktree), "source": "startup"}, capsys)
        assert cli.main(["session", "discover", "--dir", str(worktree)]) == 0
        assert "\ttracked\t" in capsys.readouterr().out
    assert cli.main(["session", "discover", "--dir", str(worktree)]) == 0
    assert "t1\tnot_running\t" in capsys.readouterr().out


def test_a_later_event_keeps_the_pid_recorded_at_session_start(
    codex_home: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with writer(codex_home, "t1"):
        run_hook("SessionStart", {"session_id": "t1", "cwd": str(worktree), "source": "startup"}, capsys)
        started = query.read_session("codex-t1")
        assert started is not None and (started.get("process") or {}).get("pid") == os.getpid()
        run_hook("Stop", {"session_id": "t1", "cwd": str(worktree)}, capsys)
        stopped = query.read_session("codex-t1")
        assert stopped is not None and (stopped.get("process") or {}).get("pid") == os.getpid()


def test_an_unknown_tool_never_breaks_the_hook(capsys: pytest.CaptureFixture[str]) -> None:
    rc = hook.main(["Stop", "--tool", "nope"], stdin=io.StringIO("{}"), os_env={})
    assert rc == 0


def test_lone_daemon_holder_is_not_attributed_as_the_threads_pid(tmp_path: Path) -> None:
    home = make_home(tmp_path, [("t1", "/w", 1, 0)])
    with writer(home, "t1"):
        live = codex.liveness("t1", home, finder=holders({"t1": [37846]}), per_thread=lambda pid: False)
    assert live == codex.Liveness(codex.RUNNING, shared=True)


def test_no_daemon_process_holding_subagent_locks_keeps_its_pid(tmp_path: Path) -> None:
    home = make_home(tmp_path, [("lead", "/w", 2, 0), ("sub", "/w", 1, 0)])
    checked: list[int] = []

    def per_thread(pid: int) -> bool:
        checked.append(pid)
        return True

    with writer(home, "lead"), writer(home, "sub"):
        found = codex.liveness_map(home, finder=holders({"lead": [75232], "sub": [75232]}), per_thread=per_thread)
    assert found["lead"] == codex.Liveness(codex.RUNNING, pid=75232)
    assert found["sub"] == codex.Liveness(codex.RUNNING, pid=75232)
    assert checked == [75232]


def test_is_per_thread_process_reads_the_command_line() -> None:
    def run_with(out: str) -> Any:
        return lambda argv, **_: CommandResult(0, out, "")

    assert codex.is_per_thread_process(5, run_with("codex exec --no-daemon x\n"))
    assert not codex.is_per_thread_process(5, run_with("codex app-server\n"))


def test_codex_probe_builds_the_liveness_map_once_per_check(monkeypatch: pytest.MonkeyPatch) -> None:
    from fovea.commands import runtime

    calls: list[Path] = []

    def fake_map(config: Path, **_: Any) -> dict[str, codex.Liveness]:
        calls.append(config)
        return {"a": codex.Liveness(codex.RUNNING), "b": codex.Liveness(codex.NOT_RUNNING)}

    monkeypatch.setattr(codex, "liveness_map", fake_map)
    check = runtime.running_check()
    states = [check({"tool": "codex", "native_id": n}) for n in ("a", "b", "c")]
    assert states == ["running", "not_running", "unknown"] and len(calls) == 1
