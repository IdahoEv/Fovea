"""`fovea review-state`: the review-rounds status line."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from fovea import cli
from fovea.adapters.forge import github_pr
from fovea.commands import review_bots
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, schema
from fovea.settings import layers

PROVIDERS = Path(__file__).resolve().parents[1] / "assets" / "prompts" / "providers" / "bot"

FAKE_GH = """#!/bin/sh
case "$*" in
  *'repo view'*) cat "$STATE/repo.json" ;;
  *'pulls/7/reviews'*) cat "$STATE/reviews.json" ;;
  *graphql*) cat "$STATE/timeline.json" ;;
  'pr view 7'*) cat "$STATE/head.json" ;;
  'pr view'*) cat "$STATE/current.json" ;;
  *) exit 1 ;;
esac
"""


@pytest.fixture
def gh_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake `gh` that answers from files, and fails for any file a test did not write."""
    state = tmp_path / "gh-state"
    bin_dir = tmp_path / "gh-bin"
    state.mkdir()
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(FAKE_GH, encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("STATE", str(state))
    return state


def answer(state: Path, name: str, value: Any) -> None:
    (state / f"{name}.json").write_text(json.dumps(value), encoding="utf-8")


def log_events(worktree: Path, events: list[dict[str, Any]]) -> None:
    record = {"schema_version": schema.SCHEMA_VERSION, "id": "ws-1"}
    paths.workstream_path(worktree).write_text(json.dumps(record), encoding="utf-8")
    write_log(events)


def write_log(events: list[dict[str, Any]]) -> None:
    log = paths.telemetry_log_dir()
    log.mkdir(parents=True, exist_ok=True)
    rows = [{"type": "review.state", "workstream_id": "ws-1", "host_id": "h", **e} for e in events]
    (log / "2026-12.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def run(capsys: pytest.CaptureFixture[str], worktree: Path, *args: str) -> tuple[int, str, str]:
    with pytest.MonkeyPatch.context() as here:
        here.chdir(worktree)
        code = cli.main(["review-state", *args])
    out = capsys.readouterr()
    return code, out.out.strip(), out.err


STARTED = [
    {"seq": 1, "source": "local", "change": "round_started", "round": 1},
    {"seq": 2, "source": "local", "change": "round_started", "round": 2},
]


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        ([], "0 local"),
        (STARTED, "2 local*"),
        (
            [
                *STARTED,
                {"seq": 3, "source": "github", "change": "round_started", "round": 9},
                {"seq": 4, "source": "local", "change": "summary", "fixed": 1},
                {"seq": 5, "source": "local", "change": "accepted"},
            ],
            "2 local",
        ),
        (
            [
                {"host_id": "b", "seq": 1, "time": "2026-12-01T00:00:02Z", "source": "local",
                 "change": "round_started", "round": 1},
                {"host_id": "a", "seq": 9, "time": "2026-12-01T00:00:03Z", "source": "local", "change": "accepted"},
            ],
            "1 local",
        ),
        ([{"workstream_id": "ws-10", "seq": 1, "source": "local", "change": "round_started", "round": 3}], "0 local"),
    ],
)
def test_local_rounds_come_from_this_workstreams_telemetry(
    gh_state: Path, worktree: Path, capsys: pytest.CaptureFixture[str], events: list[dict[str, Any]], expected: str
) -> None:
    log_events(worktree, events)

    assert run(capsys, worktree, "--bare")[:2] == (0, expected)


