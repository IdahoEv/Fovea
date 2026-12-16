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
    monkeypatch.setenv("HERDR_APP_HOME", str(tmp_path / "herdr-app"))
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


def stub_landing(monkeypatch: pytest.MonkeyPatch, **overrides: object) -> list[str]:
    """Make `fovea finish` see a merged, landed PR for any branch, with the base pull and the calling
    session's shutdown stubbed; returns the native ids the shutdown was scheduled for."""
    from dataclasses import replace

    from fovea.adapters.worktree import git as git_adapter
    from fovea.contracts import PrFacts, StopResult, TicketFact
    from fovea.lifecycle import landing as landing_lc

    def collect(worktree: Path, branch: str) -> landing_lc.Facts:
        facts = landing_lc.Facts(
            branch=branch,
            head=git_adapter.head_sha(worktree, f"refs/heads/{branch}"),
            pr=PrFacts(number=35, state="merged", merge_commit="a" * 40, base="main"),
            base="main",
            base_fetch="ok",
            merged="yes",
            head_matches="same",
        )
        return replace(facts, **overrides)

    shutdowns: list[str] = []

    def schedule(native_id: str, **_: object) -> StopResult:
        shutdowns.append(native_id)
        return StopResult(stopped=True, method="claude_rm_scheduled")

    monkeypatch.setattr("fovea.commands.landing.collect", collect)
    monkeypatch.setattr(
        "fovea.adapters.tracker.github.fetch", lambda repo, number, **_: TicketFact("github", number, state="closed")
    )
    monkeypatch.setattr("fovea.adapters.worktree.landing.pull_ff_only", lambda cwd, base: "")
    monkeypatch.setattr("fovea.adapters.agent.claude.schedule_shutdown", schedule)
    return shutdowns
