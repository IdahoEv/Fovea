"""Parity and attribution tests for the native host memory guard and `{memory}` attribution."""

from __future__ import annotations

import io
import json
import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

import pytest

from conftest import git, make_repo
from fakes import install_fakes
from fovea import cli
from fovea.adapters import exec as ex
from fovea.adapters.host import footprint
from fovea.adapters.host import memory as mg
from fovea.commands import start as cmd_start
from fovea.contracts import AgentSessionFacts
from fovea.record import query

PS = """\
   1     0   1000 Wed Dec 10 14:00:01 2026 /sbin/launchd
 100     1   5000 Wed Dec 10 14:00:02 2026 /usr/bin/login
 200   100  20000 Wed Dec 10 14:00:09 2026 -zsh
 300   200 300000 Wed Dec 10 14:23:01 2026 /Users/e/.local/bin/claude
 301   300 100000 Wed Dec 10 14:23:02 2026 /usr/local/bin/node
 302   301  50000 Wed Dec 10 14:23:03 2026 /usr/bin/python3
 303   300 200000 Wed Dec 10 14:23:04 2026 /Users/e/.local/bin/claude
 400     1  80000 Wed Dec 10 15:00:00 2026 /opt/homebrew/bin/agy
 401   400  40000 Wed Dec 10 15:00:01 2026 /bin/bash
 500     1 900000 Wed Dec 10 09:00:00 2026 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome
 600     1  10000 Wed Dec 10 16:00:00 2026 /usr/local/bin/codex
 700   200  90000 Wed Dec 10 17:00:00 2026 /opt/homebrew/bin/opencode
 701   700  30000 Wed Dec 10 17:00:01 2026 /usr/bin/git
 800     1 500000 Wed Dec 10 18:00:00 2026 /Users/e/.opencode/bin/opencode
 801   800 110000 Wed Dec 10 18:00:01 2026 /usr/local/bin/node
"""

TOP_OUT = """\
Processes: 12 total, 1 running, 11 sleeping, 20 threads
2026/11/15 23:00:00
PhysMem: 15G used (2G wired, 5G compressor), 160M unused.

PID    MEM
300    6800M
301    1.5G+
302    512K-
303    0B
400    256M
500    9.9G
"""


def ok_res(stdout: str = "", returncode: int = 0, stderr: str = "") -> ex.CommandResult:
    return ex.CommandResult(returncode=returncode, stdout=stdout, stderr=stderr)


# ---- AC2: default agent names & detection -----------------------------------


def test_default_agent_names_include_opencode() -> None:
    assert mg.DEFAULT_AGENT_NAMES == ("claude", "agy", "codex", "opencode")
    assert mg.GuardConfig().agent_names == ("claude", "agy", "codex", "opencode")


def test_agent_detection_basename_installer_and_exclusions() -> None:
    names = mg.DEFAULT_AGENT_NAMES
    proc = lambda name: mg.Proc(1, 0, 0, name)  # noqa: E731

    assert mg.is_agent(proc("/usr/local/bin/codex"), names)
    assert mg.is_agent(proc("/opt/homebrew/bin/opencode"), names)
    assert mg.is_agent(proc("/Users/e/.opencode/bin/opencode"), names)
    assert mg.is_agent(proc("/Users/e/.local/share/claude/versions/2.1.346"), names)
    assert mg.is_agent(proc("/Users/e/.local/share/opencode/versions/2.4.2"), names)
    assert not mg.is_agent(proc("/usr/local/bin/node"), names)

    # Directories merely named like an agent do not match.
    assert not mg.is_agent(proc("/Users/claude/bin/vim"), names)
    assert not mg.is_agent(proc("/Users/e/Development/codex/node_modules/.bin/vite"), names)
    assert not mg.is_agent(proc("/Users/e/Development/opencode/node_modules/.bin/vite"), names)
    assert not mg.is_agent(proc("/Users/e/Development/agy/build/server"), names)
    assert not mg.is_agent(proc("/Users/e/share/claude/other/2.1.0"), names)

    # Desktop .app bundles and helpers are never CLI agent sessions.
    assert not mg.is_agent(proc("/Applications/Claude.app/Contents/MacOS/Claude"), names)
    assert not mg.is_agent(
        proc("/Applications/Claude.app/Contents/Frameworks/Helper (GPU).app/Contents/MacOS/claude"),
        names,
    )
    assert mg.backend_of(["/Applications/Claude.app/Contents/MacOS/Claude"], names) == "-"
    assert (
        mg.backend_of(["/bin/bash", "/Users/e/.local/share/opencode/versions/2.4.2"], names)
        == "opencode"
    )


