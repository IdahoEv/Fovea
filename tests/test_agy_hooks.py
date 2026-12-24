"""agy hooks: the installed `hooks.json` entries update the conversation's Fovea session record."""

from __future__ import annotations

import io
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from fovea import cli, hook
from fovea.adapters.agent import agy, detect
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query

CONV = "ec33ebf9-0cba-4100-8142-c61503f6c587"


@pytest.fixture
def agy_dir(state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    return tmp_path / "agy"


def install(agy_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main([
        "install", "--yes", "--bin-dir", str(tmp_path / "bin"),
        "--agy-dir", str(agy_dir), "--agy-cli-dir", str(agy_dir),
    ])
    assert rc == 0, capsys.readouterr()


def installed_commands(agy_dir: Path) -> dict[str, str]:
    config = json.loads((agy_dir / "hooks.json").read_text(encoding="utf-8"))
    return {event: group[0]["command"] for event, group in config["fovea"].items()}


def run_installed(command: str, payload: dict[str, Any], tmp_path: Path, state_root: Path) -> subprocess.CompletedProcess[str]:
    """Run an installed hook command the way agy does: `sh -c`, payload on stdin, `fovea-hook` on PATH."""
    bindir = tmp_path / "hookbin"
    bindir.mkdir(exist_ok=True)
    shim = bindir / "fovea-hook"
    shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m fovea.hook "$@"\n', encoding="utf-8")
    shim.chmod(0o755)
    env = {**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}", "XDG_STATE_HOME": str(state_root.parent)}
    env.pop("ANTIGRAVITY_CONVERSATION_ID", None)
    return subprocess.run(
        ["sh", "-c", command], input=json.dumps(payload), capture_output=True, text=True, env=env, cwd=tmp_path, check=False
    )


def payload(event: str, cwd: Path, **extra: object) -> dict[str, Any]:
    return {
        "conversationId": CONV,
        "workspacePaths": [str(cwd)],
        "transcriptPath": f"{cwd}/.gemini/antigravity-cli/transcript.jsonl",
        "cwd": str(cwd),
        "hookEventName": event,
        **extra,
    }


def test_install_writes_hooks_that_call_the_console_script(
    agy_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    install(agy_dir, tmp_path, capsys)
    commands = installed_commands(agy_dir)
    assert set(commands) == {"SessionStart", "PreInvocation", "Stop"}
    for event, command in commands.items():
        assert shlex.split(command) == ["fovea-hook", "--tool", "agy", event]


def test_installed_hooks_track_the_conversation_record(
    agy_dir: Path, tmp_path: Path, worktree: Path, capsys: pytest.CaptureFixture[str], state_root: Path
) -> None:
    install(agy_dir, tmp_path, capsys)
    commands = installed_commands(agy_dir)
    ws = workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7"}], branch="Is7-add-widget",
        origin="ticket", env=LifecycleEnv(),
    )
    session_lc.prepare_launch(worktree, tool="agy", workstream_id=ws["id"], role="lead", purpose="implement", env=LifecycleEnv())

    started = run_installed(commands["SessionStart"], payload("SessionStart", worktree), tmp_path, state_root)
    assert started.returncode == 0 and json.loads(started.stdout) == {}, started.stderr
    rec = query.read_session(f"agy-{CONV}")
    assert rec is not None
    assert (rec["tool"], rec["native_id"], rec["state"]) == ("agy", CONV, "open")
    assert rec["transcript_path"] == f"{worktree}/.gemini/antigravity-cli/transcript.jsonl"
    assert (rec["workstream_id"], rec["role"]) == (ws["id"], "lead")

    prompt = run_installed(
        commands["PreInvocation"], payload("PreInvocation", worktree, invocationNum=0), tmp_path, state_root
    )
    assert prompt.returncode == 0 and json.loads(prompt.stdout) == {}, prompt.stderr
    rec = query.read_session(f"agy-{CONV}")
    assert rec is not None and rec["activity"]["value"] == "working"

    followup = run_installed(
        commands["PreInvocation"], payload("PreInvocation", worktree, invocationNum=2), tmp_path, state_root
    )
    assert followup.returncode == 0
    run_installed(commands["Stop"], payload("Stop", worktree), tmp_path, state_root)
    rec = query.read_session(f"agy-{CONV}")
    assert rec is not None and rec["activity"]["value"] == "idle"


def test_a_follow_up_invocation_alone_leaves_activity_untouched(
    agy_dir: Path, tmp_path: Path, worktree: Path, capsys: pytest.CaptureFixture[str], state_root: Path
) -> None:
    install(agy_dir, tmp_path, capsys)
    commands = installed_commands(agy_dir)
    run_installed(commands["SessionStart"], payload("SessionStart", worktree), tmp_path, state_root)
    run_installed(commands["Stop"], payload("Stop", worktree), tmp_path, state_root)
    run_installed(commands["PreInvocation"], payload("PreInvocation", worktree, invocationNum=1), tmp_path, state_root)
    rec = query.read_session(f"agy-{CONV}")
    assert rec is not None and rec["activity"]["value"] == "idle"


def test_a_hook_never_breaks_the_agent_on_bad_input(tmp_path: Path, state_root: Path) -> None:
    res = run_installed("fovea-hook --tool agy SessionStart", {"hookEventName": "SessionStart"}, tmp_path, state_root)
    assert res.returncode == 0 and "no conversationId" in res.stderr
    assert res.stdout.strip() in ("", "{}")


def test_unlinked_conversation_stays_unlinked(
    tmp_path: Path, state_root: Path, worktree: Path
) -> None:
    res = run_installed("fovea-hook --tool agy SessionStart", payload("SessionStart", worktree), tmp_path, state_root)
    assert res.returncode == 0, res.stderr
    rec = query.read_session(f"agy-{CONV}")
    assert rec is not None and "workstream_id" not in rec


def _tree(base: Path) -> dict[str, float]:
    return {str(p): p.stat().st_mtime_ns for p in base.rglob("*") if p.is_file()}


def test_hooks_write_only_under_the_state_root(
    tmp_path: Path, state_root: Path, worktree: Path, repo: Path
) -> None:
    before = {**_tree(worktree), **_tree(repo / ".git")}
    for event, extra in (("SessionStart", {}), ("PreInvocation", {"invocationNum": 0}), ("Stop", {})):
        res = run_installed(f"fovea-hook --tool agy {event}", payload(event, worktree, **extra), tmp_path, state_root)
        assert res.returncode == 0, res.stderr
    after = {**_tree(worktree), **_tree(repo / ".git")}
    assert after == before
    assert query.read_session(f"agy-{CONV}") is not None


def test_a_subagent_is_linked_to_its_parent_and_takes_no_launch_or_terminal(
    state_root: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7"}], branch="Is7-add-widget",
        origin="ticket", env=LifecycleEnv(),
    )
    session_lc.prepare_launch(worktree, tool="agy", workstream_id=ws["id"], role="lead", env=LifecycleEnv())
    monkeypatch.setattr(agy, "parent_native_id", lambda native, root=None: "parent")
    captured: list[object] = []
    monkeypatch.setattr(detect, "own_terminal", lambda *a, **k: captured.append(a))
    stdin = io.StringIO(json.dumps(payload("PreInvocation", worktree, invocationNum=0)))

    assert hook.main(["PreInvocation", "--tool", "agy"], stdin=stdin, os_env={}) == 0

    rec = query.read_session(f"agy-{CONV}")
    assert rec is not None and rec["parent_id"] == "agy-parent" and "workstream_id" not in rec
    assert captured == []


def test_a_subagent_recorded_before_its_parent_was_known_gets_the_parent_later(
    state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parents = iter(["", "parent"])
    monkeypatch.setattr(agy, "parent_native_id", lambda native, root=None: next(parents))
    monkeypatch.setattr(detect, "own_terminal", lambda *a, **k: None)
    for event in ("SessionStart", "PreInvocation"):
        stdin = io.StringIO(json.dumps(payload(event, tmp_path, invocationNum=0)))
        assert hook.main([event, "--tool", "agy"], stdin=stdin, os_env={}) == 0

    rec = query.read_session(f"agy-{CONV}")
    assert rec is not None and rec["parent_id"] == "agy-parent"
