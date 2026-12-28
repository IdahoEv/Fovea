"""Two-agent end-to-end run (F5 AC5) with fake `claude`, `opencode` and `gh` driving the real `fovea` CLI.

Isolated XDG_STATE_HOME, XDG_CONFIG_HOME and CLAUDE_CONFIG_DIR; a bare local origin stands in for GitHub."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from conftest import git, make_repo
from fakes import install_fakes, tab_script_path
from fovea import cli, hook
from fovea.record import paths, query

FOVEA = [sys.executable, "-m", "fovea.cli"]


@pytest.fixture
def world(state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    bin_dir = tmp_path / "fake-bin"
    install_fakes(bin_dir)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    for name, var in (("gh", "FAKE_GH_STATE"), ("claude", "FAKE_CLAUDE_STATE"), ("oc", "FAKE_OC_STATE")):
        monkeypatch.setenv(var, str(tmp_path / f"{name}-state.json"))
    monkeypatch.setenv("FAKE_OC_LOG", str(tmp_path / "oc.log"))
    monkeypatch.setenv("FAKE_OSASCRIPT_LOG", str(tmp_path / "osascript.log"))
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode-config"))
    monkeypatch.setenv("MEM_GUARD_HOST_FIXTURE", "level=normal free_pct=80")
    monkeypatch.setenv("MEM_GUARD_PS_FIXTURE", str(tmp_path / "no-ps"))
    monkeypatch.delenv("MEM_GUARD_OVERRIDE", raising=False)
    origin = tmp_path / "remote" / "widget.git"
    origin.parent.mkdir()
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    projects = tmp_path / "projects"
    projects.mkdir()
    repo = make_repo(projects / "widget")
    git(repo, "remote", "set-url", "origin", str(origin))
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "fetch", "-q", "origin")
    git(repo, "remote", "set-head", "origin", "main")
    return {"repo": repo, "tmp": tmp_path, "gh_state": tmp_path / "gh-state.json"}


_HOST_SESSION_ENV = (
    "ANTIGRAVITY_CONVERSATION_ID",
    "CLAUDE_CODE_SESSION_ID",
    "CODEX_THREAD_ID",
    "OPENCODE_SESSION_ID",
)


def fovea(*args: str, cwd: Path, env: dict[str, str] | None = None) -> tuple[int, str]:
    clean = {k: v for k, v in os.environ.items() if k not in _HOST_SESSION_ENV}
    res = subprocess.run(
        [*FOVEA, *args], cwd=cwd, env={**clean, **(env or {})}, capture_output=True, text=True, timeout=180
    )
    return res.returncode, res.stdout + res.stderr


def kv(output: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line and " " not in line.split("=", 1)[0])


def wait_for(predicate: Any, timeout: float = 30.0) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.2)
    raise AssertionError("timed out waiting")


def fake_oc_session(native_id: str) -> dict[str, Any] | None:
    try:
        state = json.loads(Path(os.environ["FAKE_OC_STATE"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return next((s for s in state["sessions"] if s["id"] == native_id), None)


def linked_session(workstream_id: str) -> dict[str, Any] | None:
    return next((s for s in query.list_sessions() if s.get("workstream_id") == workstream_id), None)


def commit_change(worktree: Path, name: str) -> None:
    (worktree / f"{name}.txt").write_text(f"{name}\n", encoding="utf-8")
    git(worktree, "add", ".")
    git(worktree, "commit", "-q", "-m", f"add {name}")


def list_entries() -> list[dict[str, Any]]:
    out = io.StringIO()
    from contextlib import redirect_stdout

    with redirect_stdout(out):
        assert cli.main(["list", "--json"]) == 0
    return list(json.loads(out.getvalue())["entries"])


def test_start_and_open_pr_from_claude_and_opencode(world: dict[str, Path]) -> None:
    repo = world["repo"]

    # Claude's default launcher is macOS-only (bg); test_settings covers that default.
    rc, out = fovea("start", "7", "--tool", "claude", "--launcher", "bg", cwd=repo)
    assert rc == 0, out
    claude_run = kv(out)
    rc, out = fovea("start", "8", "--tool", "opencode", "--launcher", "opencode-headless", cwd=repo)
    assert rc == 0, out
    oc_run = kv(out)

    assert claude_run["launcher"] == "bg" and oc_run["launcher"] == "opencode"
    wt_c, wt_o = Path(claude_run["worktree"]), Path(oc_run["worktree"])
    assert wt_c != wt_o and wt_c.parent == wt_o.parent == repo.parent
    assert claude_run["branch"] == "Is7-build-widget-part-7" and oc_run["branch"] == "Is8-build-widget-part-8"
    ws_c, ws_o = claude_run["workstream"], oc_run["workstream"]
    assert ws_c != ws_o and all(len(w) == 15 and w.startswith("ws-") for w in (ws_c, ws_o))
    kickoff = Path(claude_run["kickoff"]).read_text(encoding="utf-8")
    assert "Run `fovea prompt kickoff`" in kickoff and "## Sequence" in kickoff

    claude_session = linked_session(ws_c)
    assert claude_session is not None
    assert "session" not in claude_run and claude_session["id"].startswith("claude-")
    oc_session = linked_session(ws_o)
    assert oc_session is not None and oc_session["id"] == oc_run["session"]
    assert oc_session["id"].startswith("opencode-ses_fovea")
    assert oc_run["open"] == f"cd {wt_o} && opencode --session {oc_session['native_id']}"
    launched = wait_for(lambda: fake_oc_session(oc_session["native_id"]))
    assert launched["directory"] == os.path.realpath(wt_o)
    for session in (claude_session, oc_session):
        assert session["role"] == "lead" and session["purpose"] == "implement"
        assert session["purpose_source"] == "launcher"
    for wt in (wt_c, wt_o):
        gitdir = paths.git_dir(wt)
        assert gitdir is not None and not (gitdir / "fovea-pending-launch.json").exists()
    oc_log = Path(os.environ["FAKE_OC_LOG"])
    wait_for(lambda: oc_log.exists() and "session_id: opencode-ses_" in oc_log.read_text(encoding="utf-8"))

    commit_change(wt_c, "seven")
    commit_change(wt_o, "eight")
    rc, out = fovea("open-pr", "--session", claude_session["id"], cwd=wt_c)
    assert rc == 0, out
    assert kv(out)["action"] == "created" and kv(out)["review_requested"] == "copilot"
    rc, out = fovea("open-pr", "--session", oc_session["id"], cwd=wt_o)
    assert rc == 0, out

    gh = json.loads(world["gh_state"].read_text(encoding="utf-8"))
    assert sorted(p["head"] for p in gh["prs"]) == ["Is7-build-widget-part-7", "Is8-build-widget-part-8"]
    body = next(p["body"] for p in gh["prs"] if p["head"].startswith("Is7"))
    assert "Closes #7" in body and "Workflow source:" in body and "Generated with Claude Code" in body
    remote_heads = git(repo, "ls-remote", "--heads", "origin")
    assert "Is7-build-widget-part-7" in remote_heads and "Is8-build-widget-part-8" in remote_heads
    for wt in (wt_c, wt_o):
        read = query.read_workstream(wt)
        assert read is not None and read.record["prs"][0]["state"] == "open"
        assert read.record["prs"][0]["head_source"] == "push"
        assert [(r["source"], r["status"]) for r in read.record["reviews"]] == [("github", "planned")]

    entries = {e["workstream_id"]: e for e in list_entries()}
    assert entries[ws_c]["agent"] == "claude" and entries[ws_c]["tags"] == ["PLAN", "PR"]
    assert entries[ws_o]["agent"] == "opencode?" and entries[ws_o]["status"] == "unknown"
    assert entries[ws_c]["name"] == "Is7 build widget part 7"

    rc, out = fovea("show", ws_o, "--json", cwd=repo)
    detail = json.loads(out)
    assert detail["sessions"][0]["id"] == oc_session["id"]
    assert detail["sessions"][0]["resume"] == f"opencode --session {oc_session['native_id']}"

    # Raising [!] on one session flags only its workstream.
    before = entries[ws_c]
    rc, out = fovea("phase", "--attn", "--request", "Which schema?", "--session", oc_session["id"], cwd=wt_o)
    assert rc == 0, out
    flagged = {e["workstream_id"]: e for e in list_entries()}
    assert flagged[ws_o]["tags"][0] == "!" and flagged[ws_o]["alerts"][0]["request"] == "Which schema?"
    assert flagged[ws_c] == before

    # Claude: native exit and resume reopen the same record, keeping the link and lead role.
    rc = hook.main(["SessionEnd"], stdin=io.StringIO(json.dumps(
        {"session_id": claude_session["native_id"], "cwd": str(wt_c), "reason": "prompt_input_exit"})))
    assert rc == 0
    ended = query.read_session(claude_session["id"])
    assert ended is not None and ended["state"] == "ended"
    rc = hook.main(["SessionStart"], stdin=io.StringIO(json.dumps(
        {"session_id": claude_session["native_id"], "cwd": str(wt_c), "source": "resume"})))
    resumed = query.read_session(claude_session["id"])
    assert resumed is not None and resumed["state"] == "open"
    assert resumed["workstream_id"] == ws_c and resumed["role"] == "lead"

    # OpenCode: no hooks; resuming and running the next command reopens and clears its [!].
    rc, out = fovea("prompt", "open-pr", "--session", oc_session["id"], cwd=wt_o)
    assert rc == 0, out
    cleared = query.read_session(oc_session["id"])
    assert cleared is not None and cleared["state"] == "open" and cleared["role"] == "lead"
    assert not [a for a in cleared.get("attention", []) if not a.get("cleared_at")]
    final = {e["workstream_id"]: e for e in list_entries()}
    assert "!" not in final[ws_o]["tags"]


def test_opencode_terminal_launch_and_failed_tab(world: dict[str, Path]) -> None:
    rc, out = fovea("start", "11", "--launcher", "opencode-terminal", cwd=world["repo"])
    assert rc == 0, out
    run = kv(out)
    session = linked_session(run["workstream"])
    assert run["launched"] == "yes" and session is not None
    assert session["id"] == run["session"] and session["role"] == "lead"
    native = session["native_id"]
    assert run["open"] == f"cd {run['worktree']} && opencode --session {native}"
    script = Path(os.environ["FAKE_OSASCRIPT_LOG"]).read_text(encoding="utf-8")
    tab_script = tab_script_path(script)
    assert tab_script is not None
    body = tab_script.read_text(encoding="utf-8")
    assert str(run["worktree"]) in body and f"--session {native}" in body and "--prompt" in body

    rc, out = fovea(
        "start", "12", "--launcher", "opencode-terminal", cwd=world["repo"],
        env={"FAKE_OSASCRIPT_FAIL": "1"},
    )
    assert rc == 1 and "tab denied" in out
    failed = kv(out)
    assert failed["launched"] == "no" and "session" not in failed
    native = failed["open"].rsplit(" ", 1)[-1]
    assert failed["open"].startswith(f"cd {failed['worktree']} && opencode --session ")
    assert query.read_session(f"opencode-{native}") is None
    assert linked_session(failed["workstream"]) is None
    gitdir = paths.git_dir(Path(failed["worktree"]))
    assert gitdir is not None and not (gitdir / "fovea-pending-launch.json").exists()


def test_takeover_failed_tab_prints_open_fallback(world: dict[str, Path]) -> None:
    rc, out = fovea("start", "13", "--launcher", "opencode-terminal", cwd=world["repo"])
    assert rc == 0, out
    wt = Path(kv(out)["worktree"])

    rc, out = fovea(
        "takeover", "--launcher", "opencode-terminal", "--yes", cwd=wt,
        env={"FAKE_OSASCRIPT_FAIL": "1"},
    )
    assert rc == 1, out
    assert f"open=cd {wt} && opencode --session ses_fovea" in out


def test_launcher_none_hand_started_sessions_link_as_lead(world: dict[str, Path]) -> None:
    runs: dict[str, dict[str, str]] = {}
    for tool, ticket in (("claude", "9"), ("opencode", "10")):
        rc, out = fovea("start", ticket, "--launcher", "none", cwd=world["repo"])
        assert rc == 0, out
        run = kv(out)
        assert run["launched"] == "no" and "Start an agent in the worktree" in out
        assert "fovea takeover --here" in out
        assert linked_session(run["workstream"]) is None
        runs[tool] = run

    claude = runs["claude"]
    wt_c = Path(claude["worktree"])
    native_c = "hand-started-claude"
    rc = hook.main(["SessionStart"], stdin=io.StringIO(json.dumps(
        {"session_id": native_c, "cwd": str(wt_c), "source": "startup"})))
    assert rc == 0
    caller_c = {"CLAUDE_CODE_SESSION_ID": native_c}
    rc, out = fovea("prompt", "kickoff", cwd=wt_c, env=caller_c)
    assert rc == 0, out
    unlinked = query.read_session(f"claude-{native_c}")
    assert unlinked is not None and not unlinked.get("workstream_id")

    rc, out = fovea("takeover", "--here", cwd=wt_c, env=caller_c)
    assert rc == 0, out
    linked = query.read_session(f"claude-{native_c}")
    assert linked is not None
    assert (linked["workstream_id"], linked["role"]) == (claude["workstream"], "lead")

    oc = runs["opencode"]
    wt_o = Path(oc["worktree"])
    res = subprocess.run(
        ["opencode", "run", f"Follow {oc['kickoff']}"], cwd=wt_o,
        env={**os.environ, "PWD": str(wt_o)}, capture_output=True, text=True, timeout=60,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    state = json.loads(Path(os.environ["FAKE_OC_STATE"]).read_text(encoding="utf-8"))
    native_o = next(s["id"] for s in state["sessions"] if s["directory"] == os.path.realpath(wt_o))
    unlinked = query.read_session(f"opencode-{native_o}")
    assert unlinked is not None and not unlinked.get("workstream_id")

    rc, out = fovea("takeover", "--here", cwd=wt_o, env={"OPENCODE_SESSION_ID": native_o})
    assert rc == 0, out
    linked = query.read_session(f"opencode-{native_o}")
    assert linked is not None
    assert (linked["workstream_id"], linked["role"]) == (oc["workstream"], "lead")
