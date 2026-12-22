"""`fovea start` against a fake Shortcut API (ADR-0002 tracker boundary)."""

from __future__ import annotations

import io
import json
import os
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from fovea import cli
from fovea.adapters.tracker import TrackerError, shortcut
from fovea.record import query

UNSTARTED, STARTED, REVIEW = 500, 501, 502
REAL_SEND = shortcut._send  # captured before the offline fixture replaces it


class FakeShortcut:
    def __init__(self) -> None:
        self.stories: dict[int, dict[str, Any]] = {}
        self.calls: list[tuple[str, str, str, Any]] = []
        self.errors: dict[str, int | Exception] = {}
        self.add(74618, "Build the widget export feature", "Export the widgets.")

    def add(self, number: int, name: str, description: str = "") -> None:
        self.stories[number] = {
            "id": number, "name": name, "description": description, "story_type": "feature",
            "app_url": f"https://app.shortcut.example/acme/story/{number}",
            "workflow_id": 9, "workflow_state_id": UNSTARTED, "labels": [{"name": "backend"}], "estimate": 3,
        }

    def __call__(self, method: str, path: str, token: str, body: Any = None) -> tuple[int, str]:
        self.calls.append((method, path, token, body))
        failure = self.errors.get(method)
        if isinstance(failure, Exception):
            raise failure
        if failure:
            return failure, '{"message": "nope"}'
        kind, number = path.strip("/").split("/")
        if kind == "workflows":
            states = [{"id": REVIEW, "name": "In Review", "position": 30},
                      {"id": UNSTARTED, "name": "To Do", "position": 10},
                      {"id": STARTED, "name": "In Development", "position": 20}]
            return 200, json.dumps({"id": int(number), "states": states})
        story = self.stories.get(int(number))
        if story is None:
            return 404, '{"message": "Resource not found."}'
        if method == "PUT":
            story.update(body)
        return 200, json.dumps(story)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeShortcut:
    api = FakeShortcut()
    monkeypatch.setattr(shortcut, "_send", api)
    monkeypatch.setenv("SHORTCUT_API_TOKEN", "test-token")
    return api


def configure(extra: str = "  shortcut:\n    in_progress_state: In Development\n") -> None:
    config = Path(os.environ["XDG_CONFIG_HOME"]) / "fovea" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(f"tracker:\n  provider: shortcut\n{extra}", encoding="utf-8")


def start(repo: Path, capsys: pytest.CaptureFixture[str], ids: str) -> tuple[int, str, str]:
    rc = cli.main(["start", ids, "--launcher", "none", "--dir", str(repo)])
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def value(out: str, key: str) -> str:
    return next(line.split("=", 1)[1] for line in out.splitlines() if line.startswith(f"{key}="))


def assert_no_worktree(repo: Path) -> None:
    assert not list(repo.parent.glob("**/sc-*"))


@pytest.mark.parametrize("ref", ["74618", "sc-74618", "SC-74618", "sc74618"])
def test_start_fetches_the_story_and_names_the_branch_from_it(
    state_root: Path, repo: Path, fake: FakeShortcut, capsys: pytest.CaptureFixture[str], ref: str
) -> None:
    configure()

    rc, out, err = start(repo, capsys, ref)

    assert rc == 0, err
    assert value(out, "branch") == "sc74618-build-widget-export-feature"
    record = query.read_workstream(Path(value(out, "worktree")))
    assert record is not None
    assert record.record["tickets"] == [{
        "provider": "shortcut", "id": "74618", "title": "Build the widget export feature",
        "url": "https://app.shortcut.example/acme/story/74618",
    }]
    kickoff = Path(value(out, "kickoff")).read_text(encoding="utf-8")
    assert "Shortcut story sc74618" in kickoff
    assert "Export the widgets." in kickoff
    assert {token for _, _, token, _ in fake.calls} == {"test-token"}


def test_fetch_reports_the_workflow_state(fake: FakeShortcut) -> None:
    ticket = shortcut.fetch("acme/widget", "74618")

    assert (ticket.state, ticket.type, ticket.labels, ticket.estimate) == ("To Do", "feature", ("backend",), "3")


def test_start_marks_every_story_of_a_chain_in_progress(
    state_root: Path, repo: Path, fake: FakeShortcut, capsys: pytest.CaptureFixture[str]
) -> None:
    configure()
    fake.add(74619, "Second")

    rc, out, err = start(repo, capsys, "sc-74618,74619")

    assert rc == 0, err
    assert "warning" not in out
    assert "Shortcut stories sc74618, sc74619" in Path(value(out, "kickoff")).read_text(encoding="utf-8")
    assert [story["workflow_state_id"] for story in fake.stories.values()] == [STARTED, STARTED]


