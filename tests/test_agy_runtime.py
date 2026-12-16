"""agy in the shared runtime: caller detection, calling-session resolution, liveness and resume."""

from __future__ import annotations

import argparse
import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from fovea.adapters.agent import detect
from fovea.commands import runtime, snapshot
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query

CONV = "ec33ebf9-0cba-4100-8142-c61503f6c587"
OTHER = "11111111-2222-3333-4444-555555555555"


@pytest.fixture
def agy_home(state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)
    root = tmp_path / "home" / ".gemini" / "antigravity-cli"
    (root / "presence").mkdir(parents=True)
    return root


@contextmanager
def live(root: Path, conv: str) -> Iterator[None]:
    path = root / "presence" / f"{conv}.lock"
    path.touch()
    fd = os.open(path, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        yield
    finally:
        os.close(fd)


def args(**kw: str) -> argparse.Namespace:
    return argparse.Namespace(**{"session": "", "tool": "", "dir": ".", **kw})


def test_caller_is_agy_when_only_its_conversation_variable_is_set() -> None:
    assert detect.calling_tool({"ANTIGRAVITY_CONVERSATION_ID": CONV}) == "agy"
    assert detect.native_session_id("agy", {"ANTIGRAVITY_CONVERSATION_ID": CONV}) == CONV


def test_nested_agy_resolves_to_the_nearest_host() -> None:
    env = {"CLAUDECODE": "1", "ANTIGRAVITY_CONVERSATION_ID": CONV}
    assert detect.calling_tool(env, lineage=lambda: [(10, "/bin/zsh"), (9, "/usr/local/bin/agy"), (8, "claude")]) == "agy"
    assert detect.calling_tool(env, lineage=lambda: [(9, "claude"), (8, "agy")]) == "claude"


def test_calling_session_resolves_from_the_conversation_variable(
    agy_home: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", CONV)
    res = runtime.resolve_session(args(dir=str(worktree)), LifecycleEnv())
    assert (res.record["id"], res.via, res.created) == (f"agy-{CONV}", "env", True)
    assert runtime.env_caller_session_id() == f"agy-{CONV}"


def test_explicit_agy_session_flag_resolves_without_the_environment(agy_home: Path, worktree: Path) -> None:
    res = runtime.resolve_session(args(session=f"agy-{OTHER}", dir=str(worktree)), LifecycleEnv())
    assert (res.record["native_id"], res.via) == (OTHER, "flag")


def test_running_check_reads_the_presence_lock(agy_home: Path, worktree: Path) -> None:
    check = runtime.running_check()
    rec = {"id": f"agy-{CONV}", "tool": "agy", "native_id": CONV}
    assert check(rec) == "unknown"
    with live(agy_home, CONV):
        assert check(rec) == "running"
    assert runtime.running_check()(rec) == "not_running"


def test_calling_session_is_running_without_a_lock(agy_home: Path) -> None:
    rec = {"id": f"agy-{CONV}", "tool": "agy", "native_id": CONV}
    assert runtime.running_check(f"agy-{CONV}")(rec) == "running"


def test_snapshot_offers_the_codex_resume_command() -> None:
    assert snapshot.resume_command("codex", "t1") == "codex resume t1"


def test_snapshot_offers_the_resume_command() -> None:
    assert snapshot.resume_command("agy", CONV) == f"agy --conversation {CONV}"


def test_agy_session_records_survive_a_snapshot(agy_home: Path, worktree: Path) -> None:
    runtime.resolve_session(args(session=f"agy-{CONV}", dir=str(worktree)), LifecycleEnv())
    assert query.read_session(f"agy-{CONV}") is not None
    with live(agy_home, CONV):
        gathered = snapshot.gather()
    assert gathered.running[f"agy-{CONV}"] == "running"
