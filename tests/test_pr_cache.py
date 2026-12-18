"""PR refresh cache (B11): what `fovea list` and `fovea refresh` read from GitHub and keep."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from conftest import git
from fovea import cli
from fovea.adapters.forge import github as forge
from fovea.commands import pr_cache
from fovea.contracts import PrStatus
from fovea.lifecycle import pr as pr_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query

ENV = LifecycleEnv()
T0 = "2026-12-11T10:00:00Z"


def at(seconds: int) -> str:
    start = datetime.fromisoformat(T0.replace("Z", "+00:00"))
    return (start + timedelta(seconds=seconds)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def target(number: int = 11, ws: str = "ws-000000000001") -> pr_cache.Target:
    return pr_cache.Target(workstream_id=ws, repo="acme/widget", number=number)


class FakeGitHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []
        self.results: dict[int, PrStatus | Exception] = {}

    def __call__(self, repo: str, number: int) -> PrStatus:
        self.calls.append((repo, number))
        result = self.results.get(number, PrStatus(number=number, state="open", head="h1", checks="passing",
                                                    approval="approved", conflicts="clean"))
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def gh() -> FakeGitHub:
    return FakeGitHub()


def cached(number: int = 11) -> dict[str, Any]:
    entry = query.read_cache_pr("acme", "widget", number)
    assert entry is not None
    return entry


def test_success_writes_state_checks_approval_conflicts_and_read_at(state_root: Path, gh: FakeGitHub) -> None:
    report = pr_cache.refresh([target()], now=T0, fetch=gh)
    assert report.read == [target()]
    entry = cached()
    assert entry["read_at"] == T0 and entry["attempted_at"] == T0
    assert entry["pr"] == {
        "state": "open", "head": "h1", "checks": "passing", "approval": "approved", "conflicts": "clean",
        "draft": False, "merged_at": "", "url": "",
    }
    assert "error" not in entry


def test_fresh_entries_are_not_read_again_unless_forced(state_root: Path, gh: FakeGitHub) -> None:
    pr_cache.refresh([target()], now=T0, fetch=gh)
    pr_cache.refresh([target()], now=at(pr_cache.FRESH_FOR - 1), fetch=gh)
    assert len(gh.calls) == 1
    pr_cache.refresh([target()], now=at(pr_cache.FRESH_FOR - 1), fetch=gh, force=True)
    pr_cache.refresh([target()], now=at(2 * pr_cache.FRESH_FOR), fetch=gh)
    assert len(gh.calls) == 3


def test_failed_call_keeps_the_old_value_and_its_read_time(state_root: Path, gh: FakeGitHub) -> None:
    pr_cache.refresh([target()], now=T0, fetch=gh)
    gh.results[11] = forge.ForgeError("gh pr view failed: offline")
    report = pr_cache.refresh([target()], now=at(600), fetch=gh)
    assert report.failed == [(target(), "gh pr view failed: offline")]
    entry = cached()
    assert entry["read_at"] == T0 and entry["attempted_at"] == at(600)
    assert entry["pr"]["checks"] == "passing" and entry["error"] == "gh pr view failed: offline"
    assert pr_cache.describe(target(), entry, at(600)) == (
        "acme/widget#11: refresh failed (gh pr view failed: offline); keeping values read 10m ago"
    )


def test_first_failure_leaves_no_values(state_root: Path, gh: FakeGitHub) -> None:
    gh.results[11] = forge.ForgeError("gh pr view failed: offline")
    pr_cache.refresh([target()], now=T0, fetch=gh)
    entry = cached()
    assert "pr" not in entry and "read_at" not in entry and entry["error"]


def test_success_after_failure_clears_the_error(state_root: Path, gh: FakeGitHub) -> None:
    gh.results[11] = forge.ForgeError("offline")
    pr_cache.refresh([target()], now=T0, fetch=gh)
    del gh.results[11]
    pr_cache.refresh([target()], now=at(pr_cache.FRESH_FOR), fetch=gh)
    assert "error" not in cached() and cached()["read_at"] == at(pr_cache.FRESH_FOR)


def test_rate_limit_ends_the_refresh_and_keeps_cached_values(state_root: Path, gh: FakeGitHub) -> None:
    targets = [target(number, f"ws-0000000000{number}") for number in range(11, 17)]
    pr_cache.refresh(targets, now=T0, fetch=gh)
    gh.results[12] = forge.RateLimited("gh pr view failed: API rate limit exceeded")
    gh.calls.clear()
    report = pr_cache.refresh(targets, now=at(600), fetch=gh)
    assert sorted(number for _, number in gh.calls) == [11, 12, 13, 14]
    assert report.rate_limited and report.deferred == targets[4:]
    assert report.read == [targets[0], targets[2], targets[3]]
    assert cached(12)["read_at"] == T0 and cached(12)["rate_limited"] is True
    assert cached(13)["read_at"] == at(600) and cached(15)["attempted_at"] == T0


def test_due_prs_are_read_four_at_a_time(state_root: Path) -> None:
    together = threading.Barrier(pr_cache.BATCH, timeout=5)
    lock, active, most = threading.Lock(), 0, 0

    def fetch(repo: str, number: int) -> PrStatus:
        nonlocal active, most
        with lock:
            active += 1
            most = max(most, active)
        together.wait()
        with lock:
            active -= 1
        return PrStatus(number=number, state="open")

    targets = [target(number, f"ws-0000000000{number}") for number in range(11, 19)]
    assert pr_cache.refresh(targets, now=T0, fetch=fetch).read == targets
    assert most == 4


def test_a_forced_refresh_still_reads_the_prs_before_one_that_is_backing_off(
    state_root: Path, gh: FakeGitHub
) -> None:
    targets = [target(number, f"ws-0000000000{number}") for number in (11, 12, 13)]
    gh.results[12] = forge.RateLimited("rate limit")
    pr_cache.refresh([targets[1]], now=T0, fetch=gh)
    gh.calls.clear()
    report = pr_cache.refresh(targets, now=at(10), fetch=gh, force=True)
    assert gh.calls == [("acme/widget", 11)]
    assert report.read == targets[:1] and report.deferred == targets[1:] and report.rate_limited


def test_rate_limited_pr_waits_out_the_backoff_even_when_forced(state_root: Path, gh: FakeGitHub) -> None:
    gh.results[11] = forge.RateLimited("rate limit")
    pr_cache.refresh([target()], now=T0, fetch=gh)
    del gh.results[11]
    forced = pr_cache.refresh([target()], now=at(pr_cache.RATE_LIMIT_BACKOFF - 1), fetch=gh, force=True)
    assert len(gh.calls) == 1
    assert forced.deferred == [target()] and forced.rate_limited
    pr_cache.refresh([target()], now=at(pr_cache.RATE_LIMIT_BACKOFF), fetch=gh)
    assert len(gh.calls) == 2 and "rate_limited" not in cached()


def test_prs_not_due_are_not_deferred_by_a_rate_limit(state_root: Path, gh: FakeGitHub) -> None:
    targets = [target(11), target(12, "ws-000000000002")]
    pr_cache.refresh([targets[1]], now=at(590), fetch=gh)
    gh.results[11] = forge.RateLimited("rate limit")
    report = pr_cache.refresh(targets, now=at(600), fetch=gh)
    assert report.rate_limited and report.deferred == []


def make_ws_with_pr(repo: Path, tmp_path: Path, branch: str, number: int | None, state: str = "open") -> str:
    wt = tmp_path / branch
    git(repo, "worktree", "add", "-q", "-b", branch, str(wt))
    ws = workstream_lc.create(wt, slug=branch, tickets=[], branch=branch, origin="ticket", env=ENV)
    if number is not None:
        pr_lc.record_pr(wt, number=number, state=state, env=ENV)
    return str(ws["id"])


def test_targets_are_open_prs_of_readable_workstreams_with_a_github_repo(
    state_root: Path, repo: Path, tmp_path: Path
) -> None:
    with_pr = make_ws_with_pr(repo, tmp_path, "a", 11)
    make_ws_with_pr(repo, tmp_path, "b", None)
    make_ws_with_pr(repo, tmp_path, "c", 12, state="merged")
    local_only = tmp_path / "local-only"
    local_only.mkdir()
    git(local_only, "init", "-q", "-b", "main")
    (local_only / "f").write_text("x")
    git(local_only, "add", ".")
    git(local_only, "-c", "user.email=t@e", "-c", "user.name=T", "commit", "-q", "-m", "i")
    ws = workstream_lc.create(local_only, slug="x", tickets=[], branch="main", origin="ticket", env=ENV)
    pr_lc.record_pr(local_only, number=13, state="open", env=ENV)

    found = pr_cache.targets(query.load_host())
    assert found == [pr_cache.Target(workstream_id=with_pr, repo="acme/widget", number=11)]
    assert ws["id"] not in {t.workstream_id for t in found}


def test_refresh_command_forces_a_read_and_reports_failures(
    state_root: Path, repo: Path, tmp_path: Path, gh: FakeGitHub, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    make_ws_with_pr(repo, tmp_path, "a", 11)
    make_ws_with_pr(repo, tmp_path, "b", 12)
    monkeypatch.setattr(pr_cache, "fetch_status", gh)
    gh.results[12] = forge.ForgeError("gh pr view failed: offline")

    assert cli.main(["refresh"]) == 1
    out = capsys.readouterr()
    assert "acme/widget#11: read" in out.out
    assert "acme/widget#12: refresh failed (gh pr view failed: offline); no values yet" in out.out
    assert cli.main(["refresh"]) == 1
    assert len(gh.calls) == 4


def test_refresh_due_skips_prs_read_a_moment_ago(
    state_root: Path, repo: Path, tmp_path: Path, gh: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_ws_with_pr(repo, tmp_path, "a", 11)
    monkeypatch.setattr(pr_cache, "fetch_status", gh)
    for seconds, reads in ((0, 1), (pr_cache.FRESH_FOR - 1, 1), (pr_cache.FRESH_FOR, 2)):
        monkeypatch.setattr(pr_cache, "utc_now", lambda seconds=seconds: at(seconds))
        assert cli.main(["refresh", "--due"]) == 0
        assert len(gh.calls) == reads


def test_list_refreshes_due_prs(
    state_root: Path, repo: Path, tmp_path: Path, gh: FakeGitHub, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    make_ws_with_pr(repo, tmp_path, "a", 11)
    monkeypatch.setattr(pr_cache, "fetch_status", gh)
    assert cli.main(["list", "--no-refresh"]) == 0
    assert gh.calls == [] and query.read_cache_pr("acme", "widget", 11) is None
    assert cli.main(["list", "--json"]) == 0
    assert cli.main(["list", "--json"]) == 0
    assert gh.calls == [("acme/widget", 11)]
    assert cached()["pr"]["approval"] == "approved"
