"""Shared fixtures: isolated XDG state/config roots and throwaway git repositories."""

from __future__ import annotations

import atexit
import functools
import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from fovea import cli

AGENT_ENV_VARS = (
    "HC_TERMINAL_ID",
    "HC_SCOPE",
    "CLAUDECODE",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_PID",
    "OPENCODE",
    "OPENCODE_SESSION_ID",
    "CODEX_THREAD_ID",
    "CLAUDE_CODE_REMOTE",
    "FOVEA_REVIEW_RUNNER",
)


def _real_git_dir() -> str:
    """macOS's `/usr/bin/git` is an `xcrun` shim that triples the cost of each of the suite's git calls."""
    # Child processes inherit the edited PATH, where the shim no longer shows, so hand them the answer.
    if inherited := os.environ.get("FOVEA_TEST_GIT_DIR"):
        return inherited
    if sys.platform != "darwin" or shutil.which("git") != "/usr/bin/git":
        return ""
    found = subprocess.run(["xcrun", "--find", "git"], capture_output=True, text=True, check=False)
    if found.returncode != 0:
        return ""
    # Its own directory, not a symlink: git finds its templates and helpers relative to where it runs from.
    real = str(Path(found.stdout.strip()).parent)
    dirs = os.environ["PATH"].split(os.pathsep)
    # Just ahead of `/usr/bin`, so the toolchain shadows nothing the user put earlier on PATH.
    dirs.insert(dirs.index("/usr/bin") if "/usr/bin" in dirs else len(dirs), real)
    os.environ["PATH"] = os.pathsep.join(dirs)
    os.environ["FOVEA_TEST_GIT_DIR"] = real
    return real


GIT_DIR = _real_git_dir()
# For tests that replace PATH and still need the system tools.
SYSTEM_PATH = os.pathsep.join(filter(None, [GIT_DIR, "/usr/bin", "/bin", "/opt/homebrew/bin"]))


def pytest_xdist_auto_num_workers(config: pytest.Config) -> int | None:
    """Live tests share one Claude daemon and OpenCode home, so they run in one process."""
    markexpr = config.option.markexpr
    return 0 if "live" in markexpr and "not live" not in markexpr else None


