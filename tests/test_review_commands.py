"""`fovea request-review` (including `--if-idle`), with fake `gh` and no dotfiles helpers on PATH."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from fakes import install_fakes
from fovea import cli

PR = {"number": 7, "state": "OPEN", "url": "https://github.example/acme/widget/pull/7", "title": "t",
      "headRefOid": "", "mergedAt": None, "head": "Is7-add-widget", "base": "main", "body": "", "draft": False}


@pytest.fixture
def gh(state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "fake-bin"
    install_fakes(bin_dir)
    system = [p for p in ("/usr/bin", "/bin") if Path(p).is_dir()]
    monkeypatch.setenv("PATH", os.pathsep.join([str(bin_dir), *system]))
    state = tmp_path / "gh-state.json"
    state.write_text(json.dumps({"prs": [PR], "comments": [], "reviewers": {}}), encoding="utf-8")
    monkeypatch.setenv("FAKE_GH_STATE", str(state))
    return state


def user_config(tmp_path: Path, text: str) -> None:
    (tmp_path / "xdg-config" / "fovea").mkdir(parents=True, exist_ok=True)
    (tmp_path / "xdg-config" / "fovea" / "config.yaml").write_text(text, encoding="utf-8")


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_request_review_re_requests_the_bot_on_the_branch_pr(
    gh: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = run(capsys, "request-review", "--dir", str(worktree))

    assert code == 0
    assert "pr_number=7" in out
    assert json.loads(gh.read_text())["reviewers"] == {"7": ["@copilot"]}


def test_blocked_request_is_reported_not_treated_as_a_re_request(
    gh: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_GH_BLOCK_REVIEWER", "1")

    code, out, err = run(capsys, "request-review", "--dir", str(worktree))

    assert code == 1
    assert "pr_number" not in out and "review_requested" not in out
    assert "blocked" in err and "Copilot is not enabled" in err


def test_request_review_is_blocked_when_the_setting_turns_requests_off(
    gh: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user_config(tmp_path, "reviews:\n  github:\n    request: false\n")

    code, out, err = run(capsys, "request-review", "--dir", str(worktree))

    assert code == 1
    assert out == ""
    assert "blocked" in err
    assert json.loads(gh.read_text())["reviewers"] == {}


def test_claude_level_dispatches_the_workflow_and_reports_a_missing_one(
    gh: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    code, out, err = run(capsys, "request-review", "--level", "bots+claude", "--pr", "7", "--dir", str(worktree))
    assert code == 1 and "no claude.yml workflow" in err
    assert "review_requested=copilot" in out

    monkeypatch.setenv("FAKE_GH_WORKFLOWS", "claude.yml")
    code, out, _ = run(capsys, "request-review", "--level", "bots+claude", "--pr", "7", "--dir", str(worktree))
    assert code == 0 and "pr_number=7" in out
    assert json.loads(gh.read_text())["dispatched"] == [["claude.yml", "--repo", "acme/widget", "-f", "pr_number=7"]]


def test_claude_level_reports_a_failed_workflow_lookup_instead_of_a_missing_workflow(
    gh: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_GH_WORKFLOW_ERROR", "1")
    code, _, err = run(capsys, "request-review", "--level", "bots+claude", "--pr", "7", "--dir", str(worktree))
    assert code == 1
    assert "Bad credentials" in err and "no claude.yml workflow" not in err


def test_if_idle_skips_when_a_review_is_already_waiting_and_requests_when_idle(
    gh: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from fovea.commands import request_review

    monkeypatch.setattr(request_review.github_pr, "reviews", lambda *a, **k: [])
    monkeypatch.setattr(request_review.github_pr, "head_committed_at", lambda *a, **k: "2026-01-01T00:00:00Z")
    monkeypatch.setattr(
        request_review.github_pr,
        "review_request_events",
        lambda *a, **k: [
            {
                "__typename": "ReviewRequestedEvent",
                "createdAt": "2026-01-01T01:00:00Z",
                "requestedReviewer": {"login": "Copilot"},
            }
        ],
    )

    code, out, err = run(capsys, "request-review", "--if-idle", "--dir", str(worktree))
    assert code == 0, err
    assert "review_waiting=copilot" in out
    assert "review_requested=" not in out
    assert json.loads(gh.read_text())["reviewers"] == {}

    monkeypatch.setattr(request_review.github_pr, "review_request_events", lambda *a, **k: [])
    code, out, err = run(capsys, "request-review", "--if-idle", "--dir", str(worktree))
    assert code == 0, err
    assert "review_requested=copilot" in out
    assert "review_waiting=" not in out
    assert json.loads(gh.read_text())["reviewers"] == {"7": ["@copilot"]}


def test_review_request_events_paginates_backwards(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    from fovea.adapters.forge import github_pr

    calls: list[list[str]] = []

    def fake_run(cmd: list[str], *, cwd: str | None = None, timeout: int = 60) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if any(arg.startswith("before=") for arg in cmd):
            payload = {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "timelineItems": {
                                "pageInfo": {"hasPreviousPage": False, "startCursor": None},
                                "nodes": [
                                    {
                                        "__typename": "ReviewRequestedEvent",
                                        "createdAt": "2026-01-01T00:00:00Z",
                                        "requestedReviewer": {"login": "Copilot"},
                                    }
                                ],
                            }
                        }
                    }
                }
            }
        else:
            payload = {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "timelineItems": {
                                "pageInfo": {"hasPreviousPage": True, "startCursor": "CUR1"},
                                "nodes": [
                                    {
                                        "__typename": "ReviewRequestedEvent",
                                        "createdAt": "2026-01-02T00:00:00Z",
                                        "requestedReviewer": {"login": "other-bot"},
                                    }
                                ],
                            }
                        }
                    }
                }
            }
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=json.dumps(payload), stderr="")

    events = github_pr.review_request_events("acme", "widget", "7", run=fake_run)
    assert len(calls) == 2
    assert any("before=CUR1" in arg for arg in calls[1])
    assert [e["createdAt"] for e in events] == ["2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"]


def test_if_idle_skips_push_pr_comment_provider_with_unanswered_request_comment(
    gh: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from fovea.commands import request_review

    user_config(tmp_path, "reviews:\n  github:\n    reviewer: coderabbit\n    trigger: request\n")
    monkeypatch.setattr(request_review.github_pr, "reviews", lambda *a, **k: [])
    monkeypatch.setattr(request_review.github_pr, "review_request_events", lambda *a, **k: [])
    monkeypatch.setattr(request_review.github_pr, "head_committed_at", lambda *a, **k: "2026-01-01T00:00:00Z")
    monkeypatch.setattr(
        request_review.github_pr,
        "issue_comments",
        lambda *a, **k: [{"body": "@coderabbitai review", "created_at": "2026-01-01T01:00:00Z"}],
        raising=False,
    )

    code, out, err = run(capsys, "request-review", "--if-idle", "--dir", str(worktree))
    assert code == 0, err
    assert "review_waiting=coderabbit" in out
    assert "review_requested=" not in out
    assert json.loads(gh.read_text()).get("pr_comments", []) == []

    # Once a review arrives after the request comment, --if-idle may request again.
    monkeypatch.setattr(
        request_review.github_pr,
        "reviews",
        lambda *a, **k: [{"user": {"login": "coderabbitai[bot]"}, "submitted_at": "2026-01-01T02:00:00Z", "body": "ok"}],
    )
    code, out, err = run(capsys, "request-review", "--if-idle", "--dir", str(worktree))
    assert code == 0, err
    assert "review_requested=coderabbit" in out
    assert json.loads(gh.read_text())["pr_comments"] == [{"pr": "7", "body": "@coderabbitai review"}]