def test_ps_command_reads_comm_only_never_argv() -> None:
    assert "args" not in " ".join(mg.PS_CMD)
    assert "command" not in " ".join(mg.PS_CMD)
    assert "comm=" in mg.PS_CMD[-1]


# ---- ps & top parsing -------------------------------------------------------


def test_parse_ps_keeps_spaces_and_skips_malformed() -> None:
    procs = mg.parse_ps(PS)
    assert procs[300].rss_kb == 300000
    assert procs[300].started_at == "Wed Dec 10 14:23:01 2026"
    assert procs[500].name == "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    assert procs[800].name == "/Users/e/.opencode/bin/opencode"

    malformed = mg.parse_ps(
        "garbage\n"
        " 1 x 3 Wed Dec 10 14:00:01 2026 foo\n"
        " 2 1 -10 Wed Dec 10 14:00:02 2026 bar\n"
        " 3 1 400 /no/start/column\n"
        "\n"
    )
    assert list(malformed) == [2]
    assert malformed[2].rss_kb == 0
    assert malformed[2].name == "bar"


def test_parse_top_mem_and_sample_footprint_darwin_only() -> None:
    parsed = mg.parse_top_mem(TOP_OUT)
    assert parsed[300] == 6800 * 1024
    assert parsed[301] == int(1.5 * 1024 * 1024)
    assert parsed[302] == 512
    assert parsed[303] == 0
    assert parsed[400] == 256 * 1024
    assert parsed[500] == int(9.9 * 1024 * 1024)
    assert mg.parse_top_mem("PID MEM\nbad line\n123 nope\n456 10X\n789 2M\n") == {789: 2048}

    calls: list[list[str]] = []

    def runner(argv: list[str], **_: Any) -> ex.CommandResult:
        calls.append(argv)
        return ok_res(TOP_OUT)

    assert mg.sample_footprint(set(), run=runner, platform="darwin") == {}
    assert mg.sample_footprint({300}, run=runner, platform="linux") == {}
    assert calls == []

    fp = mg.sample_footprint({300, 301}, run=runner, platform="darwin")
    assert calls == [mg.TOP_CMD]
    assert fp == {300: 6800 * 1024, 301: int(1.5 * 1024 * 1024)}
    assert 500 not in fp


# ---- footprint from libproc -------------------------------------------------