def test_local_rounds_survive_a_legacy_rewrite_that_drops_the_workstream_id(
    gh_state: Path, state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    created = workstream_lc.create(
        worktree, slug="add widget", title="Add widget", tickets=[], branch="Is7-add-widget",
        origin="ticket", env=LifecycleEnv(),
    )
    write_log([{**e, "workstream_id": created["id"]} for e in STARTED])
    paths.workstream_path(worktree).write_text(json.dumps({"version": 1, "tickets": []}), encoding="utf-8")

    assert run(capsys, worktree, "--bare")[:2] == (0, "2 local*")


def test_local_rounds_are_read_from_the_configured_log_dir(
    gh_state: Path, worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log_events(worktree, STARTED)
    paths.telemetry_log_dir().rename(tmp_path / "moved-log")
    config = layers.config_root()
    config.mkdir(parents=True, exist_ok=True)
    (config / "config.yaml").write_text(f"telemetry:\n  log_path: {tmp_path / 'moved-log'}\n", encoding="utf-8")

    assert run(capsys, worktree, "--bare")[:2] == (0, "2 local*")


def test_local_overrides_telemetry_and_the_full_line_is_labelled(
    gh_state: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log_events(worktree, STARTED)

    assert run(capsys, worktree, "--local", "5*")[:2] == (0, "Code Review Rounds: 5 local*")
    assert run(capsys, worktree, "--local", "4", "--bare")[:2] == (0, "4 local")


def pr_world(state: Path, *, reviews: list[dict[str, Any]], timeline: list[dict[str, Any]], head: str) -> None:
    answer(state, "repo", {"owner": {"login": "o"}, "name": "r"})
    answer(state, "reviews", [reviews])
    answer(state, "timeline", {"data": {"repository": {"pullRequest": {"timelineItems": {"nodes": timeline}}}}})
    answer(state, "head", {"commits": [{"committedDate": "2025-01-01T00:00:00Z"}, {"committedDate": head}]})


def use_providers(monkeypatch: pytest.MonkeyPatch, *providers: review_bots.BotProvider) -> None:
    monkeypatch.setattr(review_bots, "enabled_providers", lambda values: [(p, "request") for p in providers])


def provider(name: str, **replace: str) -> review_bots.BotProvider:
    text = (PROVIDERS / f"{name}.md").read_text(encoding="utf-8")
    for old, new in replace.items():
        text = text.replace(f"{old}: request", f"{old}: {new}")
    return review_bots.parse_provider(name, text)


def review(login: str, at: str, body: str = "ok") -> dict[str, Any]:
    return {"user": {"login": login}, "submitted_at": at, "body": body}


def requested(login: str, at: str, kind: str = "ReviewRequestedEvent") -> dict[str, Any]:
    return {"__typename": kind, "createdAt": at, "requestedReviewer": {"login": login}}


def test_bot_rounds_and_in_flight_stars_come_from_the_providers(
    gh_state: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    use_providers(monkeypatch, provider("copilot"), provider("coderabbit"))
    pr_world(
        gh_state,
        reviews=[
            review("Copilot", "2026-01-01T00:00:00Z"),
            review("Copilot", "2026-01-01T00:30:00Z", "job was not started because Actions is disabled"),
            review("coderabbitai[bot]", "2026-01-01T01:00:00Z"),
        ],
        timeline=[requested("Copilot", "2026-01-01T03:00:00Z")],
        head="2026-01-01T02:00:00Z",
    )

    code, out, err = run(capsys, worktree, "--bare", "--pr", "7")

    assert (code, out) == (0, "0 local, 1 Copilot*, 1 Coderabbit*"), err


def test_the_current_branchs_pr_is_used_when_none_is_given(
    gh_state: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    use_providers(monkeypatch, provider("copilot"))
    pr_world(gh_state, reviews=[review("Copilot", "2026-01-01T00:00:00Z")], timeline=[], head="2025-01-01T00:00:00Z")
    answer(gh_state, "current", {"number": 7})

    assert run(capsys, worktree, "--bare")[:2] == (0, "0 local, 1 Copilot")


@pytest.mark.parametrize(
    "timeline",
    [
        [],
        [requested("Copilot", "2026-01-01T03:00:00Z"),
         requested("Copilot", "2026-01-01T04:00:00Z", "ReviewRequestRemovedEvent")],
        [{"__typename": "ReviewRequestedEvent", "createdAt": "2026-01-01T03:00:00Z", "requestedReviewer": None}],
    ],
)
def test_a_provider_with_no_completed_or_running_round_is_omitted(
    gh_state: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    timeline: list[dict[str, Any]],
) -> None:
    use_providers(monkeypatch, provider("copilot"))
    pr_world(gh_state, reviews=[], timeline=timeline, head="2026-01-01T00:00:00Z")

    assert run(capsys, worktree, "--bare", "--pr", "7")[:2] == (0, "0 local")


@pytest.mark.parametrize(
    ("body", "expected"),
    [("ok", "0 local, 1 Copilot"), ("job was not started because Actions is disabled", "0 local")],
)
def test_a_review_or_unavailable_notice_answers_the_review_request(
    gh_state: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    body: str, expected: str,
) -> None:
    use_providers(monkeypatch, provider("copilot"))
    pr_world(
        gh_state,
        reviews=[review("Copilot", "2026-01-01T02:00:00Z", body)],
        timeline=[requested("Copilot", "2026-01-01T01:00:00Z")],
        head="2026-01-01T00:00:00Z",
    )

    assert run(capsys, worktree, "--bare", "--pr", "7")[:2] == (0, expected)


def test_each_unavailable_pattern_is_matched_on_its_own(
    gh_state: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    patterns = ("quota", "(?i)rate limit")
    use_providers(monkeypatch, dataclasses.replace(provider("copilot"), unavailable_patterns=patterns))
    pr_world(
        gh_state,
        reviews=[review("Copilot", "2026-01-01T00:00:00Z", "Rate limit reached")],
        timeline=[],
        head="2026-01-01T00:00:00Z",
    )

    assert run(capsys, worktree, "--bare", "--pr", "7")[:2] == (0, "0 local")


@pytest.mark.parametrize(("mode", "expected"), [("push", "0 local, 1 Copilot*"), ("none", "0 local, 1 Copilot")])
def test_a_push_provider_is_in_flight_while_the_head_is_newer_than_its_review(
    gh_state: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    mode: str, expected: str,
) -> None:
    use_providers(monkeypatch, provider("copilot", in_flight=mode))
    pr_world(gh_state, reviews=[review("Copilot", "2026-01-01T00:00:00Z")], timeline=[], head="2026-01-02T00:00:00Z")

    assert run(capsys, worktree, "--bare", "--pr", "7")[:2] == (0, expected)


def test_a_provider_lookup_error_is_a_setup_error(
    gh_state: Path, worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(values: dict[str, Any]) -> None:
        raise review_bots.ProviderError("bad provider")

    monkeypatch.setattr(review_bots, "enabled_providers", boom)

    code, out, err = run(capsys, worktree, "--bare", "--pr", "7")

    assert (code, out) == (5, "") and "bad provider" in err


def test_a_gh_failure_is_a_setup_error(
    gh_state: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run(capsys, worktree, "--bare", "--pr", "7")

    assert (code, out) == (5, "") and "gh repo view" in err


def test_outside_a_worktree_is_a_setup_error(
    gh_state: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = run(capsys, tmp_path, "--bare")

    assert code == 5 and "not inside a git worktree" in err


def test_the_timeline_query_selects_fields_only_inside_type_fragments() -> None:
    """GitHub rejects a field selected on the timeline union itself, which a fake `gh` cannot catch."""
    nodes = github_pr.REVIEW_REQUESTS_QUERY.split("nodes {")[1]

    assert nodes.split("...")[0].split() == ["__typename"]