@pytest.mark.parametrize(("extra", "failure", "reason"), [
    ("", None, "tracker.shortcut.in_progress_state is not set"),
    ("  shortcut:\n    in_progress_state: Nowhere\n", None, "Nowhere"),
    ("  shortcut:\n    in_progress_state: in development\n", 500, "HTTP 500"),
    ("  shortcut:\n    in_progress_state: In Development\n", TimeoutError("timed out"), "timed out"),
])
def test_a_failure_to_mark_warns_and_still_starts(
    state_root: Path, repo: Path, fake: FakeShortcut, capsys: pytest.CaptureFixture[str],
    extra: str, failure: int | Exception | None, reason: str,
) -> None:
    configure(extra)
    if failure:
        fake.errors["PUT"] = failure

    rc, out, err = start(repo, capsys, "74618")

    assert rc == 0, err
    warning = next(line for line in out.splitlines() if line.startswith("warning:"))
    assert "74618" in warning and reason in warning
    assert Path(value(out, "kickoff")).exists()


@pytest.mark.parametrize(("current", "warns"), [(STARTED, False), (REVIEW, True)])
def test_a_story_already_at_or_past_the_target_is_not_moved(
    state_root: Path, repo: Path, fake: FakeShortcut, capsys: pytest.CaptureFixture[str],
    current: int, warns: bool,
) -> None:
    configure()
    fake.stories[74618]["workflow_state_id"] = current

    rc, out, err = start(repo, capsys, "74618")

    assert rc == 0, err
    assert [method for method, *_ in fake.calls if method == "PUT"] == []
    assert ("In Review" in out) is warns
    assert ("warning:" in out) is warns


@pytest.mark.parametrize(("failure", "reason"), [
    (401, "SHORTCUT_API_TOKEN"),
    (503, "HTTP 503"),
    (urllib.error.URLError("no route to host"), "no route to host"),
])
def test_an_unusable_tracker_fails_before_any_worktree(
    state_root: Path, repo: Path, fake: FakeShortcut, capsys: pytest.CaptureFixture[str],
    failure: int | Exception, reason: str,
) -> None:
    configure()
    fake.errors["GET"] = failure

    rc, out, err = start(repo, capsys, "74618")

    assert rc == 1
    assert "tracker.provider" in err and reason in err
    assert "worktree=" not in out
    assert_no_worktree(repo)


def test_a_missing_token_fails_without_calling_shortcut(
    state_root: Path, repo: Path, fake: FakeShortcut, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure()
    monkeypatch.delenv("SHORTCUT_API_TOKEN")

    rc, _, err = start(repo, capsys, "74618")

    assert rc == 1
    assert "tracker.provider" in err and "SHORTCUT_API_TOKEN" in err
    assert fake.calls == []
    assert_no_worktree(repo)


@pytest.mark.parametrize(("ref", "reason"), [
    ("999", "not found"),
    ("../epics/1", "not a Shortcut story"),
    ("sc-\u0661", "not a Shortcut story"),
])
def test_a_bad_story_reference_fails(
    state_root: Path, repo: Path, fake: FakeShortcut, capsys: pytest.CaptureFixture[str], ref: str, reason: str
) -> None:
    configure()

    rc, _, err = start(repo, capsys, ref)

    assert rc == 1
    assert reason in err
    assert_no_worktree(repo)


@pytest.mark.parametrize("reply", ["<html>", "[]", "{}"])
def test_a_malformed_reply_is_a_tracker_error(fake: FakeShortcut, reply: str) -> None:
    with pytest.raises(TrackerError, match="malformed"):
        shortcut.fetch("", "74618", send=lambda *a, **k: (200, reply))


def test_the_transport_sends_the_token_and_returns_http_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[urllib.request.Request] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> Any:
        seen.append(request)
        raise urllib.error.HTTPError(request.full_url, 422, "no", Message(), io.BytesIO(b"bad state"))

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    assert REAL_SEND("PUT", "/stories/1", "secret", {"workflow_state_id": 2}) == (422, "bad state")
    assert seen[0].full_url == "https://api.app.shortcut.com/api/v3/stories/1"
    assert seen[0].get_method() == "PUT"
    assert seen[0].get_header("Shortcut-token") == "secret"
    assert json.loads(seen[0].data) == {"workflow_state_id": 2}  # type: ignore[arg-type]
