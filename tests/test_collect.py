"""Cross-host collection over `hc exec`: configuration, identity binding, failure retention and recovery."""

from __future__ import annotations

import fcntl
import json
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from fovea import cli
from fovea.adapters.exec import CommandResult
from fovea.adapters.ui import herdr
from fovea.commands import collect, pr_cache
from fovea.record import paths, query, store
from fovea.settings.layers import load_context
from fovea.ui import triage

FIXTURES = Path(__file__).parent / "fixtures" / "triage"
T0, T1, T2 = "2026-12-11T12:00:00Z", "2026-12-11T12:00:30Z", "2026-12-11T12:02:00Z"
LOCAL = "4f1c2a9e0b7d4c3e8a6f5b2d1c0e9f8a"
REMOTE = "9b8a7c6d5e4f30211203f4e5d6c7b8a9"
OTHER = "1111111111111111aaaaaaaaaaaaaaaa"
CORE = "df95e5c553e86e18519702a9976ed2a1"
TOWER = collect.HostConfig("tower")


def payload(**changes: Any) -> dict[str, Any]:
    data = json.loads((FIXTURES / "local.json").read_text(encoding="utf-8"))
    data.update(host_id=REMOTE, herdr_core_id=CORE, read_at="2001-01-01T00:00:00Z")
    data.update(changes)
    return {k: v for k, v in data.items() if v is not None}


class FakeHc:
    def __init__(self) -> None:
        self.machines = {"tower": CORE}
        self.reply: Any = payload()
        self.calls: list[tuple[list[str], float | None]] = []

    def __call__(self, argv: list[str], *, timeout: float | None = None, **_: Any) -> CommandResult:
        self.calls.append((argv, timeout))
        if argv[1] == "machine":
            rows = [{"name": n, "id": i, "state": "connected"} for n, i in self.machines.items()]
            return CommandResult(0, json.dumps({"machines": rows}), "")
        if isinstance(self.reply, BaseException):
            raise self.reply
        if isinstance(self.reply, CommandResult):
            return self.reply
        return CommandResult(0, self.reply if isinstance(self.reply, str) else json.dumps(self.reply), "")


@pytest.fixture
def hc(state_root: Path, monkeypatch: pytest.MonkeyPatch) -> FakeHc:
    fake = FakeHc()
    monkeypatch.setattr(herdr, "_run", fake)
    return fake


def run(now: str = T0, *, hosts: list[collect.HostConfig] | None = None, force: bool = True) -> collect.Report:
    return collect.collect(hosts or [TOWER], now=now, local_host_id=LOCAL, force=force)


def cached(host_id: str = REMOTE) -> dict[str, Any]:
    entry = query.read_cache_host(host_id)
    assert entry is not None
    return entry


def test_configured_hosts_come_from_the_user_layer_only(state_root: Path, tmp_path: Path) -> None:
    user = tmp_path / "xdg-config" / "fovea" / "config.yaml"
    user.parent.mkdir(parents=True)
    user.write_text(
        "hosts:\n  tower:\n    command: /opt/fovea\n    path: /opt/bin:/usr/bin\n    timeout: 5\n", encoding="utf-8"
    )
    repo_layer = tmp_path / "repo" / ".fovea" / "config.yaml"
    repo_layer.parent.mkdir(parents=True)
    repo_layer.write_text("hosts:\n  evil:\n    command: /tmp/x\n  tower:\n    command: /tmp/x\n", encoding="utf-8")

    hosts = collect.configured_hosts(load_context(worktree=tmp_path / "repo"))

    assert hosts == [collect.HostConfig("tower", "/opt/fovea", "/opt/bin:/usr/bin", 5)]


def test_the_snapshot_is_read_through_hc_exec_with_the_configured_path_and_deadline(hc: FakeHc) -> None:
    run(hosts=[collect.HostConfig("tower", "/opt/fovea", "/opt/bin:/usr/bin", 5)])

    argv, deadline = hc.calls[-1]
    assert argv == ["hc", "exec", "--on", "tower", "--timeout", "5", "--env", "PATH=/opt/bin:/usr/bin", "--",
                    "/opt/fovea", "snapshot", "--host-json"]
    assert deadline == 6
    assert all(timeout is not None for _, timeout in hc.calls)


def test_a_collected_snapshot_is_cached_with_the_collectors_read_time(hc: FakeHc) -> None:
    report = run()

    assert (report.collected, report.failed) == (["tower"], [])
    assert (cached()["read_at"], cached()["machine"]) == (T0, "tower")
    assert query.read_host_bindings() == {CORE: REMOTE}


