"""Post-merge commit checks in `fovea finish` and `fovea.adapters.forge.github.commit_checks`."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from conftest import git, stub_landing
from fovea import cli
from fovea.adapters import exec as ex
from fovea.adapters.forge import github as forge
from fovea.adapters.worktree import git as git_adapter
from fovea.commands import finish as finish_cmd
from fovea.contracts import CommitCheck, TicketFact
from fovea.lifecycle import pipeline as pipeline_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths

ENV = LifecycleEnv()
BRANCH = "Is202-post-merge"
SHA = "a" * 40


@pytest.fixture
def ws(state_root: Path, repo: Path, tmp_path: Path) -> Path:
    wt = tmp_path / BRANCH
    git(repo, "worktree", "add", "-q", "-b", BRANCH, str(wt))
    workstream_lc.create(
        wt,
        slug="post-merge",
        tickets=[{"provider": "github", "id": "202"}],
        branch=BRANCH,
        origin="ticket",
        env=ENV,
    )
    return wt


def finish(worktree: Path) -> int:
    return cli.main(["finish", "--tool", "claude", "--dir", str(worktree)])


def _fake_gh(
    run_pages: list[dict[str, object]],
    status_pages: list[dict[str, object]],
):
    def run(argv: list[str], **_: object) -> ex.CommandResult:
        assert argv[:2] == ["gh", "api"]
        assert "--paginate" in argv and "--slurp" in argv
        endpoint = argv[2]
        if endpoint.endswith("/check-runs?per_page=100"):
            return ex.CommandResult(returncode=0, stdout=json.dumps(run_pages), stderr="")
        if endpoint.endswith("/status?per_page=100"):
            return ex.CommandResult(returncode=0, stdout=json.dumps(status_pages), stderr="")
        raise AssertionError(f"unexpected command: {argv}")

    return run


def test_commit_checks_parses_check_runs_and_statuses() -> None:
    runs = [
        {"name": "ci/test", "status": "completed", "conclusion": "success", "html_url": "https://example/1"},
        {"name": "deploy", "status": "completed", "conclusion": "failure", "html_url": "https://example/2"},
        {"name": "migrate", "status": "in_progress", "conclusion": None, "details_url": "https://example/3"},
        {"name": "skip", "status": "completed", "conclusion": "skipped", "html_url": "https://example/4"},
        {"name": "weird", "status": "completed", "conclusion": None, "html_url": "https://example/8"},
    ]
    statuses = [
        {"context": "legacy/ok", "state": "success", "target_url": "https://example/5"},
        {"context": "legacy/fail", "state": "error", "target_url": "https://example/6"},
        {"context": "legacy/wait", "state": "pending", "target_url": "https://example/7"},
        {"context": "legacy/weird", "state": "mystery", "target_url": "https://example/9"},
    ]

    checks = forge.commit_checks("owner/repo", SHA, run=_fake_gh([{"check_runs": runs}], [{"statuses": statuses}]))

    assert checks == [
        CommitCheck("ci/test", "passing", "https://example/1"),
        CommitCheck("deploy", "failing", "https://example/2"),
        CommitCheck("migrate", "pending", "https://example/3"),
        CommitCheck("skip", "passing", "https://example/4"),
        CommitCheck("weird", "unknown", "https://example/8"),
        CommitCheck("legacy/ok", "passing", "https://example/5"),
        CommitCheck("legacy/fail", "failing", "https://example/6"),
        CommitCheck("legacy/wait", "pending", "https://example/7"),
        CommitCheck("legacy/weird", "unknown", "https://example/9"),
    ]


def test_commit_checks_reads_multiple_pages() -> None:
    run_pages: list[dict[str, object]] = [
        {"check_runs": [{"name": "p1", "status": "completed", "conclusion": "success", "html_url": "https://example/1"}]},
        {"check_runs": [{"name": "p2", "status": "completed", "conclusion": "failure", "html_url": "https://example/2"}]},
    ]
    status_pages: list[dict[str, object]] = [
        {"statuses": [{"context": "s1", "state": "success", "target_url": "https://example/3"}]},
        {"statuses": [{"context": "s2", "state": "pending", "target_url": "https://example/4"}]},
    ]

    checks = forge.commit_checks("owner/repo", SHA, run=_fake_gh(run_pages, status_pages))

    assert checks == [
        CommitCheck("p1", "passing", "https://example/1"),
        CommitCheck("p2", "failing", "https://example/2"),
        CommitCheck("s1", "passing", "https://example/3"),
        CommitCheck("s2", "pending", "https://example/4"),
    ]


def test_commit_checks_empty_returns_empty_list() -> None:
    assert forge.commit_checks("owner/repo", SHA, run=_fake_gh([{"check_runs": []}], [{"statuses": []}])) == []


@pytest.mark.parametrize("payload", ["", "[]", "{}", '[{"unexpected": []}]', '[{"check_runs": "bad"}]'])
def test_commit_checks_rejects_empty_or_malformed_response(payload: str) -> None:
    def bad_gh(argv: list[str], **_: object) -> ex.CommandResult:
        return ex.CommandResult(returncode=0, stdout=payload, stderr="")

    with pytest.raises(forge.ForgeError):
        forge.commit_checks("owner/repo", SHA, run=bad_gh)


def test_commit_checks_raises_on_api_error() -> None:
    def fail(argv: list[str], **_: object) -> ex.CommandResult:
        return ex.CommandResult(returncode=1, stdout="", stderr="HTTP 500 boom")

    with pytest.raises(forge.ForgeError, match="HTTP 500 boom"):
        forge.commit_checks("owner/repo", SHA, run=fail)


def test_evaluate_outcomes() -> None:
    assert pipeline_lc.evaluate([]).status == pipeline_lc.PASSING
    assert pipeline_lc.evaluate([CommitCheck("ci", "passing")]).status == pipeline_lc.PASSING
    pending = pipeline_lc.evaluate([CommitCheck("deploy", "pending", "https://example/d")])
    assert pending.status == pipeline_lc.PENDING
    assert "deploy (https://example/d)" in pipeline_lc.format_detail(pending)
    unknown = pipeline_lc.evaluate([CommitCheck("mystery", "unknown", "https://example/u")])
    assert unknown.status == pipeline_lc.PENDING
    assert "mystery (https://example/u)" in pipeline_lc.format_detail(unknown)
    failed = pipeline_lc.evaluate([
        CommitCheck("deploy", "pending", "https://example/d"),
        CommitCheck("migrate", "failing", "https://example/m"),
    ])
    assert failed.status == pipeline_lc.FAILED
    assert "migrate (https://example/m)" in pipeline_lc.format_detail(failed)


def test_failing_check_stops_with_pipeline_failed_and_leaves_everything_untouched(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    closed_tickets: list[str] = []
    monkeypatch.setattr(
        "fovea.adapters.tracker.github.fetch",
        lambda repo, number, **_: TicketFact("github", number, state="open"),
    )
    monkeypatch.setattr(
        "fovea.adapters.tracker.github.close_issue",
        lambda repo, number, comment, **_: closed_tickets.append(number),
    )
    monkeypatch.setattr(
        "fovea.adapters.forge.github.commit_checks",
        lambda repo, sha, **_: [CommitCheck("deploy", "failing", "https://github.com/o/r/runs/99")],
    )

    assert finish(ws) == 2

    out = capsys.readouterr().out
    assert "stopped=pipeline_failed" in out
    assert "deploy" in out
    assert "https://github.com/o/r/runs/99" in out
    assert ws.is_dir()
    assert git_adapter.branch_exists(repo, BRANCH)
    assert paths.workstream_path(ws).is_file()
    assert closed_tickets == []


def test_pending_checks_poll_until_timeout_and_stop_with_pipeline_pending(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    clock = [0.0]
    sleeps: list[float] = []

    def fake_monotonic() -> float:
        return clock[0]

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr("fovea.commands.finish.time.monotonic", fake_monotonic)
    monkeypatch.setattr("fovea.commands.finish.time.sleep", fake_sleep)
    monkeypatch.setattr(
        "fovea.adapters.forge.github.commit_checks",
        lambda repo, sha, **_: [CommitCheck("deploy", "pending", "https://github.com/o/r/runs/42")],
    )

    assert finish(ws) == 2

    out = capsys.readouterr().out
    assert "stopped=pipeline_pending" in out
    assert "deploy" in out
    assert sum(sleeps) == pipeline_lc.DEFAULT_TIMEOUT_SECONDS
    assert all(s == pipeline_lc.DEFAULT_INTERVAL_SECONDS for s in sleeps)
    assert ws.is_dir()
    assert git_adapter.branch_exists(repo, BRANCH)
    assert paths.workstream_path(ws).is_file()


def test_pending_check_turning_green_completes_finish(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_landing(monkeypatch)
    calls = [0]
    clock = [0.0]

    def fake_monotonic() -> float:
        return clock[0]

    def fake_sleep(seconds: float) -> None:
        clock[0] += seconds

    def fake_checks(repo: str, sha: str, **_: object) -> list[CommitCheck]:
        calls[0] += 1
        if calls[0] < 3:
            return [CommitCheck("deploy", "pending", "https://github.com/o/r/runs/42")]
        return [CommitCheck("deploy", "passing", "https://github.com/o/r/runs/42")]

    monkeypatch.setattr("fovea.commands.finish.time.monotonic", fake_monotonic)
    monkeypatch.setattr("fovea.commands.finish.time.sleep", fake_sleep)
    monkeypatch.setattr("fovea.adapters.forge.github.commit_checks", fake_checks)

    assert finish(ws) == 0

    assert calls[0] == 3
    assert not ws.exists()
    assert not git_adapter.branch_exists(repo, BRANCH)


def test_rerun_after_checks_go_green_completes_finish(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    monkeypatch.setattr(
        "fovea.adapters.forge.github.commit_checks",
        lambda repo, sha, **_: [CommitCheck("deploy", "failing", "https://github.com/o/r/runs/1")],
    )
    assert finish(ws) == 2
    assert "stopped=pipeline_failed" in capsys.readouterr().out
    assert ws.is_dir()

    monkeypatch.setattr(
        "fovea.adapters.forge.github.commit_checks",
        lambda repo, sha, **_: [CommitCheck("deploy", "passing", "https://github.com/o/r/runs/2")],
    )
    assert finish(ws) == 0
    assert not ws.exists()
    assert not git_adapter.branch_exists(repo, BRANCH)


def test_no_checks_configured_passes(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_landing(monkeypatch)
    monkeypatch.setattr("fovea.adapters.forge.github.commit_checks", lambda repo, sha, **_: [])

    assert finish(ws) == 0
    assert not ws.exists()
    assert not git_adapter.branch_exists(repo, BRANCH)


def test_unreadable_checks_hands_off_without_touching_worktree(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)

    def boom(repo: str, sha: str, **_: object) -> list[CommitCheck]:
        raise forge.ForgeError("gh api failed")

    monkeypatch.setattr("fovea.adapters.forge.github.commit_checks", boom)

    assert finish(ws) == 3

    assert "handoff=checks-unreadable" in capsys.readouterr().out
    assert ws.is_dir()
    assert git_adapter.branch_exists(repo, BRANCH)
    assert paths.workstream_path(ws).is_file()


def test_transient_rate_limit_retries_until_green(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_landing(monkeypatch)
    calls = [0]
    clock = [0.0]

    def fake_monotonic() -> float:
        return clock[0]

    def fake_sleep(seconds: float) -> None:
        clock[0] += seconds

    def fake_checks(repo: str, sha: str, **_: object) -> list[CommitCheck]:
        calls[0] += 1
        if calls[0] == 1:
            raise forge.RateLimited("HTTP 429 rate limit")
        return [CommitCheck("deploy", "passing", "https://github.com/o/r/runs/42")]

    monkeypatch.setattr("fovea.commands.finish.time.monotonic", fake_monotonic)
    monkeypatch.setattr("fovea.commands.finish.time.sleep", fake_sleep)
    monkeypatch.setattr("fovea.adapters.forge.github.commit_checks", fake_checks)

    assert finish(ws) == 0
    assert calls[0] == 2
    assert not ws.exists()


def test_transient_timeout_error_retries_until_green(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_landing(monkeypatch)
    calls = [0]
    clock = [0.0]

    def fake_monotonic() -> float:
        return clock[0]

    def fake_sleep(seconds: float) -> None:
        clock[0] += seconds

    def fake_checks(repo: str, sha: str, **_: object) -> list[CommitCheck]:
        calls[0] += 1
        if calls[0] == 1:
            raise forge.ForgeError("gh api timed out") from subprocess.TimeoutExpired(["gh"], 20)
        return [CommitCheck("deploy", "passing", "https://github.com/o/r/runs/42")]

    monkeypatch.setattr("fovea.commands.finish.time.monotonic", fake_monotonic)
    monkeypatch.setattr("fovea.commands.finish.time.sleep", fake_sleep)
    monkeypatch.setattr("fovea.adapters.forge.github.commit_checks", fake_checks)

    assert finish(ws) == 0
    assert calls[0] == 2
    assert not ws.exists()


def test_persistent_rate_limit_hands_off_at_deadline(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    stub_landing(monkeypatch)
    clock = [0.0]
    sleeps: list[float] = []

    def fake_monotonic() -> float:
        return clock[0]

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock[0] += seconds

    def always_limited(repo: str, sha: str, **_: object) -> list[CommitCheck]:
        raise forge.RateLimited("HTTP 429 rate limit")

    monkeypatch.setattr("fovea.commands.finish.time.monotonic", fake_monotonic)
    monkeypatch.setattr("fovea.commands.finish.time.sleep", fake_sleep)
    monkeypatch.setattr("fovea.adapters.forge.github.commit_checks", always_limited)

    assert finish(ws) == 3
    assert "handoff=checks-unreadable" in capsys.readouterr().out
    assert sum(sleeps) == pipeline_lc.DEFAULT_TIMEOUT_SECONDS
    assert ws.is_dir()


def test_zero_pipeline_timeout_returns_pending_without_sleeping(
    ws: Path, repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_landing(monkeypatch)
    sleeps: list[float] = []
    monkeypatch.setattr("fovea.commands.finish.time.sleep", sleeps.append)
    monkeypatch.setattr(
        "fovea.adapters.forge.github.commit_checks",
        lambda repo, sha, **_: [CommitCheck("deploy", "pending", "https://github.com/o/r/runs/42")],
    )

    result = finish_cmd.finish_worktree(ws, env=ENV, pipeline_timeout=0.0)

    assert result.code == 2
    assert "stopped=pipeline_pending" in result.reason
    assert sleeps == []
    assert ws.is_dir()
