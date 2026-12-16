"""Shared fixtures: isolated XDG state/config roots and throwaway git repositories."""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

AGENT_ENV_VARS = (
    "HC_TERMINAL_ID",
    "HC_SCOPE",
    "CLAUDECODE",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_PID",
    "OPENCODE",
    "OPENCODE_SESSION_ID",
    "CODEX_THREAD_ID",
)


def git(cwd: Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return res.stdout.strip()


@pytest.fixture(autouse=True)
def github_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reads real GitHub through the PR refresh; tests that need results patch `fetch_status`."""
    from fovea.adapters.forge.github import ForgeError

    def offline(repo: str, number: int) -> object:
        raise ForgeError("GitHub is offline in tests")

    monkeypatch.setattr("fovea.commands.pr_cache.fetch_status", offline)


@pytest.fixture(autouse=True)
def herdr_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reaches the real `hc`; tests that need one patch `herdr._run`."""

    def absent(argv: list[str], **_: object) -> object:
        raise FileNotFoundError("hc")

    monkeypatch.setattr("fovea.adapters.ui.herdr._run", absent)


@pytest.fixture
def state_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    xdg_state = tmp_path / "xdg-state"
    for var in AGENT_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("FOVEA_STATE_DIR", raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg_state))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    # Commands register and scan the repo they run in; the suite's own checkout must not leak into results.
    monkeypatch.chdir(tmp_path)
    yield xdg_state / "fovea"


def make_repo(path: Path, slug: str = "acme/widget") -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "t@example.com")
    git(path, "config", "user.name", "T")
    git(path, "config", "commit.gpgsign", "false")
    git(path, "remote", "add", "origin", f"git@github.com:{slug}.git")
    (path / "README.md").write_text("x\n", encoding="utf-8")
    git(path, "add", ".")
    git(path, "commit", "-q", "-m", "init")
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_repo(tmp_path / "repo")


@pytest.fixture
def worktree(repo: Path, tmp_path: Path) -> Path:
    wt = tmp_path / "Is7-add-widget"
    git(repo, "worktree", "add", "-q", "-b", "Is7-add-widget", str(wt))
    return wt
