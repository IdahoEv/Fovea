"""Claude and OpenCode running checks, launchers, the shared launch flow, and `fovea takeover` (ADR-0004/5/9)."""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from fakes import tab_script_path
from fovea import cli
from fovea.adapters import exec as ex
from fovea.adapters.agent import claude, detect, opencode
from fovea.adapters.exec import CommandResult
from fovea.adapters.launcher import claude as claude_launcher
from fovea.adapters.launcher import display
from fovea.adapters.launcher import opencode as opencode_launcher
from fovea.commands import launch, runtime
from fovea.contracts import (
    DISPLAY_HEADLESS,
    DISPLAY_TERMINAL,
    AgentSessionFacts,
    LaunchResult,
    LaunchSpec,
    StopResult,
)
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query


def runner(responses: dict[str, CommandResult]) -> Any:
    def run(argv: list[str], **_: Any) -> CommandResult:
        for prefix, result in responses.items():
            if " ".join(argv).startswith(prefix):
                return result
        raise AssertionError(f"unexpected command {argv}")

    return run


def ok(stdout: str = "") -> CommandResult:
    return CommandResult(0, stdout, "")


def test_claude_running_state_uses_process_file_pid_and_start_time(state_root: Path) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    sessions = Path(env["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True)
    me = os.getpid()
    (sessions / f"{me}.json").write_text(
        json.dumps({"pid": me, "sessionId": "live", "procStart": "Mon Nov 30 10:00:00 2026"}), encoding="utf-8"
    )
    same_start = runner({"ps": ok("Mon  Nov 30 10:00:00 2026\n"), "claude agents": ok("[]")})
    assert claude.running_state("live", env=env, run=same_start) == "running"

    reused_pid = runner({"ps": ok("Tue Dec  1 09:00:00 2026\n"), "claude agents": ok("[]")})
    assert claude.running_state("live", env=env, run=reused_pid) == "not_running"

    background = runner({"claude agents": ok(json.dumps([{"sessionId": "bg1", "pid": 1}]))})
    assert claude.running_state("bg1", env=env, run=background) == "running"
    assert claude.running_state("gone", env=env, run=background) == "not_running"

    broken = runner({"claude agents": CommandResult(1, "", "boom")})
    assert claude.running_state("gone", env=env, run=broken) == "unknown"


def test_claude_hook_payload_and_end_reasons(state_root: Path) -> None:
    facts = claude.facts_from_payload(
        {"session_id": "s", "cwd": "/w", "source": "resume", "transcript_path": "/t.jsonl", "reason": "x"},
        {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]},
    )
    assert (facts.tool, facts.native_id, facts.cwd, facts.entry, facts.transcript_path) == (
        "claude", "s", "/w", "resume", "/t.jsonl",
    )
    assert [claude.end_reason(r) for r in ("clear", "prompt_input_exit", "logout", "other")] == [
        "clear", "exit", "exit", "unknown",
    ]
    assert claude.parse_hook_payload("") == {} and claude.parse_hook_payload("[1]") == {}


def test_opencode_session_in_a_removed_directory_is_looked_up_by_id(tmp_path: Path) -> None:
    gone = str(tmp_path / "removed-worktree")
    deleted = runner({"opencode api session.get --param sessionID=ses_x": CommandResult(1, "", "Session not found: ses_x")})
    assert opencode.running_state("ses_x", gone, run=deleted) == "removed"
    assert opencode.running_state("ses_x", gone, run=runner({"opencode api session.get --param sessionID=ses_x": ok("{}")})) == "unknown"
    down = runner({"opencode api session.get --param sessionID=ses_x": CommandResult(1, "", "connection refused")})
    assert opencode.running_state("ses_x", gone, run=down) == "unknown"
    assert opencode.running_state("ses_x", gone, caller_native_id="ses_x", run=deleted) == "running"


def test_opencode_running_state_from_session_list(tmp_path: Path) -> None:
    listing = json.dumps(
        [
            {"id": "ses_old", "directory": str(tmp_path), "time": {"updated": 1}},
            {"id": "ses_new", "directory": str(tmp_path), "time": {"updated": 5}},
            {"id": "ses_elsewhere", "directory": "/other", "time": {"updated": 9}},
        ]
    )
    run = runner({
        "opencode session list": ok(listing),
        "opencode api session.get --param sessionID=ses_gone": CommandResult(1, "", "Session not found: ses_gone"),
    })
    assert opencode.listed_native_ids(str(tmp_path), run) == ["ses_new", "ses_old"]
    assert opencode.running_state("ses_gone", str(tmp_path), run=run) == "removed"
    assert opencode.running_state("ses_new", str(tmp_path), caller_native_id="ses_new", run=run) == "running"
    assert opencode.running_state("ses_old", str(tmp_path), caller_native_id="ses_new", run=run) == "unknown"
    failing = runner({"opencode session list": CommandResult(1, "", "no server")})
    assert opencode.running_state("ses_new", str(tmp_path), run=failing) == "unknown"


def opencode_world(
    monkeypatch: pytest.MonkeyPatch, listed: list[str], known: set[str]
) -> tuple[list[str], list[str]]:
    """A fake OpenCode: where `session list` ran, and the IDs `session.get` was asked for."""
    lists: list[str] = []
    gets: list[str] = []

    def project_ids(cwd: str, *_: Any, **__: Any) -> frozenset[str]:
        lists.append(cwd)
        return frozenset(listed)

    def exists(native_id: str, *_: Any) -> bool:
        gets.append(native_id)
        return native_id in known

    monkeypatch.setattr(opencode, "project_native_ids", project_ids)
    monkeypatch.setattr(opencode, "session_exists", exists)
    return lists, gets


def oc_record(native_id: str, cwd: Path) -> dict[str, Any]:
    return {"id": f"opencode-{native_id}", "tool": "opencode", "native_id": native_id, "cwd": str(cwd)}


def test_one_opencode_list_serves_every_worktree_of_a_repo(
    repo: Path, worktree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lists, gets = opencode_world(monkeypatch, ["ses_a", "ses_b"], set())
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    check = runtime.running_check()

    assert [check(oc_record(n, d)) for n, d in (("ses_a", repo), ("ses_b", worktree), ("ses_a", plain))] == ["unknown"] * 3
    assert lists == [str(repo), str(plain)] and gets == []


def test_opencode_sessions_the_list_lacks_are_looked_up_once_each(
    repo: Path, worktree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lists, gets = opencode_world(monkeypatch, ["ses_a"], {"ses_child"})
    records = [oc_record("ses_a", repo), oc_record("ses_child", worktree), oc_record("ses_gone", repo),
               oc_record("ses_left", tmp_path / "removed")]
    check = runtime.running_check("", None, records)

    assert [check(r) for r in records] == ["unknown", "unknown", "removed", "removed"]
    assert lists == [str(repo)] and sorted(gets) == ["ses_child", "ses_gone", "ses_left"]


def test_calling_opencode_session_is_never_looked_up(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lists, gets = opencode_world(monkeypatch, ["ses_a"], set())
    caller, other = oc_record("ses_child", repo), oc_record("ses_gone", repo)
    check = runtime.running_check(caller["id"], None, [caller, other])

    assert check(caller) == "running" and check(other) == "removed"
    assert gets == ["ses_gone"]


def test_opencode_lookups_run_four_at_a_time() -> None:
    together = threading.Barrier(opencode.LOOKUP_WORKERS, timeout=5)
    lock, active, most = threading.Lock(), 0, 0

    def run(argv: list[str], **_: Any) -> CommandResult:
        nonlocal active, most
        with lock:
            active += 1
            most = max(most, active)
        together.wait()
        with lock:
            active -= 1
        return ok("{}")

    ids = [f"ses_{n}" for n in range(8)]
    assert opencode.sessions_exist(ids, run) == dict.fromkeys(ids, True)
    assert most == 4


def test_launcher_argv(tmp_path: Path) -> None:
    spec = LaunchSpec(tool="claude", worktree=str(tmp_path), kickoff_path="k", label="[PLAN] Is7 add widget",
                      native_id="1111", permission_mode="plan")
    assert claude_launcher.argv(spec, "go") == [
        "claude", "--bg", "--name", "[PLAN] Is7 add widget", "--permission-mode", "plan", "go",
    ]
    oc = LaunchSpec(tool="opencode", worktree=str(tmp_path), kickoff_path="k", label="Is7", native_id="ses_x")
    assert opencode_launcher.argv(oc, "go") == ["opencode", "run", "--session", "ses_x", "--title", "Is7", "go"]
    headless_message = opencode_launcher.message(oc, "go")
    assert "headless" in headless_message and "[!]" in headless_message and "end your turn" in headless_message

    interactive = LaunchSpec(
        tool="opencode", worktree=str(tmp_path), kickoff_path="k", label="Is7", native_id="ses_x",
        display=DISPLAY_TERMINAL,
    )
    assert opencode_launcher.argv(interactive, "go") == [
        "opencode", "--session", "ses_x", "--prompt", "go",
    ]
    interactive_message = opencode_launcher.message(interactive, "go")
    assert "interactive" in interactive_message and "`question` tool" in interactive_message
    assert "end your turn" not in interactive_message


def test_display_target_selection() -> None:
    gui = {"TERM_PROGRAM": "iTerm.app"}
    assert display.target_for("opencode-headless", env=gui, platform="darwin") == DISPLAY_HEADLESS
    assert display.target_for("opencode-terminal", env={}, platform="linux") == DISPLAY_TERMINAL
    assert display.target_for("opencode", env=gui, platform="darwin") == DISPLAY_TERMINAL
    assert display.target_for("opencode", env={"TERM_PROGRAM": "Apple_Terminal"}, platform="darwin") == DISPLAY_TERMINAL
    assert display.target_for("opencode", env={}, platform="darwin") == DISPLAY_HEADLESS
    assert display.target_for("opencode", env=gui, platform="linux") == DISPLAY_HEADLESS
    # tmux/vscode panes are not plain GUI terminals the tab scripts can drive; auto stays headless there.
    assert display.target_for("opencode", env={"TERM_PROGRAM": "tmux"}, platform="darwin") == DISPLAY_HEADLESS
    assert display.target_for("opencode", env={"TERM_PROGRAM": "vscode"}, platform="darwin") == DISPLAY_HEADLESS
    assert display.target_for("opencode-terminal", env={"TERM_PROGRAM": "tmux"}, platform="darwin") == DISPLAY_TERMINAL


def test_opencode_launch_sets_pwd_and_tells_the_session_its_id(tmp_path: Path) -> None:
    kickoff = tmp_path / "kickoff.md"
    kickoff.write_text("Run `fovea prompt kickoff`.", encoding="utf-8")
    seen: dict[str, Any] = {}

    def spawn(argv: list[str], **kwargs: Any) -> Any:
        seen.update(argv=argv, **kwargs)
        return SimpleNamespace(pid=42)

    spec = LaunchSpec(tool="opencode", worktree=str(tmp_path), kickoff_path=str(kickoff), label="Is7",
                      native_id="ses_foveaabc", log_path=str(tmp_path / "launch.log"))
    result = opencode_launcher.launch(spec, lambda s, argv: display.open(s, argv, spawn=spawn))
    assert result.launched and result.native_id == "ses_foveaabc"
    assert seen["cwd"] == str(tmp_path) and seen["env"]["PWD"] == str(tmp_path)
    assert seen["argv"][:4] == ["opencode", "run", "--session", "ses_foveaabc"]
    assert seen["argv"][-1].startswith("Your Fovea session ID is `opencode-ses_foveaabc`")
    assert "fovea prompt kickoff --session opencode-ses_foveaabc" in seen["argv"][-1]
    assert seen["argv"][-1].endswith("Run `fovea prompt kickoff`.")
    assert opencode_launcher.assign_native_id().startswith("ses_fovea")


BOTH_HOSTS = {
    "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "c1", "CLAUDE_PID": "200",
    "OPENCODE": "1", "OPENCODE_SESSION_ID": "ses_o",
}


@pytest.mark.parametrize(
    "lineage, expected",
    [
        ([(300, "/bin/zsh"), (250, "/opt/homebrew/bin/opencode"), (200, "claude")], "opencode"),
        ([(300, "/bin/zsh"), (200, "claude"), (150, "/bin/zsh"), (100, "opencode")], "claude"),
        # Claude's process can be named after its version, so CLAUDE_PID identifies it.
        ([(300, "/bin/zsh"), (200, "2.1.346"), (100, "opencode")], "claude"),
        ([(300, "/bin/zsh"), (250, "/cache/opencode/bin/opencode-pty"), (1, "launchd")], "opencode"),
        ([(300, "/bin/zsh"), (250, "/lib/opencode-ai/bin/.opencode"), (200, "claude")], "opencode"),
        ([(300, "/bin/zsh"), (1, "launchd")], ""),
        ([], ""),
    ],
)
def test_with_both_hosts_variables_the_nearest_ancestor_host_is_the_caller(
    lineage: list[tuple[int, str]], expected: str
) -> None:
    assert detect.calling_tool(BOTH_HOSTS, lineage=lambda: lineage) == expected


def test_one_hosts_variables_need_no_process_lookup() -> None:
    def lineage() -> list[tuple[int, str]]:
        raise AssertionError("not needed")

    assert detect.calling_tool({"CLAUDECODE": "1"}, lineage=lineage) == "claude"
    assert detect.calling_tool({"OPENCODE": "1"}, lineage=lineage) == "opencode"
    assert detect.calling_tool({}, lineage=lineage) == ""


def test_process_lineage_walks_parents_nearest_first() -> None:
    table = "    1     0 /sbin/launchd\n  10     1 /Apps/Herdr Core.app/hold\n  20    10 opencode\n  30    20 /bin/zsh\n"

    def run(argv: list[str], **kwargs: Any) -> CommandResult:
        return CommandResult(0, table, "")

    assert detect.process_lineage(30, run) == [
        (30, "/bin/zsh"), (20, "opencode"), (10, "/Apps/Herdr Core.app/hold"), (1, "/sbin/launchd"),
    ]
    assert detect.process_lineage(30, lambda argv, **kwargs: CommandResult(1, "", "no")) == []


@pytest.mark.parametrize("launcher", ["claude", "opencode"])
def test_launched_agents_do_not_inherit_the_callers_session(
    launcher: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key, value in {**BOTH_HOSTS, "CLAUDE_CONFIG_DIR": str(tmp_path)}.items():
        monkeypatch.setenv(key, value)
    seen = _launch_env(launcher, tmp_path)
    assert not set(BOTH_HOSTS) & set(seen)
    assert seen["CLAUDE_CONFIG_DIR"] == str(tmp_path) and seen["PWD"] == str(tmp_path)


def test_every_session_id_variable_is_stripped_from_launched_agents() -> None:
    session_vars = {var for names in detect.SESSION_ENV_VARS.values() for var in names}
    assert session_vars <= set(ex.CALLER_VARS)


@pytest.mark.parametrize("launcher", ["claude", "opencode"])
def test_detached_launchers_do_not_inherit_the_callers_terminal(
    launcher: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HC_TERMINAL_ID", "caller-terminal")
    monkeypatch.setenv("HC_SCOPE", "caller-scope")
    seen = _launch_env(launcher, tmp_path)
    assert "HC_TERMINAL_ID" not in seen and "HC_SCOPE" not in seen


def _launch_env(launcher: str, tmp_path: Path) -> dict[str, str]:
    kickoff = tmp_path / "kickoff.md"
    kickoff.write_text("go", encoding="utf-8")
    spec = LaunchSpec(tool=launcher, worktree=str(tmp_path), kickoff_path=str(kickoff),
                      log_path=str(tmp_path / "launch.log"))
    seen: dict[str, Any] = {}

    def record(argv: list[str], **kwargs: Any) -> Any:
        seen.update(kwargs["env"])
        return CommandResult(0, "", "") if launcher == "claude" else SimpleNamespace(pid=42)

    if launcher == "claude":
        claude_launcher.launch(spec, run=record)
    else:
        opencode_launcher.launch(spec, lambda s, argv: display.open(s, argv, spawn=record))
    return seen


def _bin_with_fake_opencode(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "opencode"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    return bin_dir


def _tab_script_path(osascript_text: str) -> Path:
    path = tab_script_path(osascript_text)
    assert path is not None, osascript_text
    return path


def test_terminal_display_opens_a_tab_with_the_tui_command(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    def run(argv: list[str], **kwargs: Any) -> CommandResult:
        seen.update(argv=argv, **kwargs)
        return CommandResult(0, "", "")

    fake_oc = _bin_with_fake_opencode(tmp_path) / "opencode"
    spec = LaunchSpec(tool="opencode", worktree=str(tmp_path), kickoff_path="k", display=DISPLAY_TERMINAL)
    result = display.open(
        spec, ["opencode", "--session", "ses_x", "--prompt", "line 1\nline 2"],
        run=run,
        env={
            "TERM_PROGRAM": "iTerm.app", "PATH": str(fake_oc.parent),
            "XDG_STATE_HOME": str(tmp_path / "state"), "HC_TERMINAL_ID": "caller-terminal",
            "OPENCODE_API_KEY": "sk-secret", "FOVEA_TOKEN": "secret",
        },
    )

    assert result.launched and result.artifacts == (str(_tab_script_path(seen["argv"][2])),)
    script = seen["argv"][2]
    assert seen["argv"][:2] == ["osascript", "-e"] and seen["env"]["PWD"] == str(tmp_path)
    # The launch command is delivered as a script file; only its path is typed into the tab shell.
    tab_script = _tab_script_path(script)
    assert str(tab_script) in script and str(tmp_path) not in script
    body = tab_script.read_text(encoding="utf-8")
    assert str(tmp_path) in body
    assert "--session ses_x" in body and "line 1\nline 2" in body
    # The tab shell's PATH can differ from the caller's, so the script carries the resolved absolute path.
    assert str(fake_oc) in body
    # State and config roots follow the caller, not the tab shell's rc environment.
    assert shlex.quote(str(fake_oc.parent)) in body
    assert f"export XDG_STATE_HOME={shlex.quote(str(tmp_path / 'state'))}" in body
    assert "caller-terminal" not in body and "export HC_" not in body
    # Only path-valued keys are exported; credential-shaped variables stay off disk.
    assert "sk-secret" not in body and "FOVEA_TOKEN" not in body and "OPENCODE_API_KEY" not in body
    assert tab_script.parent != tmp_path  # a private temp file, not left in the worktree
    assert tab_script.stat().st_mode & 0o077 == 0
    assert 'tell application "Terminal"' in script
    assert "make new tab at end of tabs of front window" in script and "in newTab" in script
    assert "in last tab" not in script and "delay 0.2" not in script


def test_terminal_tab_delivers_untrusted_prompt_via_script_file_not_typed_text(tmp_path: Path) -> None:
    # A fish login shell reads \' and \\ as escapes inside single quotes, so shlex-quoted kickoff
    # text typed into the tab can land a $(...) payload in double quotes and execute it. The typed
    # line must carry only file paths; the script file runs under /bin/sh whatever the login shell.
    seen: dict[str, Any] = {}

    def run(argv: list[str], **kwargs: Any) -> CommandResult:
        seen.update(argv=argv, **kwargs)
        return CommandResult(0, "", "")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    args_out = tmp_path / "args.json"
    fake_oc = bin_dir / "opencode"
    fake_oc.write_text(
        f"#!{sys.executable}\nimport json, os, sys\n"
        "json.dump({'argv': sys.argv[1:], 'cwd': os.getcwd()}, open(os.environ['FAKE_ARGS_OUT'], 'w'))\n",
        encoding="utf-8",
    )
    fake_oc.chmod(0o755)
    pwned = tmp_path / "pwned"
    payload = "\\'$(touch " + str(pwned) + ")'\\'"
    spec = LaunchSpec(tool="opencode", worktree=str(tmp_path), kickoff_path="k", display=DISPLAY_TERMINAL)
    result = display.open(
        spec, ["opencode", "--prompt", payload],
        run=run, env={"TERM_PROGRAM": "Apple_Terminal", "PATH": str(bin_dir)},
    )
    assert result.launched
    osascript_text = seen["argv"][2]
    assert payload not in osascript_text and "$(touch" not in osascript_text

    tab_script = _tab_script_path(osascript_text)
    subprocess.run(
        [str(tab_script)], check=True, env={"FAKE_ARGS_OUT": str(args_out), "PATH": "/nonexistent"}
    )
    recorded = json.loads(args_out.read_text(encoding="utf-8"))
    assert recorded["argv"] == ["--prompt", payload]
    assert Path(recorded["cwd"]) == tmp_path.resolve()  # the script cd's to the worktree itself
    assert not pwned.exists()
    assert not tab_script.exists()  # the script removes itself before exec'ing the agent


def test_terminal_tab_does_not_pass_the_tab_shells_caller_variables_to_the_agent(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    def run(argv: list[str], **kwargs: Any) -> CommandResult:
        seen.update(argv=argv, **kwargs)
        return CommandResult(0, "", "")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    env_out = tmp_path / "env.json"
    fake_oc = bin_dir / "opencode"
    fake_oc.write_text(
        f"#!{sys.executable}\nimport json, os\n"
        "json.dump(dict(os.environ), open(os.environ['FAKE_ENV_OUT'], 'w'))\n",
        encoding="utf-8",
    )
    fake_oc.chmod(0o755)
    spec = LaunchSpec(tool="opencode", worktree=str(tmp_path), kickoff_path="k", display=DISPLAY_TERMINAL)
    assert display.open(spec, ["opencode"], run=run, env={"PATH": str(bin_dir)}).launched

    stale = {key: "stale" for key in ex.CALLER_VARS}
    subprocess.run(
        [str(_tab_script_path(seen["argv"][2]))],
        check=True, env={**stale, "FAKE_ENV_OUT": str(env_out), "PATH": "/nonexistent"},
    )
    assert not set(ex.CALLER_VARS) & set(json.loads(env_out.read_text(encoding="utf-8")))


def test_terminal_display_failure_is_clean(tmp_path: Path) -> None:
    spec = LaunchSpec(tool="opencode", worktree=str(tmp_path), kickoff_path="k", display=DISPLAY_TERMINAL)
    result = display.open(
        spec, ["opencode"], run=runner({"osascript": CommandResult(1, "", "tab denied")}),
        env={"PATH": str(_bin_with_fake_opencode(tmp_path))},
    )
    assert not result.launched and result.message == "could not open Terminal tab: tab denied"
    assert not list(tmp_path.glob("fovea-tab-*.sh"))  # the launch script is cleaned up on failure


def test_terminal_display_keeps_a_quoted_worktree_path_out_of_the_typed_text(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    def run(argv: list[str], **kwargs: Any) -> CommandResult:
        seen.update(argv=argv, **kwargs)
        return CommandResult(0, "", "")

    worktree = tmp_path / "a'b"
    worktree.mkdir()
    spec = LaunchSpec(tool="opencode", worktree=str(worktree), kickoff_path="k", display=DISPLAY_TERMINAL)
    result = display.open(
        spec, ["opencode", "--session", "ses_x"], run=run,
        env={"TERM_PROGRAM": "Apple_Terminal", "PATH": str(_bin_with_fake_opencode(tmp_path))},
    )
    assert result.launched
    assert str(worktree) not in seen["argv"][2]  # only the /bin/sh script path is typed
    assert f"cd {shlex.quote(str(worktree))}" in _tab_script_path(seen["argv"][2]).read_text(encoding="utf-8")


def test_terminal_display_handles_a_worktree_path_with_a_space(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    def run(argv: list[str], **kwargs: Any) -> CommandResult:
        seen.update(argv=argv, **kwargs)
        return CommandResult(0, "", "")

    worktree = tmp_path / "a b"
    worktree.mkdir()
    spec = LaunchSpec(tool="opencode", worktree=str(worktree), kickoff_path="k", display=DISPLAY_TERMINAL)
    result = display.open(
        spec, ["opencode", "--session", "ses_x"], run=run,
        env={"TERM_PROGRAM": "Apple_Terminal", "PATH": str(_bin_with_fake_opencode(tmp_path))},
    )
    assert result.launched and _tab_script_path(seen["argv"][2]).exists()


def test_resume_line_never_shell_quotes_a_path_with_a_quote_or_backslash() -> None:
    assert launch.LAUNCHER_CHOICES == (
        "",
        "bg",
        "opencode",
        "opencode-terminal",
        "opencode-headless",
        "codex",
        "codex-herdr",
        "codex-terminal",
        "agy",
        "agy-herdr",
        "agy-terminal",
        "none",
    )
    assert launch.resume_line(Path("/tmp/plain"), "ses_x") == "cd /tmp/plain && opencode --session ses_x".replace(
        "cd ", "open=cd "
    )
    unsafe = launch.resume_line(Path("/tmp/a'b\\$(x)"), "ses_x")
    assert unsafe.startswith("open=opencode --session ses_x") and "cd '" not in unsafe
    c1 = launch.resume_line(Path("/tmp/a\x85b"), "ses_x")
    assert c1.startswith("open=opencode --session ses_x") and "cd " not in c1


def test_terminal_display_keeps_a_c1_worktree_path_out_of_the_typed_text(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    def run(argv: list[str], **kwargs: Any) -> CommandResult:
        seen.update(argv=argv, **kwargs)
        return CommandResult(0, "", "")

    worktree = tmp_path / "a\x85b"
    worktree.mkdir()
    spec = LaunchSpec(tool="opencode", worktree=str(worktree), kickoff_path="k", display=DISPLAY_TERMINAL)
    result = display.open(
        spec, ["opencode", "--session", "ses_x"], run=run,
        env={"TERM_PROGRAM": "Apple_Terminal", "PATH": str(_bin_with_fake_opencode(tmp_path))},
    )
    assert result.launched
    assert "\x85" not in seen["argv"][2]  # the control character stays in the file body
    assert "a\x85b" in _tab_script_path(seen["argv"][2]).read_text(encoding="utf-8")


def test_terminal_display_handles_a_worktree_path_with_a_double_quote(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    def run(argv: list[str], **kwargs: Any) -> CommandResult:
        seen.update(argv=argv, **kwargs)
        return CommandResult(0, "", "")

    worktree = tmp_path / 'a"b'
    worktree.mkdir()
    spec = LaunchSpec(tool="opencode", worktree=str(worktree), kickoff_path="k", display=DISPLAY_TERMINAL)
    result = display.open(
        spec, ["opencode", "--session", "ses_x"], run=run,
        env={"TERM_PROGRAM": "Apple_Terminal", "PATH": str(_bin_with_fake_opencode(tmp_path))},
    )
    assert result.launched and _tab_script_path(seen["argv"][2]).exists()


def test_terminal_display_missing_binary_fails_without_opening_a_tab(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> CommandResult:
        calls.append(argv)
        return CommandResult(0, "", "")

    empty = tmp_path / "empty-bin"
    empty.mkdir()
    spec = LaunchSpec(tool="opencode", worktree=str(tmp_path), kickoff_path="k", display=DISPLAY_TERMINAL)
    result = display.open(
        spec, ["opencode", "--session", "ses_x"], run=run,
        env={"TERM_PROGRAM": "Apple_Terminal", "PATH": str(empty)},
    )
    assert not result.launched and not calls and "opencode" in result.message


def test_terminal_command_strips_line_editor_control_characters(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    def run(argv: list[str], **kwargs: Any) -> CommandResult:
        seen.update(argv=argv, **kwargs)
        return CommandResult(0, "", "")

    payload = "start'" + "\x7f\x15\x1b\t" + ";touch /tmp/pwned;echo '"
    spec = LaunchSpec(tool="opencode", worktree=str(tmp_path), kickoff_path="k", display=DISPLAY_TERMINAL)
    result = display.open(
        spec, ["opencode", "--prompt", payload], run=run,
        env={"TERM_PROGRAM": "Apple_Terminal", "PATH": str(_bin_with_fake_opencode(tmp_path))},
    )
    assert result.launched
    script = seen["argv"][2]
    # DEL/Ctrl-U/ESC/tab would be read by the interactive line editor (delete, kill-line,
    # escape, completion) before the shell parser sees the quoting. The typed line carries only
    # paths now; the payload rides in the script file, read by /bin/sh instead of a line editor.
    for char in ("\x7f", "\x15", "\x1b", "\t"):
        assert char not in script
    body = _tab_script_path(script).read_text(encoding="utf-8")
    for char in ("\x7f", "\x15", "\x1b", "\t", ";touch /tmp/pwned;"):
        assert char in body


def test_unknown_display_target_fails_clean(tmp_path: Path) -> None:
    def forbidden_run(argv: list[str], **kwargs: Any) -> CommandResult:
        raise AssertionError(f"run called for unknown display: {argv}")

    def forbidden_spawn(argv: list[str], **kwargs: Any) -> Any:
        raise AssertionError(f"spawn called for unknown display: {argv}")

    spec = LaunchSpec(tool="opencode", worktree=str(tmp_path), kickoff_path="k", display="bogus")
    result = display.open(spec, ["opencode"], run=forbidden_run, spawn=forbidden_spawn, env={})
    assert not result.launched and "bogus" in result.message


@pytest.fixture
def ws(state_root: Path, worktree: Path) -> dict[str, Any]:
    return workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7"}], branch="Is7-add-widget",
        origin="ticket", env=LifecycleEnv(),
    )


def test_claude_launch_leaves_linking_to_the_session_start_hook(
    ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kickoff = worktree / "kickoff.md"
    kickoff.write_text("Run `fovea prompt kickoff`.", encoding="utf-8")
    seen: dict[str, Any] = {}

    def fake_launch(spec: LaunchSpec) -> LaunchResult:
        gitdir = paths.git_dir(worktree)
        assert gitdir is not None
        seen["pending"] = json.loads(paths.pending_launch_path(worktree).read_text(encoding="utf-8"))
        seen["native_id"] = spec.native_id
        return LaunchResult(tool="claude", launched=True, launcher_name="bg")

    monkeypatch.setattr(claude_launcher, "launch", fake_launch)
    env = LifecycleEnv()
    outcome = launch.launch_session(
        launcher="bg", worktree=worktree, kickoff_path=kickoff, label="Is7", env=env,
        workstream_id=ws["id"], role="lead", purpose="implement",
    )
    assert seen["pending"]["tool"] == "claude" and seen["pending"]["role"] == "lead" and seen["native_id"] == ""
    assert outcome.result.launched and outcome.session_id == "" and not outcome.linked
    assert query.list_sessions() == []

    started = session_lc.start_from_pending(
        AgentSessionFacts(tool="claude", native_id="spare-chosen", cwd=str(worktree)), env=env
    )
    rec = started.record
    assert rec["workstream_id"] == ws["id"] and rec["role"] == "lead" and rec["purpose"] == "implement"
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None and not (gitdir / "fovea-pending-launch.json").exists()


def test_opencode_launch_links_its_assigned_session_at_once(
    ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kickoff = worktree / "kickoff.md"
    kickoff.write_text("x", encoding="utf-8")
    monkeypatch.setattr(
        opencode_launcher, "launch",
        lambda spec, _open_display: LaunchResult(tool="opencode", launched=True, launcher_name="opencode", native_id=spec.native_id),
    )
    outcome = launch.launch_session(
        launcher="opencode-headless", worktree=worktree, kickoff_path=kickoff, label="Is7", env=LifecycleEnv(),
        workstream_id=ws["id"], role="lead", purpose="implement",
    )
    assert outcome.linked and outcome.session_id.startswith("opencode-ses_fovea")
    rec = query.read_session(outcome.session_id)
    assert rec is not None and rec["role"] == "lead" and rec["workstream_id"] == ws["id"]


def test_failed_launch_discards_pending_file(ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kickoff = worktree / "kickoff.md"
    kickoff.write_text("x", encoding="utf-8")
    monkeypatch.setattr(
        opencode_launcher, "launch",
        lambda spec, _open_display: LaunchResult(tool="opencode", launched=False, launcher_name="opencode", message="no opencode"),
    )
    outcome = launch.launch_session(
        launcher="opencode-headless", worktree=worktree, kickoff_path=kickoff, label="Is7", env=LifecycleEnv(),
        workstream_id=ws["id"], role="lead",
    )
    assert not outcome.result.launched
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None and not (gitdir / "fovea-pending-launch.json").exists()
    assert query.list_sessions() == []


def test_opencode_session_list_timeout_is_unknown_not_an_escape(tmp_path: Path) -> None:
    def hanging(argv: list[str], **_: Any) -> CommandResult:
        raise subprocess.TimeoutExpired(argv[0], 30)

    assert opencode.listed_native_ids(str(tmp_path), hanging) is None
    assert opencode.session_exists("ses_x", hanging) is None
    assert opencode.running_state("ses_x", str(tmp_path), run=hanging) == "unknown"


def test_terminal_launch_polling_retries_until_session_visible(
    ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kickoff = worktree / "kickoff.md"
    kickoff.write_text("x", encoding="utf-8")
    monkeypatch.setattr(opencode_launcher, "assign_native_id", lambda: "ses_poll")
    monkeypatch.setattr(
        opencode_launcher, "launch",
        lambda spec, _open_display: LaunchResult(tool="opencode", launched=True, launcher_name="opencode", native_id=spec.native_id),
    )
    polls = iter([[], [], ["ses_poll"]])
    monkeypatch.setattr(
        opencode, "listed_native_ids", lambda cwd, run=None, timeout=30: next(polls)
    )
    monkeypatch.setattr(launch.time, "sleep", lambda *_args: None)
    outcome = launch.launch_session(
        launcher="opencode-terminal", worktree=worktree, kickoff_path=kickoff, label="Is7", env=LifecycleEnv(),
        workstream_id=ws["id"], role="lead", purpose="implement",
    )
    assert outcome.result.launched and outcome.linked
    assert outcome.session_id == "opencode-ses_poll"


def test_terminal_launch_linked_before_confirmation_counts_as_launched(
    ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kickoff = worktree / "kickoff.md"
    kickoff.write_text("x", encoding="utf-8")
    env = LifecycleEnv()

    def fake_launch(spec: LaunchSpec, _open_display: Any) -> LaunchResult:
        session_lc.start_from_pending(
            AgentSessionFacts(tool="opencode", native_id=spec.native_id, cwd=str(worktree)), env=env
        )
        return LaunchResult(tool="opencode", launched=True, launcher_name="opencode", native_id=spec.native_id)

    monkeypatch.setattr(opencode_launcher, "launch", fake_launch)
    monkeypatch.setattr(launch, "_session_visible", lambda *_args: False)
    outcome = launch.launch_session(
        launcher="opencode-terminal", worktree=worktree, kickoff_path=kickoff, label="Is7", env=env,
        workstream_id=ws["id"], role="lead", purpose="implement",
    )
    assert outcome.result.launched and outcome.linked and outcome.session_id.startswith("opencode-ses_fovea")
    rec = query.read_session(outcome.session_id)
    assert rec is not None and rec["role"] == "lead" and rec["workstream_id"] == ws["id"]


def test_terminal_discuss_launch_linked_before_confirmation_counts_as_launched(
    worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kickoff = worktree / "kickoff.md"
    kickoff.write_text("x", encoding="utf-8")
    env = LifecycleEnv()

    def fake_launch(spec: LaunchSpec, _open_display: Any) -> LaunchResult:
        session_lc.start_from_pending(
            AgentSessionFacts(tool="opencode", native_id=spec.native_id, cwd=str(worktree)), env=env
        )
        return LaunchResult(tool="opencode", launched=True, launcher_name="opencode", native_id=spec.native_id)

    monkeypatch.setattr(opencode_launcher, "launch", fake_launch)
    monkeypatch.setattr(launch, "_session_visible", lambda *_args: False)
    outcome = launch.launch_session(
        launcher="opencode-terminal", worktree=worktree, kickoff_path=kickoff, label="talk", env=env, purpose="talk",
    )
    assert outcome.result.launched and outcome.linked and outcome.session_id.startswith("opencode-ses_fovea")
    rec = query.read_session(outcome.session_id)
    assert rec is not None and rec.get("purpose") == "talk" and not rec.get("workstream_id")


def test_unknown_launcher_fails_without_a_pending_launch(
    ws: dict[str, Any], worktree: Path
) -> None:
    kickoff = worktree / "kickoff.md"
    kickoff.write_text("x", encoding="utf-8")
    outcome = launch.launch_session(
        launcher="opencode-termanal", worktree=worktree, kickoff_path=kickoff, label="Is7", env=LifecycleEnv(),
        workstream_id=ws["id"], role="lead", purpose="implement",
    )
    assert not outcome.result.launched and "unknown launcher" in outcome.result.message
    assert query.list_sessions() == []
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None and not (gitdir / "fovea-pending-launch.json").exists()


def test_session_visibility_poll_stays_inside_its_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, float] = {}

    def listed(cwd: str, timeout: float = 30) -> list[str]:
        seen["timeout"] = timeout
        return []

    ticks = iter([0.0, 25.0, 25.0, 25.0])
    monkeypatch.setattr(launch, "opencode_agent", SimpleNamespace(listed_native_ids=listed))
    monkeypatch.setattr(launch.time, "monotonic", lambda: next(ticks, 25.0))
    monkeypatch.setattr(launch.time, "sleep", lambda _seconds: None)

    assert launch._session_visible(tmp_path, "ses_x") is False
    assert 0 < seen["timeout"] <= launch.TAB_SESSION_WAIT_SECONDS


def test_session_list_accepts_a_call_timeout(tmp_path: Path) -> None:
    seen: dict[str, float] = {}

    def run(argv: list[str], **kwargs: Any) -> CommandResult:
        seen.update({"timeout": kwargs["timeout"]})
        return CommandResult(0, "[]", "")

    assert opencode.list_sessions(str(tmp_path), run, timeout=5) == []
    assert seen["timeout"] == 5


def test_terminal_launch_without_a_started_session_leaves_no_record(
    ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kickoff = worktree / "kickoff.md"
    kickoff.write_text("x", encoding="utf-8")
    script = worktree / "fovea-tab-unconfirmed.sh"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(
        opencode_launcher, "launch",
        lambda spec, _open_display: LaunchResult(
            tool="opencode", launched=True, launcher_name="opencode", native_id=spec.native_id,
            artifacts=(str(script),),
        ),
    )
    monkeypatch.setattr(launch, "_session_visible", lambda *_args: False)
    outcome = launch.launch_session(
        launcher="opencode-terminal", worktree=worktree, kickoff_path=kickoff, label="Is7", env=LifecycleEnv(),
        workstream_id=ws["id"], role="lead", purpose="implement",
    )
    assert not outcome.result.launched and outcome.result.native_id.startswith("ses_fovea")
    assert "tab opened" in outcome.result.message
    assert not script.exists()  # an unconfirmed launch removes its launch script
    assert query.list_sessions() == []
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None and not (gitdir / "fovea-pending-launch.json").exists()


def test_takeover_here_makes_caller_lead_and_demotes_old(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    session_lc.start(
        AgentSessionFacts(tool="opencode", native_id="ses_old", cwd=str(worktree)), env=env,
        declaration={"workstream_id": ws["id"], "role": "lead", "purpose_source": "launcher"},
    )
    session_lc.start(AgentSessionFacts(tool="claude", native_id="new", cwd=str(worktree)), env=env)
    monkeypatch.setattr("fovea.adapters.agent.opencode.project_native_ids", lambda cwd, run=None: {"ses_old"})

    rc = cli.main(["takeover", "--here", "--session", "claude-new", "--dir", str(worktree)])
    out = capsys.readouterr()
    assert rc == 3 and "can't tell" in out.err

    rc = cli.main(["takeover", "--here", "--yes", "--session", "claude-new", "--dir", str(worktree)])
    assert rc == 0
    old = query.read_session("opencode-ses_old")
    new = query.read_session("claude-new")
    assert old is not None and new is not None
    assert (old["state"], old["end_reason"], old["role"]) == ("ended", "replaced", "helper")
    assert new["role"] == "lead" and new["workstream_id"] == ws["id"]


def test_takeover_with_no_launcher_prints_kickoff(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(["takeover", "--launcher", "none", "--dir", str(worktree)])
    out = capsys.readouterr().out
    assert rc == 0 and "fovea-kickoff-takeover.md" in out


def test_takeover_here_by_current_lead_keeps_caller_open(
    ws: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = LifecycleEnv()
    session_lc.start(
        AgentSessionFacts(tool="claude", native_id="me", cwd=str(worktree)), env=env,
        declaration={"workstream_id": ws["id"], "role": "lead", "purpose_source": "launcher"},
    )
    rc = cli.main(["takeover", "--here", "--yes", "--session", "claude-me", "--dir", str(worktree)])
    me = query.read_session("claude-me")
    assert rc == 0 and me is not None
    assert (me["state"], me["role"]) == ("open", "lead")


def test_claude_running_state_unknown_when_pid_alive_but_start_unreadable(state_root: Path) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    run = runner({"ps": CommandResult(1, "", "boom"), "claude agents": ok("[]")})
    result = claude.running_state(
        "x", pid=os.getpid(), process_started_at="Mon Nov 30 10:00:00 2026", env=env, run=run
    )
    assert result == "unknown"


def test_claude_stop_session_prefers_claude_rm_before_sigterm(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    sessions = Path(env["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True)
    proc_file = sessions / "4242.json"
    proc_file.write_text(
        json.dumps({
            "pid": 4242,
            "sessionId": "b8e3f716-4f92-4dad-a024-32c923107f12",
            "jobId": "b8e3f716",
            "kind": "bg",
            "procStart": "Mon Nov 30 10:00:00 2026",
        }),
        encoding="utf-8",
    )
    alive = {4242}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p in alive)
    seen_argv: list[list[str]] = []
    signals: list[tuple[int, int]] = []

    def run(argv: list[str], **_: Any) -> CommandResult:
        seen_argv.append(argv)
        if argv == ["claude", "rm", "b8e3f716"]:
            alive.discard(4242)
            proc_file.unlink(missing_ok=True)
            return ok()
        if argv[:2] == ["claude", "agents"]:
            return ok("[]")
        raise AssertionError(f"unexpected command {argv}")

    res = claude.stop_session(
        "b8e3f716-4f92-4dad-a024-32c923107f12",
        pid=4242,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: signals.append((p, s)),
        sleep=lambda _: None,
    )
    assert res == StopResult(stopped=True, method="claude_rm")
    assert signals == []
    assert ["claude", "rm", "b8e3f716"] in seen_argv


def test_claude_stop_session_falls_back_to_verified_pid_sigterm(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    alive = {5150}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p in alive)
    signals: list[tuple[int, int]] = []

    def fake_kill(p: int, sig: int) -> None:
        signals.append((p, sig))
        if sig == signal.SIGTERM:
            alive.discard(p)

    run = runner({
        "claude rm interactive-1": CommandResult(1, "", "No session matching 'interactive-1'"),
        "ps": ok("Mon  Nov 30 10:00:00 2026\n"),
        "claude agents": ok("[]"),
    })
    res = claude.stop_session(
        "interactive-1",
        pid=5150,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=fake_kill,
        sleep=lambda _: None,
    )
    assert res == StopResult(stopped=True, method="sigterm")
    assert signals == [(5150, signal.SIGTERM)]


def test_claude_stop_session_refuses_sigterm_on_pid_reuse_or_unverified_start(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p == 6060)
    signals: list[tuple[int, int]] = []

    reused_run = runner({
        "claude rm": CommandResult(1, "", "No session"),
        "ps": ok("Tue Dec  1 09:00:00 2026\n"),
    })
    reused = claude.stop_session(
        "stale-1",
        pid=6060,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=reused_run,
        kill=lambda p, s: signals.append((p, s)),
        sleep=lambda _: None,
    )
    assert not reused.stopped and reused.detail == "pid_reused"
    assert signals == []

    no_recorded_start = claude.stop_session(
        "stale-2",
        pid=6060,
        process_started_at="",
        env=env,
        run=reused_run,
        kill=lambda p, s: signals.append((p, s)),
        sleep=lambda _: None,
    )
    assert not no_recorded_start.stopped and no_recorded_start.detail == "unverified_pid"
    assert signals == []

    unreadable_ps = runner({
        "claude rm": CommandResult(1, "", "No session"),
        "ps": CommandResult(1, "", "ps failed"),
    })
    unreadable = claude.stop_session(
        "stale-3",
        pid=6060,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=unreadable_ps,
        kill=lambda p, s: signals.append((p, s)),
        sleep=lambda _: None,
    )
    assert not unreadable.stopped and unreadable.detail == "unverified_pid"
    assert signals == []


def test_claude_stop_session_reports_still_running_when_sigterm_ignored(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p == 7070)
    signals: list[tuple[int, int]] = []
    run = runner({
        "claude rm": CommandResult(1, "", "No session"),
        "ps": ok("Mon Nov 30 10:00:00 2026\n"),
        "claude agents": ok("[]"),
    })
    res = claude.stop_session(
        "stuck",
        pid=7070,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: signals.append((p, s)),
        sleep=lambda _: None,
    )
    assert not res.stopped and res.detail == "still_running"
    assert signals == [(7070, signal.SIGTERM)]


def test_opencode_stop_session_never_kills_shared_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "kill", lambda *_: (_ for _ in ()).throw(AssertionError("os.kill called")))
    assert opencode.stop_session("ses_abc") == StopResult(stopped=False, detail="shared_server")
    probe = runtime.OpenCodeProbe()
    rec = {
        "id": "opencode-ses_abc",
        "tool": "opencode",
        "native_id": "ses_abc",
        "process": {"pid": 9999, "started_at": "Mon Nov 30 10:00:00 2026"},
    }
    assert probe.stop_session(rec) == StopResult(stopped=False, detail="shared_server")


def test_claude_stop_session_sigterms_a_process_known_only_from_its_session_file(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    sessions = Path(env["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "6262.json").write_text(
        json.dumps({
            "pid": 6262,
            "sessionId": "interactive-fallback",
            "procStart": "Mon Nov 30 10:00:00 2026",
        }),
        encoding="utf-8",
    )
    alive = {6262}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p in alive)
    signals: list[tuple[int, int]] = []

    def fake_kill(pid: int, sig: int) -> None:
        signals.append((pid, sig))
        alive.discard(pid)

    run = runner({
        "claude rm": CommandResult(1, "", "No session matching"),
        "ps": ok("Mon Nov 30 10:00:00 2026\n"),
        "claude agents": ok("[]"),
    })
    res = claude.stop_session("interactive-fallback", env=env, run=run, kill=fake_kill, sleep=lambda _: None)
    assert res == StopResult(stopped=True, method="sigterm")
    assert signals == [(6262, signal.SIGTERM)]


def test_claude_stop_session_sigterms_when_claude_rm_leaves_the_process_running(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    sessions = Path(env["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "4243.json").write_text(
        json.dumps({
            "pid": 4243,
            "sessionId": "bg-survivor",
            "jobId": "job9",
            "procStart": "Mon Nov 30 10:00:00 2026",
        }),
        encoding="utf-8",
    )
    alive = {4243}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p in alive)
    signals: list[tuple[int, int]] = []
    ps_calls = {"n": 0}

    def run(argv: list[str], **_: Any) -> CommandResult:
        if argv == ["claude", "rm", "job9"]:
            return ok()
        if argv[:3] == ["ps", "-o", "lstart="]:
            ps_calls["n"] += 1
            return ok("Mon Nov 30 10:00:00 2026\n")
        if argv[:2] == ["claude", "agents"]:
            return ok("[]")
        raise AssertionError(f"unexpected command {argv}")

    res = claude.stop_session(
        "bg-survivor",
        pid=4243,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: (signals.append((p, s)), alive.discard(p)),
        sleep=lambda _: None,
    )
    assert res == StopResult(stopped=True, method="sigterm")
    assert signals == [(4243, signal.SIGTERM)]
    assert ps_calls["n"] <= claude._RM_POLLS + 2


def test_claude_stop_session_keeps_a_survivor_after_rm_when_a_later_pid_is_reused(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    sessions = Path(env["CLAUDE_CONFIG_DIR"]) / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "4243.json").write_text(
        json.dumps({
            "pid": 4243,
            "sessionId": "two-candidates",
            "procStart": "Mon Nov 30 10:00:00 2026",
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(claude, "pid_alive", lambda p: p in {4243, 5150})

    def run(argv: list[str], **_: Any) -> CommandResult:
        if argv[:2] == ["claude", "rm"]:
            return ok()
        if argv[:3] == ["ps", "-o", "lstart="]:
            start = "Mon Nov 30 10:00:00 2026\n" if argv[-1] == "4243" else "Tue Dec  1 09:00:00 2026\n"
            return ok(start)
        if argv[:2] == ["claude", "agents"]:
            return ok("[]")
        raise AssertionError(f"unexpected command {argv}")

    res = claude.stop_session(
        "two-candidates",
        pid=5150,
        process_started_at="Tue Dec  1 09:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: None,
        sleep=lambda _: None,
    )
    assert not res.stopped and res.detail == "still_running"


def test_claude_stop_session_does_not_trust_claude_rm_over_a_live_uncertain_pid(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p == 5050)
    run = runner({
        "claude rm": ok(),
        "ps": CommandResult(1, "", "ps timed out"),
        "claude agents": ok("[]"),
    })
    res = claude.stop_session(
        "live-unverifiable",
        pid=5050,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: (_ for _ in ()).throw(AssertionError("must not signal an unverified pid")),
        sleep=lambda _: None,
    )
    assert res == StopResult(stopped=False, detail="unverified_pid")


def test_claude_stop_session_reports_still_running_after_rm_when_sigterm_is_ignored(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p == 7071)
    run = runner({
        "claude rm": ok(),
        "ps": ok("Mon Nov 30 10:00:00 2026\n"),
        "claude agents": ok("[]"),
    })
    res = claude.stop_session(
        "rm-then-stuck",
        pid=7071,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: None,
        sleep=lambda _: None,
    )
    assert not res.stopped and res.detail == "still_running"


def test_claude_stop_session_accepts_claude_rm_when_the_process_exits_after_the_budget(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    alive = {"checks": 0}

    def exiting(pid: int) -> bool:
        if pid != 4243:
            return False
        alive["checks"] += 1
        return alive["checks"] <= claude._RM_POLLS + 1

    monkeypatch.setattr(claude, "pid_alive", exiting)
    signals: list[tuple[int, int]] = []
    run = runner({
        "claude rm": ok(),
        "ps": ok("Mon Nov 30 10:00:00 2026\n"),
        "claude agents": ok("[]"),
    })
    res = claude.stop_session(
        "slow-rm",
        pid=4243,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: signals.append((p, s)),
        sleep=lambda _: None,
    )
    assert res == StopResult(stopped=True, method="claude_rm")
    assert signals == []


def test_claude_stop_session_rereads_background_sessions_while_polling(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    monkeypatch.setattr(claude, "pid_alive", lambda p: False)
    fetches = {"n": 0}

    def run(argv: list[str], **_: Any) -> CommandResult:
        if argv == ["claude", "rm", "bg-done"]:
            return ok()
        if argv == ["claude", "agents", "--json"]:
            fetches["n"] += 1
            listed = [{"sessionId": "bg-done"}] if fetches["n"] == 1 else []
            return ok(json.dumps(listed))
        raise AssertionError(f"unexpected command {argv}")

    res = claude.stop_session(
        "bg-done",
        pid=4400,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: (_ for _ in ()).throw(AssertionError("must not signal a removed session")),
        sleep=lambda _: None,
    )
    assert res == StopResult(stopped=True, method="claude_rm")


def test_claude_stop_session_reports_permission_denied(state_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p == 6161)
    run = runner({
        "claude rm": CommandResult(1, "", "No session"),
        "ps": ok("Mon Nov 30 10:00:00 2026\n"),
        "claude agents": ok("[]"),
    })

    def denied(_: int, __: int) -> None:
        raise PermissionError

    res = claude.stop_session(
        "denied",
        pid=6161,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=denied,
        sleep=lambda _: None,
    )
    assert not res.stopped and res.detail == "permission_denied"


def test_claude_stop_session_never_signals_its_own_pid(state_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    monkeypatch.setattr(claude, "pid_alive", lambda p: True)
    signals: list[tuple[int, int]] = []
    res = claude.stop_session(
        "me",
        pid=os.getpid(),
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=runner({"claude rm": CommandResult(1, "", "No session")}),
        kill=lambda p, s: signals.append((p, s)),
        sleep=lambda _: None,
    )
    assert not res.stopped and res.detail == "unverified_pid"
    assert signals == []


def test_claude_stop_session_waits_past_one_second_for_the_pid_to_die(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    alive = {"value": True, "polls": 0}

    def slow_exit(pid: int) -> bool:
        if pid != 5151 or not alive["value"]:
            return False
        alive["polls"] += 1
        return alive["polls"] <= 20

    monkeypatch.setattr(claude, "pid_alive", slow_exit)
    run = runner({
        "claude rm": CommandResult(1, "", "No session"),
        "ps": ok("Mon Nov 30 10:00:00 2026\n"),
        "claude agents": ok("[]"),
    })
    res = claude.stop_session(
        "slow",
        pid=5151,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: None,
        sleep=lambda _: None,
    )
    assert res == StopResult(stopped=True, method="sigterm")


def test_claude_stop_session_treats_a_hung_claude_command_as_unverifiable(
    state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    monkeypatch.setattr(claude, "pid_alive", lambda p: p == 4343)
    signals: list[tuple[int, int]] = []

    def run(argv: list[str], **kwargs: Any) -> CommandResult:
        if argv[:2] == ["claude", "rm"]:
            return ok()
        raise subprocess.TimeoutExpired(argv, kwargs.get("timeout") or 0)

    res = claude.stop_session(
        "hung",
        pid=4343,
        process_started_at="Mon Nov 30 10:00:00 2026",
        env=env,
        run=run,
        kill=lambda p, s: signals.append((p, s)),
        sleep=lambda _: None,
    )
    assert res == StopResult(stopped=False, detail="unverified_pid")
    assert signals == []


def test_claude_stop_session_bounds_rm_polling_by_wall_clock(state_root: Path) -> None:
    env = {"CLAUDE_CONFIG_DIR": os.environ["CLAUDE_CONFIG_DIR"]}
    fetches = {"n": 0}

    def run(argv: list[str], **_: Any) -> CommandResult:
        if argv == ["claude", "rm", "slow-bg"]:
            return ok()
        if argv == ["claude", "agents", "--json"]:
            fetches["n"] += 1
            return ok(json.dumps([{"sessionId": "slow-bg"}]))
        raise AssertionError(f"unexpected command {argv}")

    # A probe slower than the wait budget ends the loop instead of repeating.
    ticks = iter([0.0, 10.0])
    claude.stop_session("slow-bg", env=env, run=run, sleep=lambda _: None, clock=lambda: next(ticks))
    assert fetches["n"] == 1