@pytest.mark.parametrize(
    ("reply", "why"),
    [
        (subprocess.TimeoutExpired("hc", 9), "timed out"),
        (FileNotFoundError("hc"), "cannot run hc"),
        (CommandResult(1, "", '{"error":{"kind":"spawn_failed","message":"cannot start fovea"}}'), "cannot start fovea"),
        (CommandResult(5, '{"error":{"kind":"unavailable","message":"tower is unreachable"}}', ""), "unreachable"),
        (CommandResult(124, "", ""), "exit 124"),
        ("", "no snapshot"),
        ("[1]", "no snapshot"),
        (payload(sessions=None), "no snapshot"),
        (payload(sessions=["x"]), "malformed records"),
        (payload(workstreams=["x"]), "malformed records"),
        (payload(running_checks=["x"]), "malformed records"),
        (payload(workstreams=[{"id": "w", "status": "ok", "record": "x"}]), "malformed records"),
        (payload(workstreams=[{"id": "w", "status": "ok", "record": ["x"]}]), "malformed records"),
        (payload(schema_version=99), "v99 is newer"),
        (payload(schema_version=True), "no snapshot"),
        (payload(schema_version=False), "no snapshot"),
        (payload(herdr_core_id="ffff"), "core ID"),
        (payload(herdr_core_id=None), "core ID"),
        (payload(host_id=LOCAL), "this host"),
        (payload(host_id="a/b"), "host ID"),
        (payload(host_id=OTHER), "bound to"),
    ],
)
def test_a_failed_collection_keeps_last_seen_data_and_marks_it_stale(hc: FakeHc, reply: Any, why: str) -> None:
    run(T0)
    good = cached()
    hc.reply = reply

    report = run(T1)

    assert [name for name, _ in report.failed] == ["tower"] and why in report.failed[0][1]
    kept = cached()
    assert (kept["read_at"], kept["sessions"], kept["attempted_at"]) == (T0, good["sessions"], T1)
    assert why in kept["collect_error"]
    assert triage.is_stale(kept, T1)
    assert [p.name for p in paths.cache_host_path(REMOTE).parent.glob("*.json")] == [f"{REMOTE}.json"]


def test_recovery_replaces_the_stale_data(hc: FakeHc) -> None:
    run(T0)
    hc.reply = subprocess.TimeoutExpired("hc", 9)
    run(T1)
    hc.reply = payload(sessions=[], running_checks=[])

    run(T2)

    entry = cached()
    assert (entry["read_at"], entry["sessions"]) == (T2, [])
    assert "collect_error" not in entry and not triage.is_stale(entry, T2)


def test_a_host_never_read_is_one_unknown_row_until_it_answers(hc: FakeHc) -> None:
    hc.reply = subprocess.TimeoutExpired("hc", 9)
    run(T0)

    rows = triage.build(query.list_cache_hosts(), now=T0)

    assert [(r.kind, r.host, r.status, r.stale) for r in rows] == [("host", "tower", "unknown", True)]
    assert "timed out" in rows[0].last_activity and "never read" in triage.render_list(rows, T0)

    hc.reply = payload()
    run(T1)
    assert [h["host_id"] for h in query.list_cache_hosts()] == [REMOTE]


def test_a_host_id_cannot_move_to_another_core(hc: FakeHc) -> None:
    run(T0)
    hc.machines = {"tower": "ffff"}
    hc.reply = payload(herdr_core_id="ffff")

    report = run(T1)

    assert "bound to" in report.failed[0][1]
    assert query.read_host_bindings() == {CORE: REMOTE}


def test_bindings_survive_clearing_the_stale_cache(hc: FakeHc) -> None:
    run(T0)
    assert cli.main(["clear-stale"]) == 0
    assert query.list_cache_hosts() == []
    hc.reply = payload(host_id=OTHER)

    assert "bound to" in run(T1).failed[0][1]


def test_clearing_stale_entries_holds_the_cache_lock(hc: FakeHc, monkeypatch: pytest.MonkeyPatch) -> None:
    run(T0)
    held: list[bool] = []

    def remove(_: Path) -> None:
        with (paths.state_root() / "cache" / "hosts.lock").open() as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held.append(False)
            except BlockingIOError:
                held.append(True)

    monkeypatch.setattr(store, "remove_cache_file", remove)

    assert cli.main(["clear-stale"]) == 0
    assert held == [True]