def git(cwd: Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return res.stdout.strip()


def run_cli(
    argv: list[str], cwd: Path, env: Mapping[str, str], timeout: float = 120
) -> subprocess.CompletedProcess[str]:
    """The CLI run in this process: one interpreter spawn per call was the suite's dominant cost,
    so tests that only read exit codes and output call this instead of `python -m fovea.cli`."""
    out, err = io.StringIO(), io.StringIO()
    done: dict[str, object] = {}
    entered = threading.Event()

    def call() -> None:
        # Swap by hand and restore only while the streams are still ours: an abandoned worker
        # waking after a timeout must not clobber whatever a later test has installed.
        saved_out, saved_err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = out, err
        entered.set()
        try:
            try:
                code: object = cli.main(argv)
            except SystemExit as exc:  # argparse usage errors exit before main can return
                code = exc.code
            except BaseException as exc:  # re-raised below, so a failing call keeps its traceback
                done["exc"] = exc
                return
        finally:
            if sys.stdout is out:
                sys.stdout = saved_out
            if sys.stderr is err:
                sys.stderr = saved_err
        if code is None:
            code = 0
        elif not isinstance(code, int):
            err.write(f"{code}\n")  # an uncaught exit message goes to stderr in a spawned run
            code = 1
        done["code"] = code

    # Env and cwd stay patched on the calling side so a timeout unwinds them; the interpreter's
    # stdout swap cannot, so restore it by hand if the thread outlives the call.
    real_out, real_err = sys.stdout, sys.stderr
    worker = threading.Thread(target=call, daemon=True)
    with pytest.MonkeyPatch.context() as patch:
        for var, value in env.items():
            patch.setenv(var, value)
        patch.chdir(cwd)
        worker.start()
        # The bound is armed only once the worker owns the streams: a join that expires first
        # abandons it before the swap, and it would steal a later test's stdout.
        entered.wait()
        worker.join(timeout)
    if worker.is_alive():
        sys.stdout, sys.stderr = real_out, real_err
        raise subprocess.TimeoutExpired(argv, timeout)
    if "exc" in done:
        raise done["exc"]
    return subprocess.CompletedProcess(
        argv, int(done["code"]), stdout=out.getvalue(), stderr=err.getvalue()
    )


@pytest.fixture(autouse=True)
def github_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reads real GitHub through the PR refresh; tests that need results patch `fetch_status`."""
    from fovea.adapters.forge.github import ForgeError

    def offline(repo: str, number: int) -> object:
        raise ForgeError("GitHub is offline in tests")

    monkeypatch.setattr("fovea.commands.pr_cache.fetch_status", offline)


@pytest.fixture(autouse=True)
def shortcut_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reaches Shortcut or sees a real token; tests that need it patch `shortcut._send`."""

    def offline(*args: object, **_: object) -> tuple[int, str]:
        raise OSError("Shortcut is offline in tests")

    monkeypatch.setattr("fovea.adapters.tracker.shortcut._send", offline)
    monkeypatch.delenv("SHORTCUT_API_TOKEN", raising=False)


@pytest.fixture(autouse=True)
def opencode_parentless(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test asks a real OpenCode server for a session's parent."""
    monkeypatch.setattr("fovea.commands.runtime.OpenCodeProbe.parent_native_id", lambda self, native_id: "")


@pytest.fixture(autouse=True)
def opencode_unlisted(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test lists sessions through the real `opencode`; tests that need a list pass their own runner."""
    from fovea.adapters import exec as ex
    from fovea.adapters.agent import opencode

    real = opencode._project_sessions

    def offline(cwd: str, run: opencode.Runner, timeout: float) -> list[dict[str, Any]] | None:
        return None if run is ex.run else real(cwd, run, timeout)

    monkeypatch.setattr(opencode, "_project_sessions", offline)


@pytest.fixture(autouse=True)
def tailscale_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test names this computer after the real tailnet; tests that need a name pass their own runner."""

    def offline(*_: object, **__: object) -> object:
        raise OSError("Tailscale is offline in tests")

    monkeypatch.setattr("fovea.adapters.host.name._run", offline)


@pytest.fixture(autouse=True)
def ssh_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test repos have GitHub SSH remotes, so a real fetch can stall on the network or an SSH agent."""
    monkeypatch.setenv("GIT_SSH_COMMAND", "false")


@pytest.fixture(autouse=True)
def herdr_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reaches the real `hc`; tests that need one patch `herdr._run`."""

    def absent(argv: list[str], **_: object) -> object:
        raise FileNotFoundError("hc")

    monkeypatch.setattr("fovea.adapters.ui.herdr._run", absent)
    monkeypatch.setattr("fovea.adapters.launcher.herdr_core._run", absent)


@pytest.fixture(autouse=True)
def sweep_detached_offline(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[list[str]]]:
    """No test launches the real detached sweep; the recorded commands are asserted where it matters."""
    spawned: list[list[str]] = []
    monkeypatch.setattr("fovea.commands.auto_sweep.Popen", lambda command, **_: spawned.append(command))
    yield spawned


@pytest.fixture(autouse=True)
def state_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("HERDR_APP_HOME", str(tmp_path / "herdr-app"))
    xdg_state = tmp_path / "xdg-state"
    # The throwaway-session rule treats `tempfile`'s root as scratch; point it inside this test's
    # own dir so the suite's cwds are not "temp folders", and temp-cwd tests use tmpdir/.
    tmpdir = tmp_path / "tmpdir"
    tmpdir.mkdir()
    monkeypatch.setenv("TMPDIR", str(tmpdir))
    for var in AGENT_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("FOVEA_STATE_DIR", raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg_state))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    # Commands register and scan the repo they run in; the suite's own checkout must not leak into results.
    monkeypatch.chdir(tmp_path)
    yield xdg_state / "fovea"


@functools.cache
def _template_repo() -> Path:
    """One commit on `main`, built once and copied: running git for every test repo dominates the suite."""
    root = Path(tempfile.mkdtemp(prefix="fovea-test-repo-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    git(root, "init", "-q", "-b", "main", "--template=")
    for sub in ("hooks", "info"):
        (root / ".git" / sub).mkdir(exist_ok=True)
    with (root / ".git" / "config").open("a", encoding="utf-8") as config:
        config.write("[user]\n\temail = t@example.com\n\tname = T\n[commit]\n\tgpgsign = false\n")
    (root / "README.md").write_text("x\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "init")
    return root


def make_repo(path: Path, slug: str = "acme/widget") -> Path:
    shutil.copytree(_template_repo(), path)
    with (path / ".git" / "config").open("a", encoding="utf-8") as config:
        config.write(f'[remote "origin"]\n\turl = git@github.com:{slug}.git\n'
                     "\tfetch = +refs/heads/*:refs/remotes/origin/*\n")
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
    monkeypatch.setattr("fovea.adapters.forge.github.commit_checks", lambda repo, sha, **_: [])
    monkeypatch.setattr("fovea.adapters.agent.claude.schedule_shutdown", schedule)
    return shutdowns
