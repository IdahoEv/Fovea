"""A v0 record rewritten in legacy shape by the dotfiles `open-pr.sh` keeps Fovea's title, tickets and reviews."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from fovea import cli
from fovea.lifecycle import reviews
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv, load_workstream_settings
from fovea.record import paths, query, write
from fovea.record.migrate import recover_clobbered

ENV = LifecycleEnv()
NOW = "2026-12-10T22:27:56Z"
PR = {"number": 36, "url": "https://github.com/acme/widget/pull/36", "state": "open"}


@pytest.fixture
def running(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("fovea.commands.runtime.running_check", lambda caller_session_id="": lambda rec: "unknown")


def dotfiles_rewrite(worktree: Path, tags: list[str], pr: dict[str, Any] | None) -> None:
    """What dotfiles `workstream.py` saves after loading a v0 record: legacy shape, every v0-only field gone."""
    ws_file = worktree / ".workstream.json"
    current = json.loads(ws_file.read_text(encoding="utf-8"))
    ws_file.write_text(json.dumps({
        "version": 1,
        "kind": "ticket",
        "tickets": [{"id": str(t["id"]), "url": str(t.get("url", ""))} for t in current.get("tickets", [])],
        "ticket_provider": current.get("ticket_provider", ""),
        "key": "",
        "key_aliases": [],
        "desc": current.get("desc", ""),
        "type": "",
        "template_source": "default",
        "tags": tags,
        "pr": pr,
        "reviews": {"local": 0, "remote": 0},
        "claude_sessions": [],
        "codex_sessions": [],
    }), encoding="utf-8")


def open_pr_sh(worktree: Path) -> None:
    """`open-pr.sh`: `agent-phase.sh --review G next`, `agent-phase.sh --pr`, `workstream.sh set-pr`."""
    dotfiles_rewrite(worktree, ["G1"], None)
    dotfiles_rewrite(worktree, ["G1", "PR"], None)
    dotfiles_rewrite(worktree, ["G1", "PR"], PR)


@pytest.fixture
def reviewed(state_root: Path, worktree: Path) -> dict[str, Any]:
    """Is34 at the moment of the smoke failure: local review accepted in round 2, GitHub review planned."""
    rec = workstream_lc.create(
        worktree, slug="add duration parser", title="Is34 Add a duration parser [smoke 221733.2]",
        tickets=[{"provider": "github", "id": "34", "url": "https://github.com/acme/widget/issues/34"}],
        branch="Is7-add-widget", origin="ticket", env=ENV,
    )
    reviews.plan(worktree, [("local", ""), ("github", "")], env=ENV)
    reviews.transition(worktree, "local", "start", round_number=2, env=ENV)
    reviews.transition(worktree, "local", "accept", env=ENV)
    return rec


def review_tags(record: dict[str, Any]) -> dict[str, tuple[str, int]]:
    return {r["source"]: (r["status"], r["round"]) for r in record["reviews"]}


def test_fovea_list_keeps_title_tickets_and_review_tags_after_open_pr_sh(
    reviewed: dict[str, Any], worktree: Path, running: None, capsys: pytest.CaptureFixture[str]
) -> None:
    open_pr_sh(worktree)

    assert cli.main(["list", "--json"]) == 0
    [entry] = json.loads(capsys.readouterr().out)["entries"]
    assert entry["status"] != "unreadable"
    assert entry["workstream_id"] == reviewed["id"]
    assert "add duration parser" in entry["name"]
    assert entry["tags"] == ["L2✓ G1", "PR"]


def test_the_next_fovea_write_persists_the_recovered_record(reviewed: dict[str, Any], worktree: Path) -> None:
    open_pr_sh(worktree)

    reviews.transition(worktree, "github", "accept", env=ENV)

    on_disk = json.loads((worktree / ".workstream.json").read_text(encoding="utf-8"))
    assert on_disk["id"] == reviewed["id"]
    assert on_disk["title"] == reviewed["title"]
    assert on_disk["tickets"] == reviewed["tickets"]
    assert review_tags(on_disk) == {"local": ("accepted", 2), "github": ("accepted", 1)}
    assert [(p["number"], p["state"]) for p in on_disk["prs"]] == [(36, "open")]
    assert [e["id"] for e in query.list_index()] == [reviewed["id"]]


def test_close_after_a_clobber_logs_the_title_and_removes_the_last_good_copy(
    reviewed: dict[str, Any], worktree: Path
) -> None:
    open_pr_sh(worktree)
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None and paths.last_good_path(worktree).is_file()

    closed = workstream_lc.close(worktree, outcome="finished", env=ENV)

    assert closed is not None and closed["title"] == reviewed["title"]
    assert not paths.last_good_path(worktree).exists()


def fail_writes_to(monkeypatch: pytest.MonkeyPatch, target: Path) -> None:
    real_write = write.atomic_write_json

    def failing(path: Path, data: Any, **kwargs: Any) -> None:
        if path == target:
            raise OSError(f"{path.parent} is read-only")
        real_write(path, data, **kwargs)

    monkeypatch.setattr(write, "atomic_write_json", failing)


def test_a_failed_last_good_write_leaves_the_record_and_its_copy_unchanged(
    reviewed: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None
    last_good = paths.last_good_path(worktree)
    ws_file = worktree / ".workstream.json"
    before = ws_file.read_text(encoding="utf-8")
    fail_writes_to(monkeypatch, last_good)

    with pytest.raises(OSError):
        reviews.transition(worktree, "github", "start", round_number=1, env=ENV)

    assert ws_file.read_text(encoding="utf-8") == before
    assert json.loads(last_good.read_text(encoding="utf-8")) == json.loads(before)


def test_a_failed_record_write_leaves_no_copy_ahead_of_the_record(
    reviewed: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None
    fail_writes_to(monkeypatch, worktree / ".workstream.json")

    with pytest.raises(OSError):
        reviews.transition(worktree, "github", "start", round_number=1, env=ENV)

    assert not paths.last_good_path(worktree).exists()


def test_a_create_whose_last_good_write_fails_can_be_retried(
    state_root: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None

    def create() -> dict[str, Any]:
        return workstream_lc.create(
            worktree, slug="retry", title="Retry", tickets=[], branch="Is7-add-widget", origin="ticket", env=ENV
        )

    with pytest.MonkeyPatch.context() as failing:
        fail_writes_to(failing, paths.last_good_path(worktree))
        with pytest.raises(OSError):
            create()
    assert not (worktree / ".workstream.json").exists()

    rec = create()
    assert query.read_index(rec["id"]) is not None


def test_a_close_that_cannot_remove_the_last_good_copy_keeps_the_record(
    reviewed: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None
    last_good = paths.last_good_path(worktree)
    real_unlink = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self == last_good:
            raise OSError("git-dir is read-only")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)

    with pytest.raises(OSError):
        workstream_lc.close(worktree, outcome="finished", env=ENV)

    assert (worktree / ".workstream.json").is_file()
    assert [e["id"] for e in query.list_index()] == [reviewed["id"]]


def test_recovery_never_rolls_a_review_back_and_keeps_the_later_stage() -> None:
    last_good = {
        "id": "ws-0123456789ab", "title": "T", "tickets": [{"provider": "github", "id": "1"}], "prs": [],
        "stage": "wip", "stage_updated_at": "2026-12-10T22:00:00Z",
        "reviews": [{"source": "local", "status": "accepted", "round": 2, "updated_at": "2026-12-10T22:00:00Z"}],
    }
    converted = {
        "tickets": [{"provider": "github", "id": "1"}], "prs": [{"number": 5, "state": "open"}],
        "stage": "review", "stage_updated_at": NOW,
        "reviews": [
            {"source": "local", "status": "running", "round": 1, "updated_at": NOW},
            {"source": "github", "status": "running", "round": 1, "updated_at": NOW},
        ],
    }

    rec = recover_clobbered(converted, last_good)

    assert rec["id"] == "ws-0123456789ab" and rec["title"] == "T"
    assert review_tags(rec) == {"local": ("accepted", 2), "github": ("running", 1)}
    assert rec["stage"] == "review" and rec["stage_updated_at"] == NOW
    assert rec["prs"] == [{"number": 5, "state": "open"}]


def test_recovery_keeps_each_reviewer_of_a_source_and_advances_those_behind() -> None:
    last_good = {
        "id": "ws-0123456789ab", "tickets": [], "prs": [], "stage": "review",
        "reviews": [
            {"source": "github", "reviewer": "copilot", "status": "planned", "round": 0, "updated_at": NOW},
            {"source": "github", "reviewer": "coderabbit", "status": "running", "round": 2, "updated_at": NOW},
        ],
    }
    converted = {
        "tickets": [], "prs": [], "stage": "review", "stage_updated_at": NOW,
        "reviews": [{"source": "github", "status": "running", "round": 1, "updated_at": NOW}],
    }

    rec = recover_clobbered(converted, last_good)

    assert [(r["reviewer"], r["status"], r["round"]) for r in rec["reviews"]] == [
        ("copilot", "running", 1),
        ("coderabbit", "running", 2),
    ]
    assert last_good["reviews"][0]["status"] == "planned"


def test_a_record_caught_mid_write_is_retried_before_it_is_unreadable(
    reviewed: dict[str, Any], worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = query.read_workstream
    calls: list[int] = []

    def torn_once(path: Any, **kw: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise query.UnreadableRecord(Path(path), "Expecting value: line 1 column 1 (char 0)")
        return real(path, **kw)

    monkeypatch.setattr(query, "read_workstream", torn_once)
    monkeypatch.setattr(query, "READ_RETRY_DELAY", 0)

    [entry] = query.load_host().workstreams

    assert entry.status == "ok" and len(calls) == 2


def test_recovery_reads_last_good_from_the_writes_state_root(
    state_root: Path, worktree: Path, tmp_path: Path
) -> None:
    custom = tmp_path / "custom-state"
    env = LifecycleEnv(state_root=custom)
    rec = workstream_lc.create(
        worktree, slug="custom root", title="Custom root title", tickets=[],
        branch="Is7-add-widget", origin="ticket", env=env,
    )
    open_pr_sh(worktree)

    read = query.read_workstream(worktree, root=custom)
    assert read is not None and read.record["id"] == rec["id"] and read.record["title"] == "Custom root title"
    [entry] = query.load_host(custom).workstreams
    assert entry.status == "ok" and entry.id == rec["id"] and entry.record is not None
    assert entry.record["title"] == "Custom root title"
    default_read = query.read_workstream(worktree)
    assert default_read is not None and default_read.record["id"] == ""
    ensured = workstream_lc.ensure_v0(worktree, env=env)
    assert ensured is not None and ensured["id"] == rec["id"]


def test_a_last_good_copy_from_another_branch_is_ignored(reviewed: dict[str, Any], worktree: Path) -> None:
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None
    last_good = paths.last_good_path(worktree)
    last_good.write_text(json.dumps({**json.loads(last_good.read_text(encoding="utf-8")), "branch": "Is1-old"}),
                         encoding="utf-8")
    open_pr_sh(worktree)

    read = query.read_workstream(worktree)

    assert read is not None and read.record["id"] == "" and "title" not in read.record


def test_workstream_settings_survive_a_dotfiles_rewrite(reviewed: dict[str, Any], worktree: Path) -> None:
    write.update_workstream(worktree, lambda rec: {**rec, "settings": {"review": {"rounds": 2}}})
    open_pr_sh(worktree)

    settings, error, _ = load_workstream_settings(worktree)

    assert error == "" and settings == {"review": {"rounds": 2}}


def test_a_clobbered_record_with_no_last_good_copy_lists_under_its_index_id(
    reviewed: dict[str, Any], worktree: Path, running: None, capsys: pytest.CaptureFixture[str]
) -> None:
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None
    paths.last_good_path(worktree).unlink()
    open_pr_sh(worktree)

    assert cli.main(["list", "--json"]) == 0
    [entry] = json.loads(capsys.readouterr().out)["entries"]
    assert entry["status"] != "unreadable"
    assert entry["workstream_id"] == reviewed["id"]


def test_a_write_mid_rebase_keeps_the_recovered_record(reviewed: dict[str, Any], worktree: Path) -> None:
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None
    head = gitdir / "HEAD"
    branch_head = head.read_text(encoding="utf-8")
    open_pr_sh(worktree)
    head.write_text("0123456789abcdef0123456789abcdef01234567\n", encoding="utf-8")
    (gitdir / "rebase-merge").mkdir()
    (gitdir / "rebase-merge" / "head-name").write_text(f"refs/heads/{reviewed['branch']}\n", encoding="utf-8")

    reviews.transition(worktree, "github", "accept", env=ENV)
    head.write_text(branch_head, encoding="utf-8")

    read = query.read_workstream(worktree)
    assert read is not None and read.record["title"] == reviewed["title"]
    assert read.record["branch"] == reviewed["branch"]


def test_a_detached_head_outside_a_rebase_ignores_the_last_good_copy(reviewed: dict[str, Any], worktree: Path) -> None:
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None
    open_pr_sh(worktree)
    (gitdir / "HEAD").write_text("0123456789abcdef0123456789abcdef01234567\n", encoding="utf-8")

    read = query.read_workstream(worktree)

    assert read is not None and read.record["id"] == "" and "title" not in read.record


def test_a_last_good_copy_written_on_a_detached_head_is_ignored_on_another(
    reviewed: dict[str, Any], worktree: Path
) -> None:
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None
    last_good = paths.last_good_path(worktree)
    last_good.write_text(json.dumps({**json.loads(last_good.read_text(encoding="utf-8")), "branch": ""}),
                         encoding="utf-8")
    open_pr_sh(worktree)
    (gitdir / "HEAD").write_text("0123456789abcdef0123456789abcdef01234567\n", encoding="utf-8")

    read = query.read_workstream(worktree)

    assert read is not None and read.record["id"] == "" and "title" not in read.record