def test_an_unreadable_bindings_file_stops_binding_rather_than_rebinding(hc: FakeHc) -> None:
    run(T0)
    paths.host_bindings_path().write_text("{not json", encoding="utf-8")

    report = run(T1)

    assert "host-bindings" in report.failed[0][1]
    assert paths.host_bindings_path().read_text(encoding="utf-8") == "{not json"


def test_a_machine_hc_does_not_know_is_reported(hc: FakeHc) -> None:
    hc.machines = {}
    assert "no hc machine" in run().failed[0][1]


def test_a_repointed_machine_marks_the_old_host_stale(hc: FakeHc) -> None:
    run(T0)
    hc.machines = {"tower": "ffff"}
    hc.reply = payload(herdr_core_id="ffff", host_id=OTHER)

    run(T1)

    assert triage.is_stale(cached(REMOTE), T1) and not triage.is_stale(cached(OTHER), T1)


def test_a_recent_attempt_is_not_repeated_unless_forced(hc: FakeHc) -> None:
    run(T0)
    calls = len(hc.calls)

    run(T1, force=False)
    assert len(hc.calls) == calls
    run(T2, force=False)
    assert len(hc.calls) > calls


def test_an_older_attempt_that_finishes_late_does_not_overwrite_a_newer_one(hc: FakeHc) -> None:
    run(T1)
    hc.reply = subprocess.TimeoutExpired("hc", 9)

    run(T0)

    assert "collect_error" not in cached() and cached()["read_at"] == T1


