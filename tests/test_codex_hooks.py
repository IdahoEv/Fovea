"""Codex hooks: `fovea install` merges our handlers into the user's `hooks.json` and reverses only those."""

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
from fovea.adapters.agent import detect
from fovea.install import codex
from fovea.record import query

EVENTS = ("SessionStart", "UserPromptSubmit", "Stop")
THREAD = "019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5b"
MINE = {"matcher": "startup", "hooks": [{"type": "command", "command": "my-hook"}]}


@pytest.fixture
def codex_home(state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode"))
    home = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    return home


@pytest.fixture
def install(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    def run() -> str:
        rc = cli.main([
            "install", "--yes", "--bin-dir", str(tmp_path / "bin"),
            "--agy-dir", str(tmp_path / "agy"), "--agy-cli-dir", str(tmp_path / "agy"),
        ])
        out = capsys.readouterr()
        assert rc == 0, out
        return out.out + out.err

    return run


def uninstall(capsys: pytest.CaptureFixture[str]) -> str:
    cli.main(["uninstall"])
    out = capsys.readouterr()
    return out.out + out.err


TRUST = "approve them with /hooks"


def command(event: str) -> str:
    return f"fovea-hook {event} --tool codex"


def ours(event: str) -> dict[str, Any]:
    return {"hooks": [{"type": "command", "command": command(event)}]}


def read(codex_home: Path) -> dict[str, Any]:
    return json.loads((codex_home / "hooks.json").read_text(encoding="utf-8"))


def write(codex_home: Path, data: dict[str, Any]) -> None:
    codex_home.mkdir(parents=True, exist_ok=True)
    (codex_home / "hooks.json").write_text(json.dumps(data), encoding="utf-8")


def test_install_registers_the_three_events(codex_home: Path, install) -> None:
    out = install()
    assert read(codex_home) == {"hooks": {event: [ours(event)] for event in EVENTS}}
    assert TRUST in out


def test_reinstall_leaves_the_file_untouched(codex_home: Path, install) -> None:
    install()
    before = (codex_home / "hooks.json").read_text(encoding="utf-8")
    out = install()
    assert (codex_home / "hooks.json").read_text(encoding="utf-8") == before
    assert TRUST not in out


def test_install_appends_after_the_users_hooks(codex_home: Path, install) -> None:
    user = {"description": "mine", "hooks": {"SessionStart": [MINE], "PreToolUse": [MINE]}}
    write(codex_home, user)
    install()
    data = read(codex_home)
    assert data["description"] == "mine"
    assert data["hooks"]["PreToolUse"] == [MINE]
    assert data["hooks"]["SessionStart"] == [MINE, ours("SessionStart")]


def test_reinstall_restores_a_removed_hook(codex_home: Path, install) -> None:
    install()
    data = read(codex_home)
    del data["hooks"]["Stop"]
    write(codex_home, data)
    install()
    assert read(codex_home)["hooks"]["Stop"] == [ours("Stop")]


def test_uninstall_removes_only_our_handlers(codex_home: Path, install, capsys: pytest.CaptureFixture[str]) -> None:
    write(codex_home, {"hooks": {"SessionStart": [MINE]}})
    install()
    data = read(codex_home)
    data["hooks"]["Stop"].append(MINE)
    write(codex_home, data)
    uninstall(capsys)
    assert read(codex_home) == {"hooks": {"SessionStart": [MINE], "Stop": [MINE]}}


def test_uninstall_asks_for_retrust_when_a_later_hook_moves(
    codex_home: Path, install, capsys: pytest.CaptureFixture[str]
) -> None:
    install()
    data = read(codex_home)
    data["hooks"]["Stop"].append(MINE)
    write(codex_home, data)
    assert TRUST in uninstall(capsys)


def test_uninstall_asks_for_retrust_when_a_handler_in_our_group_moves(
    codex_home: Path, install, capsys: pytest.CaptureFixture[str]
) -> None:
    install()
    data = read(codex_home)
    data["hooks"]["Stop"][0]["hooks"].append(MINE["hooks"][0])
    write(codex_home, data)
    assert TRUST in uninstall(capsys)
    assert read(codex_home) == {"hooks": {"Stop": [{"hooks": MINE["hooks"]}]}}


def test_uninstall_is_silent_about_trust_when_nothing_moves(
    codex_home: Path, install, capsys: pytest.CaptureFixture[str]
) -> None:
    write(codex_home, {"hooks": {"Stop": [MINE]}})
    install()
    assert TRUST not in uninstall(capsys)


def test_reinstall_updates_an_older_command_in_place(
    codex_home: Path, install, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    install()
    data = read(codex_home)
    data["hooks"]["Stop"].append(MINE)
    write(codex_home, data)
    newer = {event: f"{command(event)} --newer" for event in EVENTS}
    monkeypatch.setattr(codex, "hook_commands", lambda: newer)
    install()
    updated = {"hooks": [{"type": "command", "command": newer["Stop"]}]}
    assert read(codex_home)["hooks"]["Stop"] == [updated, MINE]
    uninstall(capsys)
    assert read(codex_home) == {"hooks": {"Stop": [MINE]}}


def test_uninstall_deletes_a_file_install_created(
    codex_home: Path, install, capsys: pytest.CaptureFixture[str]
) -> None:
    install()
    install()
    uninstall(capsys)
    assert not (codex_home / "hooks.json").exists()


def test_uninstall_keeps_a_hook_the_user_added_first(
    codex_home: Path, install, capsys: pytest.CaptureFixture[str]
) -> None:
    write(codex_home, {"hooks": {"Stop": [ours("Stop")]}})
    install()
    assert read(codex_home)["hooks"]["Stop"] == [ours("Stop")]
    uninstall(capsys)
    assert read(codex_home) == {"hooks": {"Stop": [ours("Stop")]}}


@pytest.mark.parametrize("text", ["{not json", "[]", '{"hooks": null}', '{"hooks": {"Stop": {}}}'])
def test_unusable_hooks_file_is_reported_and_left_alone(codex_home: Path, install, text: str) -> None:
    codex_home.mkdir(parents=True)
    (codex_home / "hooks.json").write_text(text, encoding="utf-8")
    out = install()
    assert (codex_home / "hooks.json").read_text(encoding="utf-8") == text
    assert "edit by hand" in out and command("Stop") in out


def test_symlinked_hooks_file_is_left_alone(codex_home: Path, tmp_path: Path, install) -> None:
    codex_home.mkdir(parents=True)
    target = tmp_path / "dotfiles-hooks.json"
    target.write_text("{}", encoding="utf-8")
    (codex_home / "hooks.json").symlink_to(target)
    out = install()
    assert (codex_home / "hooks.json").is_symlink() and target.read_text(encoding="utf-8") == "{}"
    assert "symlink" in out


def test_symlinked_hooks_file_reports_only_missing_commands(codex_home: Path, tmp_path: Path, install) -> None:
    codex_home.mkdir(parents=True)
    target = tmp_path / "dotfiles-hooks.json"
    target.write_text(json.dumps({"hooks": {e: [ours(e)] for e in EVENTS if e != "Stop"}}), encoding="utf-8")
    (codex_home / "hooks.json").symlink_to(target)
    out = install()
    assert command("Stop") in out
    assert command("SessionStart") not in out and command("UserPromptSubmit") not in out


def test_uninstall_keeps_an_unparseable_file_for_a_later_retry(
    codex_home: Path, install, capsys: pytest.CaptureFixture[str]
) -> None:
    install()
    good = (codex_home / "hooks.json").read_text(encoding="utf-8")
    (codex_home / "hooks.json").write_text("{broken", encoding="utf-8")
    assert "edit by hand" in uninstall(capsys)
    (codex_home / "hooks.json").write_text(good, encoding="utf-8")
    uninstall(capsys)
    assert not (codex_home / "hooks.json").exists()


def test_uninstall_keeps_a_directory_at_the_hooks_path_for_a_later_retry(
    codex_home: Path, install, capsys: pytest.CaptureFixture[str]
) -> None:
    install()
    path = codex_home / "hooks.json"
    good = path.read_text(encoding="utf-8")
    path.unlink()
    path.mkdir()
    assert "is a directory" in uninstall(capsys)
    path.rmdir()
    path.write_text(good, encoding="utf-8")
    uninstall(capsys)
    assert not path.exists()


def test_installed_hooks_record_a_codex_session(
    codex_home: Path, install, tmp_path: Path, worktree: Path, state_root: Path
) -> None:
    install()
    bindir = tmp_path / "hookbin"
    bindir.mkdir()
    shim = bindir / "fovea-hook"
    shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m fovea.hook "$@"\n', encoding="utf-8")
    shim.chmod(0o755)
    env = {**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}", "XDG_STATE_HOME": str(state_root.parent)}
    env.pop("CODEX_THREAD_ID", None)
    for event in EVENTS:
        handler = read(codex_home)["hooks"][event][0]["hooks"][0]["command"]
        assert shlex.split(handler) == shlex.split(command(event))
        result = subprocess.run(
            ["sh", "-c", handler],
            input=json.dumps({"session_id": THREAD, "cwd": str(worktree), "source": "startup"}),
            capture_output=True, text=True, env=env, cwd=worktree, check=False,
        )
        assert result.returncode == 0 and not result.stderr, result.stderr
    records = [s for s in query.list_sessions() if s["tool"] == "codex"]
    assert [s["native_id"] for s in records] == [THREAD]


def test_a_subagent_thread_is_linked_to_its_parent_and_captures_no_terminal(
    state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rollout = tmp_path / "rollout.jsonl"
    meta = {"parent_thread_id": "lead", "source": {"subagent": {"thread_spawn": {}}}}
    rollout.write_text(json.dumps({"type": "session_meta", "payload": meta}) + "\n", encoding="utf-8")
    captured: list[object] = []
    monkeypatch.setattr(detect, "own_terminal", lambda *a, **k: captured.append(a))
    stdin = io.StringIO(json.dumps({"session_id": THREAD, "cwd": str(tmp_path), "transcript_path": str(rollout)}))

    assert hook.main(["UserPromptSubmit", "--tool", "codex"], stdin=stdin, os_env={}) == 0

    rec = query.read_session(f"codex-{THREAD}")
    assert rec is not None and rec["parent_id"] == "codex-lead"
    assert captured == []
