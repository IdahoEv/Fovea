"""`fovea start` names workstreams from a ticket's suggested slug line."""

from __future__ import annotations

from pathlib import Path

import pytest

from fovea import cli
from fovea.adapters.tracker import github
from fovea.commands import open_pr as cmd_open_pr
from fovea.commands import start as cmd_start
from fovea.contracts import PrFacts, TicketFact
from fovea.record import paths, query


def run_start(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tickets: list[TicketFact],
    *extra: str,
) -> tuple[dict[str, object], str, Path]:
    by_id = {ticket.id: ticket for ticket in tickets}
    monkeypatch.setattr(github, "fetch", lambda repo, number, cwd=None: by_id[number])
    monkeypatch.setattr(github, "mark_in_progress", lambda *a, **k: None)
    labels: list[str] = []
    real_launch = cmd_start.launch.launch_session

    def spy_launch(**kwargs: object) -> object:
        labels.append(str(kwargs["label"]))
        return real_launch(**kwargs)

    monkeypatch.setattr(cmd_start.launch, "launch_session", spy_launch)
    ids = ",".join(ticket.id for ticket in tickets)
    rc = cli.main(["start", ids, "--launcher", "none", "--dir", str(repo), *extra])
    out = capsys.readouterr().out
    assert rc == 0, out
    worktree = Path(next(line.split("=", 1)[1] for line in out.splitlines() if line.startswith("worktree=")))
    record = query.read_workstream(worktree)
    assert record is not None
    assert len(labels) == 1
    record.record["_label"] = labels[0]
    return record.record, out, worktree


def ticket(number: str, title: str, body: str = "") -> TicketFact:
    return TicketFact(
        provider="github", id=number, url=f"https://github.example/acme/widget/issues/{number}",
        title=title, body=body,
    )


def open_pr_title(worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> str:
    captured: list[str] = []

    def create_pr(repo: str, *, branch: str, base: str, title: str, body_file: Path, draft: bool = False,
                  **kwargs: object) -> PrFacts:
        captured.append(title)
        return PrFacts(number=1, state="open", url="https://github.example/acme/widget/pull/1", title=title)

    monkeypatch.setattr(cmd_open_pr.git, "push", lambda *a, **k: None)
    monkeypatch.setattr(cmd_open_pr.forge, "find_pr", lambda *a, **k: None)
    monkeypatch.setattr(cmd_open_pr.forge, "create_pr", create_pr)
    rc = cli.main(["open-pr", "--no-push", "--review", "none", "--dir", str(worktree)])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert len(captured) == 1
    return captured[0]


def test_start_uses_ticket_slug_line_for_slug_branch_worktree_session_and_pr(
    state_root: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    record, _, worktree = run_start(
        repo, monkeypatch, capsys,
        [ticket("1", "Build the widget export feature", "Fovea Workstream Slug: widget export\nBody.")],
    )

    assert record["slug"] == "widget export"
    assert record["branch"] == "Is1-widget-export"
    assert worktree.name == "Is1-widget-export"
    assert record["_label"] == "[PLAN] Is1 widget export"
    assert open_pr_title(worktree, monkeypatch, capsys) == "Is1: widget export"


def test_open_pr_replaces_a_symlinked_body_file_without_following_it(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, _, worktree = run_start(
        repo, monkeypatch, capsys,
        [ticket("3", "Build the widget export feature", "Fovea Workstream Slug: widget export\n")],
    )
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me\n", encoding="utf-8")
    body = paths.worktree_state_dir(worktree, state_root) / "fovea-pr-body.md"
    body.parent.mkdir(parents=True, exist_ok=True)
    body.symlink_to(victim)
    open_pr_title(worktree, monkeypatch, capsys)
    assert victim.read_text(encoding="utf-8") == "keep me\n"
    assert body.is_file() and not body.is_symlink()


def test_start_explicit_slug_flag_overrides_ticket_line(
    state_root: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    record, _, worktree = run_start(
        repo, monkeypatch, capsys,
        [ticket("2", "Build the widget export feature", "Fovea Workstream Slug: ticket slug\n")],
        "--slug", "override slug",
    )

    assert record["slug"] == "override slug"
    assert record["branch"] == "Is2-override-slug"
    assert worktree.name == "Is2-override-slug"
    assert record["_label"] == "[PLAN] Is2 override slug"
    assert open_pr_title(worktree, monkeypatch, capsys) == "Is2: override slug"


@pytest.mark.parametrize("body", [
    "No slug line here.",
    "Fovea Workstream Slug:\n",
    "Fovea Workstream Slug: onlyone\n",
    "Fovea Workstream Slug: Fix Login\n",
    "Fovea Workstream Slug: update the widget\n",
    "Fovea Workstream Slug: Is3 widget\n",
])
def test_start_falls_back_to_title_when_line_is_missing_empty_or_malformed(
    state_root: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], body: str
) -> None:
    record, _, _ = run_start(
        repo, monkeypatch, capsys, [ticket("3", "Build the widget export feature", body)]
    )

    assert record["slug"] == "build widget export feature"
    assert record["branch"] == "Is3-build-widget-export-feature"


def test_chain_uses_head_ticket_slug_line_and_ignores_later_lines(
    state_root: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    record, _, worktree = run_start(
        repo, monkeypatch, capsys,
        [
            ticket("10", "Head ticket", "Fovea Workstream Slug: head chosen slug\n"),
            ticket("11", "Later ticket", "Fovea Workstream Slug: later ignored slug\n"),
        ],
    )

    assert record["slug"] == "head chosen slug"
    assert record["branch"] == "Is10+11-head-chosen-slug"
    assert worktree.name == "Is10+11-head-chosen-slug"
    assert record["_label"] == "[PLAN] Is10+(1) head chosen slug"


def test_chain_ignores_later_ticket_line_when_head_has_none(
    state_root: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    record, _, _ = run_start(
        repo, monkeypatch, capsys,
        [
            ticket("12", "Head ticket", "No suggested slug."),
            ticket("13", "Later ticket", "Fovea Workstream Slug: later ignored slug\n"),
        ],
    )

    assert record["slug"] == "head ticket"
    assert record["branch"] == "Is12+13-head-ticket"