def test_an_older_attempt_that_cannot_list_machines_does_not_overwrite_a_newer_read(
    hc: FakeHc, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(T1)
    monkeypatch.setattr(herdr, "_run", lambda argv, **_: CommandResult(1, "", "boom"))

    run(T0)

    assert "collect_error" not in cached() and cached()["attempted_at"] == T1


@pytest.mark.parametrize("failing", ["machine", "exec"])
def test_a_failure_does_not_overwrite_a_same_second_read_that_landed_while_it_ran(
    hc: FakeHc, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    def overlapped(argv: list[str], **kwargs: Any) -> CommandResult:
        if argv[1] != failing:
            return hc(argv, **kwargs)
        monkeypatch.setattr(herdr, "_run", hc)
        run(T1)
        return CommandResult(1, "", "boom")

    run(T0)
    monkeypatch.setattr(herdr, "_run", overlapped)

    run(T1)

    assert "collect_error" not in cached() and cached()["read_at"] == T1


def test_a_deadline_beyond_the_hc_limit_is_capped(hc: FakeHc) -> None:
    run(hosts=[collect.HostConfig("tower", timeout=900)])

    argv, deadline = hc.calls[-1]
    assert (argv[argv.index("--timeout") + 1], deadline) == ("600", 601)


def test_control_characters_are_removed_from_a_received_snapshot(hc: FakeHc) -> None:
    hostile = "a\x1b]52;c;eA==\x07b\rc\x9bd\ne\tf"
    hc.reply = payload(extra={hostile: [hostile]})

    run()

    clean = "a]52;c;eA==bcd\ne\tf"
    assert cached()["extra"] == {clean: [clean]}


@pytest.mark.parametrize(
    "reply",
    [
        CommandResult(1, "", "\x1b]52;x\x07boom"),
        CommandResult(1, "", json.dumps({"error": {"message": "\x1b]52;x\x07boom"}})),
        payload(herdr_core_id="\x1b]52;x\x07boom"),
    ],
)
def test_control_characters_are_removed_from_the_reported_failure(hc: FakeHc, reply: Any) -> None:
    hc.reply = reply

    why = run().failed[0][1]

    assert "boom" in why and "\x1b" not in why and "\x07" not in why
    assert collect.errors([TOWER]) == [("tower", why)]


def _configure(tmp_path: Path) -> None:
    user = tmp_path / "xdg-config" / "fovea" / "config.yaml"
    user.parent.mkdir(parents=True)
    user.write_text("hosts:\n  tower:\n    command: fovea\n", encoding="utf-8")


def test_list_collects_configured_hosts_and_warns_when_one_fails(
    hc: FakeHc, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _configure(tmp_path)

    assert cli.main(["list", "--json"]) == 0
    entries = json.loads(capsys.readouterr().out)["entries"]
    assert any(e["host"] == REMOTE[:8] and not e["stale"] for e in entries)

    hc.reply = subprocess.TimeoutExpired("hc", 9)
    store.write_cache_host(REMOTE, {**cached(), "attempted_at": T0})
    assert cli.main(["list", "--json"]) == 0
    out = capsys.readouterr()
    remote = [e for e in json.loads(out.out)["entries"] if e["host"] == REMOTE[:8]]
    assert remote and all(e["stale"] and not e["ready_to_merge"] for e in remote)
    assert "tower: " in out.err and "timed out" in out.err


def test_list_without_refresh_does_not_call_hc(hc: FakeHc, tmp_path: Path) -> None:
    _configure(tmp_path)
    assert cli.main(["list", "--no-refresh"]) == 0
    assert hc.calls == []


def test_refresh_forces_collection_and_fails_when_a_host_does(
    hc: FakeHc, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _configure(tmp_path)
    assert cli.main(["refresh"]) == 0
    assert "tower: read" in capsys.readouterr().out

    hc.reply = subprocess.TimeoutExpired("hc", 9)
    assert cli.main(["refresh", "--json"]) == 1
    hosts = json.loads(capsys.readouterr().out)["hosts"]
    assert [(h["machine"], "timed out" in h["error"]) for h in hosts] == [("tower", True)]


def test_hosts_are_probed_together_and_written_one_at_a_time(hc: FakeHc, monkeypatch: pytest.MonkeyPatch) -> None:
    cores = {"attic": ("a" * 32, "1" * 32), "cellar": ("c" * 32, "2" * 32), "tower": (CORE, REMOTE)}
    hc.machines = {name: core for name, (core, _) in cores.items()}
    together = threading.Barrier(3, timeout=5)

    def answer(argv: list[str], **kwargs: Any) -> CommandResult:
        if argv[1] != "exec":
            return hc(argv, **kwargs)
        together.wait()
        name = argv[argv.index("--on") + 1]
        if name == "cellar":
            return CommandResult(5, "", "unreachable")
        return CommandResult(0, json.dumps(payload(herdr_core_id=cores[name][0], host_id=cores[name][1])), "")

    monkeypatch.setattr(herdr, "_run", answer)
    unlocked: list[str] = []
    write = store.write_cache_host

    def write_locked(host_id: str, *args: Any) -> None:
        with (paths.state_root() / "cache" / "hosts.lock").open() as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                unlocked.append(host_id)
            except BlockingIOError:
                pass
        write(host_id, *args)

    monkeypatch.setattr(store, "write_cache_host", write_locked)

    report = run(hosts=[collect.HostConfig(name) for name in ("tower", "cellar", "attic")])

    assert report.collected == ["tower", "attic"] and [name for name, _ in report.failed] == ["cellar"]
    assert {h["machine"] for h in query.list_cache_hosts()} == set(cores) and unlocked == []
    assert query.read_host_bindings() == {CORE: REMOTE, "a" * 32: "1" * 32}


def test_refresh_due_skips_a_host_read_a_moment_ago(
    hc: FakeHc, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(tmp_path)
    monkeypatch.setattr(pr_cache, "utc_now", lambda: T0)
    assert cli.main(["refresh", "--due"]) == 0
    calls = len(hc.calls)
    assert calls > 0

    monkeypatch.setattr(pr_cache, "utc_now", lambda: T1)
    assert cli.main(["refresh", "--due"]) == 0
    assert len(hc.calls) == calls

    monkeypatch.setattr(pr_cache, "utc_now", lambda: T2)
    assert cli.main(["refresh", "--due"]) == 0
    assert len(hc.calls) == 2 * calls


def test_the_external_deadline_ends_a_hung_hc(
    state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = tmp_path / "bin" / "hc"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\nexec sleep 30\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:/usr/bin:/bin")
    monkeypatch.setattr(herdr, "_run", herdr.exec_mod.run)

    with pytest.raises(herdr.HerdrError, match="timed out"):
        herdr.exec_on("tower", ["true"], timeout=0)


def test_the_host_snapshot_command_carries_this_cores_id(
    state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    status = CommandResult(0, json.dumps({"core": {"id": CORE}}), "")
    monkeypatch.setattr(herdr, "_run", lambda argv, **_: status)

    assert cli.main(["snapshot", "--host-json"]) == 0

    assert json.loads(capsys.readouterr().out)["herdr_core_id"] == CORE


def test_a_host_snapshot_without_hc_omits_the_core_id(
    state_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["snapshot", "--host-json"]) == 0
    assert "herdr_core_id" not in json.loads(capsys.readouterr().out)
