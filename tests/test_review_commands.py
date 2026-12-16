"""`fovea request-review` and `fovea review-unattended`, with fake `gh` and no dotfiles helpers on PATH."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from fakes import install_fakes
from fovea import cli
from fovea.record import paths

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
    code, out, err = run(capsys, "request-review", "--level", "copilot+claude", "--pr", "7", "--dir", str(worktree))
    assert code == 1 and "no claude.yml workflow" in err
    assert "review_requested=copilot" in out

    monkeypatch.setenv("FAKE_GH_WORKFLOWS", "claude.yml")
    code, out, _ = run(capsys, "request-review", "--level", "copilot+claude", "--pr", "7", "--dir", str(worktree))
    assert code == 0 and "pr_number=7" in out
    assert json.loads(gh.read_text())["dispatched"] == [["claude.yml", "--repo", "acme/widget", "-f", "pr_number=7"]]


def test_claude_level_reports_a_failed_workflow_lookup_instead_of_a_missing_workflow(
    gh: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_GH_WORKFLOW_ERROR", "1")
    code, _, err = run(capsys, "request-review", "--level", "copilot+claude", "--pr", "7", "--dir", str(worktree))
    assert code == 1
    assert "Bad credentials" in err and "no claude.yml workflow" not in err


def test_unattended_is_off_until_the_setting_opts_in(
    state_root: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(capsys, "review-unattended", "active", "--dir", str(worktree))[0] == 1

    user_config(tmp_path, "reviews:\n  github:\n    unattended: true\n")
    assert run(capsys, "review-unattended", "active", "--dir", str(worktree))[0] == 0

    user_config(tmp_path, "reviews:\n  github:\n    unattended: true\n    request: false\n")
    assert run(capsys, "review-unattended", "active", "--dir", str(worktree))[0] == 1


def test_next_round_counts_to_the_cap_then_refuses_until_reset(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def next_round(*extra: str) -> tuple[int, str]:
        code, out, _ = run(capsys, "review-unattended", "next-round", "--dir", str(worktree), *extra)
        return code, out.strip()

    assert next_round("--max", "2") == (0, "round=1")
    assert next_round("--max", "2") == (0, "round=2 last=1")
    assert next_round("--max", "2") == (1, "cap=reached")
    assert (paths.worktree_state_dir(worktree, state_root) / "review-unattended-round").is_file()

    assert run(capsys, "review-unattended", "reset", "--dir", str(worktree))[0] == 0
    assert next_round("--max", "2") == (0, "round=1")


def test_next_round_cap_defaults_to_the_max_rounds_setting(
    state_root: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user_config(tmp_path, "reviews:\n  github:\n    max_rounds: 1\n")

    first = run(capsys, "review-unattended", "next-round", "--dir", str(worktree))
    second = run(capsys, "review-unattended", "next-round", "--dir", str(worktree))

    assert first[:2] == (0, "round=1 last=1\n")
    assert second[:2] == (1, "cap=reached\n")


def test_reset_reports_failure_when_the_counter_cannot_be_removed(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def deny(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(Path, "unlink", deny)

    code, _, err = run(capsys, "review-unattended", "reset", "--dir", str(worktree))

    assert code == 2
    assert "cannot reset round counter" in err