def live_ps(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Stands in for the real runner, so the code under test believes it is reading this host."""
    calls: list[list[str]] = []

    def run(argv: list[str], **_: Any) -> ex.CommandResult:
        calls.append(argv)
        return ok_res({"ps": PS, "top": TOP_OUT}.get(argv[0], "1\n"))

    monkeypatch.setattr(mg, "_LIVE_RUN", run)
    return calls


def test_footprint_comes_from_libproc_without_running_top(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = live_ps(monkeypatch)

    found = mg.sample_footprint(
        {300, 301, 302}, run=mg._LIVE_RUN, platform="darwin", env={},
        load_reader=lambda: {300: 700, 302: 5}.get,
    )

    # 301 has exited or belongs to another user.
    assert found == {300: 700, 302: 5} and calls == []


def test_a_pid_libproc_cannot_read_counts_its_resident_size(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = live_ps(monkeypatch)
    monkeypatch.setattr(footprint, "libproc_reader", lambda: {300: 1024, 301: 1024, 303: 1024}.get)
    session = AgentSessionFacts(tool="claude", native_id="c1", pid=300, running_state="running")

    sample = mg.sample_memory([session], run=mg._LIVE_RUN, platform="darwin", env={}, sessions_only=True)

    assert sample.per_session_rss_mb == {"claude-c1": (3 * 1024 + 50000) // 1024}
    assert [c[0] for c in calls] == ["ps"]


def test_top_is_the_fallback_when_libproc_cannot_load(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = live_ps(monkeypatch)

    found = mg.sample_footprint({300}, run=mg._LIVE_RUN, platform="darwin", env={}, load_reader=lambda: None)

    assert found == {300: 6800 * 1024} and calls == [mg.TOP_CMD]


def test_fixture_and_injected_processes_never_read_this_hosts_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse() -> Any:
        raise AssertionError("read the real host")

    def injected(argv: list[str], **_: Any) -> ex.CommandResult:
        return ok_res(TOP_OUT)

    live_ps(monkeypatch)
    for run, env in ((injected, {}), (mg._LIVE_RUN, {"MEM_GUARD_PS_FIXTURE": "/fixture"})):
        assert mg.sample_footprint({300}, run=run, platform="darwin", env=env, load_reader=refuse) == {300: 6800 * 1024}


def test_libproc_that_cannot_load_gives_no_reader() -> None:
    assert footprint.libproc_reader("/nonexistent/libproc.dylib") is None


@pytest.mark.skipif(sys.platform != "darwin", reason="libproc is macOS only")
def test_libproc_reads_this_process_and_not_a_missing_one() -> None:
    read = footprint.libproc_reader()
    assert read is not None
    own = read(os.getpid())
    # More than a bare interpreter's minimum and less than any plausible test process.
    assert own is not None and 1024 < own < 8 * 1024 * 1024
    assert read(2**30) is None


def test_a_session_only_sample_reads_neither_the_host_nor_other_agents() -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str], **_: Any) -> ex.CommandResult:
        calls.append(argv)
        return ok_res(PS) if argv[0] == "ps" else ok_res("", returncode=1)

    session = AgentSessionFacts(tool="agy", native_id="a1", pid=400, running_state="running")
    full = mg.sample_memory([session], run=runner, platform="linux", env={})
    calls.clear()
    only = mg.sample_memory([session], run=runner, platform="linux", env={}, sessions_only=True)

    assert only.per_session_rss_mb == full.per_session_rss_mb == {"agy-a1": 120000 // 1024}
    assert only.total_agent_rss_mb == 120000 // 1024 < full.total_agent_rss_mb
    assert [c[0] for c in calls] == ["ps"]


# ---- AC3: process-tree attribution & shared-server NA -----------------------


def test_tree_attribution_no_double_counting_and_cycle_safe() -> None:
    procs = mg.parse_ps(PS)
    roots = mg.discover_agent_roots(procs, set(), mg.DEFAULT_AGENT_NAMES)
    # 303 is nested under claude 300; 700 (opencode TUI) and 800 (opencode server) are separate roots.
    assert roots == [300, 400, 600, 700, 800]

    sessions = mg.attribute(procs, [mg.Root(pid, str(pid), "unmanaged") for pid in roots])
    by = {s.root_pid: s for s in sessions}
    assert by[300].mem_kb == 300000 + 100000 + 50000 + 200000
    assert by[300].pids == (300, 301, 302, 303)
    assert by[300].backend == "claude"
    assert by[400].mem_kb == 120000
    assert by[700].mem_kb == 90000 + 30000
    assert by[700].backend == "opencode"
    assert by[800].mem_kb == 500000 + 110000
    assert by[800].backend == "opencode"

    all_pids = [pid for s in sessions for pid in s.pids]
    assert len(all_pids) == len(set(all_pids))
    assert 500 not in all_pids and 200 not in all_pids

    # Nested roots: nearest ancestor wins.
    nested = {
        s.label: s
        for s in mg.attribute(
            procs, [mg.Root(300, "outer", "session"), mg.Root(301, "inner", "session")]
        )
    }
    assert nested["inner"].pids == (301, 302)
    assert nested["outer"].pids == (300, 303)

    # Exited root reports gone and None, never 0.
    dead = mg.attribute(procs, [mg.Root(9999, "dead", "session")])[0]
    assert (dead.state, dead.mem_kb, dead.procs) == ("gone", None, 0)
    assert mg.format_memory(dead.mb) == "NA"

    # Parent cycle terminates cleanly.
    cyc = {1: mg.Proc(1, 2, 10, "claude"), 2: mg.Proc(2, 1, 10, "bash")}
    assert mg.discover_agent_roots(cyc, set()) == [1]
    assert mg.attribute(cyc, [mg.Root(1, "c", "unmanaged")])[0].procs == 2


def test_sample_memory_attributes_distinct_trees_and_shows_na_for_unsplit_shared_server() -> None:
    # Add two codex daemon sessions sharing daemon PID 600, an opencode TUI session with distinct
    # PID 700, an opencode shared-server session with no distinct PID (None), an opencode session
    # whose transient `opencode run` PID 9999 already exited, and a claude session at PID 300.
    sessions = [
        AgentSessionFacts(tool="claude", native_id="c1", pid=300, running_state="running"),
        AgentSessionFacts(tool="agy", native_id="a1", pid=400, running_state="running"),
        AgentSessionFacts(tool="opencode", native_id="oc_tui", pid=700, running_state="running"),
        AgentSessionFacts(
            tool="opencode", native_id="oc_headless", pid=None, running_state="unknown"
        ),
        AgentSessionFacts(
            tool="opencode", native_id="oc_exited_client", pid=9999, running_state="unknown"
        ),
        AgentSessionFacts(tool="codex", native_id="cx1", pid=600, running_state="running"),
        AgentSessionFacts(tool="codex", native_id="cx2", pid=600, running_state="running"),
    ]

    def runner(argv: list[str], **_: Any) -> ex.CommandResult:
        if argv[0] == "ps":
            return ok_res(PS)
        if argv[0] == "sysctl":
            return ok_res("1\n")
        if argv[0] == "memory_pressure":
            return ok_res(
                "The system has 17179869184 (4194304 pages)\nSystem-wide memory free percentage: 50%\n"
            )
        return ok_res("", returncode=1)

    sample = mg.sample_memory(sessions, run=runner, platform="darwin", env={})

    assert sample.pressure_state == "ok"
    assert sample.blocked is False
    assert sample.available_mb == 8192

    # Distinct trees get attributed per process tree:
    assert sample.per_session_rss_mb["claude-c1"] == 650000 // 1024
    assert sample.per_session_rss_mb["agy-a1"] == 120000 // 1024
    assert sample.per_session_rss_mb["opencode-oc_tui"] == 120000 // 1024
    assert mg.session_memory(sample, "claude-c1") == "~630 MB"
    assert mg.session_memory(sample, "opencode-oc_tui") == "~120 MB"

    # Shared-server / unsplit sessions get None and render as "NA":
    assert sample.per_session_rss_mb["opencode-oc_headless"] is None
    assert sample.per_session_rss_mb["opencode-oc_exited_client"] is None
    assert sample.per_session_rss_mb["codex-cx1"] is None
    assert sample.per_session_rss_mb["codex-cx2"] is None
    assert mg.session_memory(sample, "opencode-oc_headless") == "NA"
    assert mg.session_memory(sample, "opencode-oc_exited_client") == "NA"
    assert mg.session_memory(sample, "codex-cx1") == "NA"
    assert mg.session_memory(sample, "codex-cx2") == "NA"
    assert mg.session_memory(sample, "opencode-unknown") == "NA"

    # Host total counts every agent tree once, including the shared opencode server (800+801)
    # and shared codex daemon (600), with zero double counting:
    expected_total_kb = 650000 + 120000 + 10000 + 120000 + 610000
    assert sample.total_agent_rss_mb == expected_total_kb // 1024


def test_explicit_shared_server_pid_carved_out_from_parent_client_and_stopped_pid_ignored() -> None:
    # OpenCode TUI 700 spawned shared server 800 as a child (ppid=700), and an ended session still
    # carries reused PID 400.
    ps_with_child_server = """\
  400     1  80000 Wed Dec 10 15:00:00 2026 /opt/homebrew/bin/agy
  700     1  90000 Wed Dec 10 17:00:00 2026 /opt/homebrew/bin/opencode
  701   700  30000 Wed Dec 10 17:00:01 2026 /usr/bin/git
  800   700 500000 Wed Dec 10 18:00:00 2026 /opt/homebrew/bin/opencode
  801   800 100000 Wed Dec 10 18:00:01 2026 /usr/local/bin/node
"""
    sessions = [
        AgentSessionFacts(tool="opencode", native_id="tui", pid=700, running_state="running"),
        AgentSessionFacts(tool="opencode", native_id="srv_only", pid=800, running_state="unknown"),
        AgentSessionFacts(
            tool="agy", native_id="ended_reused", pid=400, running_state="not_running"
        ),
    ]

    def runner(argv: list[str], **_: Any) -> ex.CommandResult:
        if argv[0] == "ps":
            return ok_res(ps_with_child_server)
        return ok_res("", returncode=1)

    sample = mg.sample_memory(
        sessions,
        shared_pids={800},
        run=runner,
        platform="darwin",
        env={"MEM_GUARD_HOST_FIXTURE": "level=normal free_pct=60"},
    )
    # TUI 700 gets only 700+701 (120000 KB), NOT shared server 800+801.
    assert sample.per_session_rss_mb["opencode-tui"] == 120000 // 1024
    # Session pointing at shared server 800 gets None -> "NA".
    assert sample.per_session_rss_mb["opencode-srv_only"] is None
    assert mg.session_memory(sample, "opencode-srv_only") == "NA"
    # Stopped session does not claim live PID 400.
    assert sample.per_session_rss_mb["agy-ended_reused"] is None
    assert mg.session_memory(sample, "agy-ended_reused") == "NA"
    # Total agent memory still includes 400, 700+701, and 800+801 once each.
    assert sample.total_agent_rss_mb == (80000 + 120000 + 600000) // 1024


def test_sample_memory_refuses_a_pid_whose_start_time_disagrees_with_the_record() -> None:
    # Session `c1` recorded PID 300 started at 06:12; the live PID 300 started at 14:23, so the
    # tree belongs to a reused PID. `c2` recorded no start time, so PID-only attribution stands.
    sessions = [
        AgentSessionFacts(
            tool="claude",
            native_id="c1",
            pid=300,
            process_started_at="Wed Dec 10 06:12:44 2026",
            running_state="unknown",
        ),
        AgentSessionFacts(tool="claude", native_id="c2", pid=400, running_state="unknown"),
    ]

    def runner(argv: list[str], **_: Any) -> ex.CommandResult:
        if argv[0] == "ps":
            return ok_res(PS)
        return ok_res("", returncode=1)

    sample = mg.sample_memory(
        sessions,
        run=runner,
        platform="darwin",
        env={"MEM_GUARD_HOST_FIXTURE": "level=normal free_pct=60"},
    )

    assert sample.per_session_rss_mb["claude-c1"] is None
    assert mg.session_memory(sample, "claude-c1") == "NA"
    assert sample.per_session_rss_mb["claude-c2"] == 120000 // 1024
    # The reused PID's tree still counts once toward the host total, as an unmanaged tree.
    assert sample.total_agent_rss_mb == (650000 + 120000 + 10000 + 120000 + 610000) // 1024


def test_sample_memory_degrades_when_ps_fails() -> None:
    sessions = [AgentSessionFacts(tool="claude", native_id="c1", pid=300, running_state="running")]
    sample = mg.sample_memory(
        sessions,
        run=lambda *_, **__: ok_res("", returncode=1),
        platform="darwin",
        env={"MEM_GUARD_HOST_FIXTURE": "level=critical free_pct=4"},
    )
    assert sample.blocked is True
    assert sample.pressure_state == "block"
    assert sample.total_agent_rss_mb == 0
    assert sample.per_session_rss_mb == {"claude-c1": None}
    assert mg.session_memory(sample, "claude-c1") == "NA"


def test_format_memory_rounding() -> None:
    assert mg.format_memory(None) == "NA"
    assert mg.format_memory(347.4) == "~350 MB"
    assert mg.format_memory(1536) == "~1.5 GB"


# ---- AC1: host pressure, evaluate & check parity with mem-guard.sh ----------


def test_read_host_darwin_linux_unsupported_and_fixture(tmp_path: Path) -> None:
    def darwin_runner(argv: list[str], **_: Any) -> ex.CommandResult:
        if argv[0] == "sysctl":
            return ok_res("4\n")
        return ok_res(
            "The system has 17179869184 (4194304 pages)\nSystem-wide memory free percentage: 7%\n"
        )

    h = mg.read_host(run=darwin_runner, platform="darwin", env={})
    assert (h.level, h.free_pct) == ("critical", 7.0)
    assert h.available_mb == round(16384 * 0.07)

    h_fail = mg.read_host(run=lambda *_, **__: ok_res("", returncode=1), platform="darwin", env={})
    assert (h_fail.level, h_fail.free_pct) == ("unknown", None)

    meminfo = tmp_path / "meminfo"
    meminfo.write_text(
        "MemTotal:       32768000 kB\nMemFree:         1000000 kB\nMemAvailable:    8192000 kB\n"
    )
    h_linux = mg.read_host(platform="linux", env={}, meminfo_path=meminfo)
    assert (h_linux.level, h_linux.free_pct, h_linux.available_mb) == ("n/a", 25.0, 8000)

    h_linux_missing = mg.read_host(platform="linux", env={}, meminfo_path=tmp_path / "missing")
    assert (h_linux_missing.level, h_linux_missing.free_pct) == ("unknown", None)

    assert mg.read_host(platform="win32", env={}).level == "unknown"

    h_fix = mg.read_host(env={"MEM_GUARD_HOST_FIXTURE": "level=warn free_pct=15"})
    assert (h_fix.level, h_fix.free_pct) == ("warn", 15.0)


def test_evaluate_thresholds_and_edge_cases() -> None:
    cfg = mg.GuardConfig()
    host = lambda level="normal", free=None: mg.HostPressure(level, free, 0, "t")  # noqa: E731

    assert mg.evaluate(host("normal", 60.0), [], cfg).status == "ok"
    assert mg.evaluate(host("normal", 20.0), [], cfg).status == "ok"
    assert mg.evaluate(host("normal", 19.9), [], cfg).status == "warn"
    assert mg.evaluate(host("normal", 8.1), [], cfg).status == "warn"
    assert mg.evaluate(host("normal", 8.0), [], cfg).status == "block"
    assert mg.evaluate(host("normal", 0.0), [], cfg).status == "block"

    # OS level drives verdict even with plenty free.
    assert mg.evaluate(host("warn", 70.0), [], cfg).status == "warn"
    assert mg.evaluate(host("critical", 70.0), [], cfg).status == "block"

    # Per-session and total agent estimates only warn, never block (including opencode).
    big_oc = mg.SessionMem(
        "opencode pid 800", "unmanaged", 800, "", "opencode", 2, 5000 * 1024, "live", (800, 801)
    )
    v_session = mg.evaluate(host("normal", 60.0), [big_oc], cfg)
    assert v_session.status == "warn"
    assert "opencode pid 800" in v_session.reasons[0]

    cfg_total = mg.GuardConfig(agents_warn_mb=1000, session_warn_mb=0)
    two = [
        mg.SessionMem("s1", "unmanaged", 1, "", "claude", 1, 600 * 1024, "live", (1,)),
        mg.SessionMem("s2", "unmanaged", 2, "", "opencode", 1, 600 * 1024, "live", (2,)),
    ]
    assert mg.evaluate(host("normal", 60.0), two, cfg_total).status == "warn"

    # Gone sessions are ignored.
    gone = mg.SessionMem("dead", "session", -1, "", "-", 0, None, "gone", ())
    assert mg.evaluate(host("normal", 60.0), [gone], cfg).status == "ok"

    # macOS unknown OS level with healthy free % stays unknown (degraded), while low free % escalates to block.
    v_deg = mg.evaluate(host("unknown", 70.0), [], cfg)
    assert v_deg.status == "unknown"
    assert "unreadable" in v_deg.reasons[0]
    assert mg.evaluate(host("unknown", 5.0), [], cfg).status == "block"

    # Warnings from free % or session estimates supersede the degraded unknown; only ok stays unknown.
    assert mg.evaluate(host("unknown", 15.0), [], cfg).status == "warn"
    assert mg.evaluate(host("unknown", 70.0), [big_oc], cfg).status == "warn"

    # Linux has no OS level by design ("n/a") and judges on free % alone.
    assert mg.evaluate(host("n/a", 70.0), [], cfg).status == "ok"
    assert mg.evaluate(host("unknown", None), [], cfg).status == "unknown"


def test_check_blocks_warnings_and_overrides_match_mem_guard_sh() -> None:
    base_env = {"MEM_GUARD_PS_FIXTURE": "/nonexistent-ps-fixture"}

    ok = mg.check(env={**base_env, "MEM_GUARD_HOST_FIXTURE": "level=normal free_pct=70"})
    assert (ok.blocked, ok.exit_code, ok.message) == (False, 0, "")

    warn = mg.check(
        "fovea start", env={**base_env, "MEM_GUARD_HOST_FIXTURE": "level=warn free_pct=15"}
    )
    assert (warn.blocked, warn.exit_code) == (False, 0)
    assert "WARNING (fovea start)" in warn.message

    crit_env = {**base_env, "MEM_GUARD_HOST_FIXTURE": "level=critical free_pct=5"}
    blocked = mg.check("fovea start", env=crit_env)
    assert (blocked.blocked, blocked.exit_code) == (True, mg.EXIT_BLOCKED)
    assert "BLOCKED (fovea start)" in blocked.message
    assert "no session was killed" in blocked.message

    forced = mg.check("fovea start", force=True, env=crit_env)
    assert (forced.blocked, forced.exit_code) == (False, 0)
    assert "OVERRIDE (fovea start)" in forced.message

    env_override = mg.check("fovea start", env={**crit_env, "MEM_GUARD_OVERRIDE": "1"})
    assert (env_override.blocked, env_override.exit_code) == (False, 0)
    assert "OVERRIDE" in env_override.message

    zero_not_override = mg.check("fovea start", env={**crit_env, "MEM_GUARD_OVERRIDE": "0"})
    assert (zero_not_override.blocked, zero_not_override.exit_code) == (True, mg.EXIT_BLOCKED)

    disabled = mg.check(cfg=mg.GuardConfig(guard=False), env=crit_env)
    assert (disabled.blocked, disabled.exit_code, disabled.message) == (False, 0, "")

    # Fail-open vs fail-closed on unreadable pressure (and degraded unknown OS level).
    unk_open = mg.check(env={**base_env, "MEM_GUARD_HOST_FIXTURE": "level=unknown"})
    assert (unk_open.blocked, unk_open.exit_code) == (False, 0)
    assert "cannot read memory pressure; not blocking" in unk_open.message

    unk_closed = mg.check(
        cfg=mg.GuardConfig(fail_closed=True),
        env={**base_env, "MEM_GUARD_HOST_FIXTURE": "level=unknown free_pct=70"},
    )
    assert (unk_closed.blocked, unk_closed.exit_code) == (True, mg.EXIT_BLOCKED)

    unk_closed_warn_only = mg.check(
        cfg=mg.GuardConfig(fail_closed=True),
        env={**base_env, "MEM_GUARD_HOST_FIXTURE": "level=unknown free_pct=15"},
    )
    assert (unk_closed_warn_only.blocked, unk_closed_warn_only.exit_code) == (False, 0)
    assert "WARNING" in unk_closed_warn_only.message

    unk_closed_forced = mg.check(
        force=True,
        cfg=mg.GuardConfig(fail_closed=True),
        env={**base_env, "MEM_GUARD_HOST_FIXTURE": "level=unknown"},
    )
    assert (unk_closed_forced.blocked, unk_closed_forced.exit_code) == (False, 0)

    quiet_block = mg.check(quiet=True, env=crit_env)
    assert (quiet_block.blocked, quiet_block.exit_code, quiet_block.message) == (
        True,
        mg.EXIT_BLOCKED,
        "",
    )


# ---- commands/start.py integration (native guard, no mem-guard.sh on PATH) ---


@pytest.fixture
def launch_repo(state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "fake-bin"
    install_fakes(bin_dir)
    # Put only fake-bin and system dirs on PATH (no ~/.local/bin/mem-guard.sh).
    sys_dirs = [
        p for p in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin") if Path(p).is_dir()
    ]
    monkeypatch.setenv("PATH", ":".join([str(bin_dir), *sys_dirs]))
    for name, var in (
        ("gh", "FAKE_GH_STATE"),
        ("claude", "FAKE_CLAUDE_STATE"),
        ("oc", "FAKE_OC_STATE"),
    ):
        monkeypatch.setenv(var, str(tmp_path / f"{name}-state.json"))
    monkeypatch.setenv("FAKE_OC_LOG", str(tmp_path / "oc.log"))
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode-config"))
    monkeypatch.setenv("MEM_GUARD_PS_FIXTURE", str(tmp_path / "no-ps"))
    origin = tmp_path / "remote" / "widget.git"
    origin.parent.mkdir()
    import subprocess

    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    projects = tmp_path / "projects"
    projects.mkdir()
    repo = make_repo(projects / "widget")
    git(repo, "remote", "set-url", "origin", str(origin))
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "fetch", "-q", "origin")
    git(repo, "remote", "set-head", "origin", "main")
    return repo


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


def test_start_blocks_with_exit_3_before_worktree_and_overrides_work(
    launch_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MEM_GUARD_HOST_FIXTURE", "level=critical free_pct=4")
    monkeypatch.delenv("MEM_GUARD_OVERRIDE", raising=False)

    # Blocked launch exits 3 and creates neither worktree nor workstream nor tracker write.
    rc, out, err = run_cli(
        "start", "7", "--tool", "claude", "--launcher", "bg", "--dir", str(launch_repo)
    )
    assert rc == 3
    assert out == ""
    assert "memory guard blocked the launch" in err
    assert "BLOCKED (fovea start)" in err
    assert "no session was killed" in err
    assert not (launch_repo.parent / "Is7-build-widget-part-7").exists()
    assert query.list_index() == []

    # MEM_GUARD_OVERRIDE=0 does not override.
    monkeypatch.setenv("MEM_GUARD_OVERRIDE", "0")
    rc, _, _ = run_cli(
        "start", "7", "--tool", "claude", "--launcher", "bg", "--dir", str(launch_repo)
    )
    assert rc == 3
    assert not (launch_repo.parent / "Is7-build-widget-part-7").exists()

    # launcher=none launches nothing locally, so it is never guarded even under critical pressure.
    monkeypatch.delenv("MEM_GUARD_OVERRIDE", raising=False)
    rc, out, err = run_cli("start", "9", "--launcher", "none", "--dir", str(launch_repo))
    assert rc == 0, err
    assert "launched=no" in out
    assert (launch_repo.parent / "Is9-build-widget-part-9").is_dir()

    # --force overrides the block, announces OVERRIDE on stderr, and keeps stdout clean key=value.
    rc, out, err = run_cli(
        "start", "7", "--tool", "claude", "--launcher", "bg", "--force", "--dir", str(launch_repo)
    )
    assert rc == 0, err
    assert "OVERRIDE (fovea start)" in err
    assert "launched=yes" in out
    assert "OVERRIDE" not in out

    # MEM_GUARD_OVERRIDE=1 also overrides without --force, without leaking into the spawned child.
    seen_child_env: list[str | None] = []
    real_launch = cmd_start.launch.launch_session

    def spy_launch(**kwargs: Any) -> Any:
        import os as _os

        seen_child_env.append(_os.environ.get("MEM_GUARD_OVERRIDE"))
        return real_launch(**kwargs)

    monkeypatch.setenv("MEM_GUARD_OVERRIDE", "1")
    monkeypatch.setattr(cmd_start.launch, "launch_session", spy_launch)
    rc, out, err = run_cli(
        "start", "8", "--tool", "claude", "--launcher", "bg", "--dir", str(launch_repo)
    )
    assert rc == 0, err
    assert "OVERRIDE (fovea start)" in err
    assert "launched=yes" in out
    assert seen_child_env == [None]
    import os

    assert os.environ.get("MEM_GUARD_OVERRIDE") == "1"


def test_discuss_blocks_overrides_and_skips_launcher_none(
    launch_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MEM_GUARD_HOST_FIXTURE", "level=critical free_pct=3")
    monkeypatch.delenv("MEM_GUARD_OVERRIDE", raising=False)

    # Blocked when launching a real session:
    rc, out, err = run_cli("discuss", "architecture", "--launcher", "bg", "--dir", str(launch_repo))
    assert rc == 3
    assert out == ""
    assert "BLOCKED (fovea discuss)" in err

    # launcher=none is not guarded:
    rc, out, err = run_cli(
        "discuss", "architecture", "--launcher", "none", "--dir", str(launch_repo)
    )
    assert rc == 0, err
    assert "launched=no" in out

    # Warning under tight memory prints to stderr and proceeds:
    monkeypatch.setenv("MEM_GUARD_HOST_FIXTURE", "level=warn free_pct=14")
    rc, out, err = run_cli("discuss", "architecture", "--launcher", "bg", "--dir", str(launch_repo))
    assert rc == 0, err
    assert "WARNING (fovea discuss)" in err
    assert "launched=yes" in out


def test_launch_warns_with_per_session_estimate_from_a_process_snapshot(
    launch_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ps_fixture = tmp_path / "ps-fixture"
    ps_fixture.write_text("2147483646 1 5000000 Wed Dec 10 14:23:01 2026 /usr/local/bin/claude\n")
    monkeypatch.setenv("MEM_GUARD_PS_FIXTURE", str(ps_fixture))
    monkeypatch.setenv("MEM_GUARD_HOST_FIXTURE", "level=normal free_pct=70")
    monkeypatch.delenv("MEM_GUARD_OVERRIDE", raising=False)

    rc, out, err = run_cli("discuss", "architecture", "--launcher", "bg", "--dir", str(launch_repo))
    assert rc == 0, err
    assert "WARNING (fovea discuss)" in err
    assert "claude pid 2147483646 [?] uses ~4.8 GB (> 4096 MB per-session warning)" in err
    assert "largest sessions (estimates): claude pid 2147483646 [?] ~4.8 GB" in err
    assert "launched=yes" in out


def test_untracked_workstream_label_supports_v0_and_legacy(tmp_path: Path) -> None:
    v0_wt = tmp_path / "v0" / "sub"
    v0_wt.mkdir(parents=True)
    (tmp_path / "v0" / ".workstream.json").write_text(
        json.dumps(
            {
                "schema_version": 0,
                "id": "ws-0123456789ab",
                "slug": "native guard",
                "tickets": [{"provider": "github", "id": "81"}],
            }
        )
    )
    assert mg.workstream_label(str(v0_wt)) == "81"

    legacy_wt = tmp_path / "leg"
    legacy_wt.mkdir()
    (legacy_wt / ".workstream.json").write_text(json.dumps({"version": 1, "key": "Is191"}))
    assert mg.workstream_label(str(legacy_wt)) == "Is191"
