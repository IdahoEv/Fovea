"""`fovea drop`: one summary, one confirmation, saved records, and honest partial failure (UI design, Drop)."""

from __future__ import annotations

import io
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from conftest import git
from fovea import cli
from fovea.adapters.worktree import git as git_adapter
from fovea.contracts import AgentSessionFacts, PrFacts
from fovea.lifecycle import attention
from fovea.lifecycle import park as park_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query, store

ENV = LifecycleEnv()
BRANCH = "Is7-add-widget"


REAL_REMOTE_BRANCH_PRESENT = git_adapter.remote_branch_present


class Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


class World:
    """What GitHub, the remote and the agents say; `calls` records what drop did to them."""

    def __init__(self) -> None:
        self.pr: PrFacts | None = None
        self.states: dict[str, str] = {}
        self.calls: list[tuple[str, Any]] = []
        self.stop_fails: set[str] = set()
        self.remote_branch_exists = True


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    w = World()
    monkeypatch.setattr("fovea.adapters.forge.github.find_pr", lambda repo, branch, **_: w.pr)

    def close_pr(repo: str, number: int, **_: Any) -> None:
        w.calls.append(("close_pr", number))

    monkeypatch.setattr("fovea.adapters.forge.github.close_pr", close_pr)
    monkeypatch.setattr(
        git_adapter,
        "remote_branch_present",
        lambda cwd, branch, remote="origin": w.remote_branch_exists,
    )

    def delete_remote(cwd: Any, branch: str, remote: str = "origin") -> str:
        w.calls.append(("delete_remote_branch", branch))
        return ""

    monkeypatch.setattr(git_adapter, "delete_remote_branch", delete_remote)
    monkeypatch.setattr(
        "fovea.commands.runtime.running_check",
        lambda caller="": lambda rec: w.states.get(str(rec["id"]), "not_running"),
    )

    def stop(record: dict[str, Any], *, caller_id: str = "", **_: Any) -> int:
        sid = str(record["id"])
        w.calls.append(("stop", sid))
        if sid in w.stop_fails:
            return 3
        w.states[sid] = "not_running"
        return 0

    monkeypatch.setattr("fovea.commands.drop.ensure_stopped", stop)
    return w


@pytest.fixture
def ws(state_root: Path, repo: Path, tmp_path: Path) -> dict[str, Any]:
    wt = tmp_path / BRANCH
    git(repo, "worktree", "add", "-q", "-b", BRANCH, str(wt))
    return workstream_lc.create(
        wt,
        slug="add widget",
        tickets=[{"provider": "github", "id": "7", "title": "Add widget"}],
        branch=BRANCH,
        origin="ticket",
        env=ENV,
    )


def wt_of(ws: dict[str, Any]) -> Path:
    entry = query.read_index(ws["id"])
    assert entry is not None
    return Path(entry["path"])


def start_session(wt: Path, native: str, **declaration: str) -> str:
    session_lc.start(
        AgentSessionFacts(tool="claude", native_id=native, cwd=str(wt)),
        env=ENV,
        declaration=declaration or None,
    )
    return f"claude-{native}"


def answer(monkeypatch: pytest.MonkeyPatch, *replies: str) -> None:
    monkeypatch.setattr("sys.stdin", Tty("".join(f"{r}\n" for r in replies)))


def drop(ws: dict[str, Any], *extra: str) -> int:
    return cli.main(["drop", ws["id"], *extra])


def digest_in(out: str) -> str:
    found = re.search(r"--confirm ([0-9a-f]{12})", out)
    assert found, out
    return found.group(1)


def test_confirming_the_one_summary_removes_worktree_branches_and_records(
    ws: dict[str, Any],
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    repo: Path,
) -> None:
    wt = wt_of(ws)
    world.pr = PrFacts(number=35, state="open")
    paths.worktree_state_dir(wt).mkdir(parents=True, exist_ok=True)
    (paths.worktree_state_dir(wt) / "review-report.json").write_text("{}", encoding="utf-8")
    answer(monkeypatch, "y")

    assert drop(ws) == 0

    out = capsys.readouterr().out
    assert "Drop workstream" in out and "closes PR #35 without merging" in out
    assert out.rstrip().endswith(f"dropped: {ws['id']}")
    assert not wt.exists()
    assert not paths.worktree_state_dir(wt).exists()
    assert BRANCH not in git(repo, "branch", "--list", BRANCH)
    assert query.read_index(ws["id"]) is None
    assert ("close_pr", 35) in world.calls and ("delete_remote_branch", BRANCH) in world.calls
    assert not paths.drop_copy_path(ws["id"]).exists()


def test_the_summary_lists_files_unpushed_commits_and_every_session_in_the_folder(
    ws: dict[str, Any],
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = wt_of(ws)
    (wt / "notes.txt").write_text("keep me\n", encoding="utf-8")
    (wt / "README.md").write_text("changed\n", encoding="utf-8")
    git(wt, "commit", "-q", "-am", "work in progress")
    linked = start_session(wt, "lead1", workstream_id=ws["id"], role="lead")
    stray = start_session(wt, "stray1")
    world.states = {linked: "running", stray: "unknown"}
    answer(monkeypatch, "n")

    assert drop(ws) == 3

    out = capsys.readouterr().out
    assert "notes.txt" in out and "work in progress" in out
    assert f"{linked}: RUNNING" in out and f"{stray}: possibly running (can't tell)" in out
    assert "not dropped" in out
    assert wt.exists() and query.read_index(ws["id"]) is not None
    assert world.calls == []


def test_running_sessions_are_stopped_and_all_folder_records_destroyed(
    ws: dict[str, Any],
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = wt_of(ws)
    linked = start_session(wt, "lead1", workstream_id=ws["id"], role="lead")
    stray = start_session(wt, "stray1")
    world.states = {linked: "running", stray: "unknown"}
    attention.raise_session(linked, cause="question", request="Proceed?", env=ENV)
    answer(monkeypatch, "y")

    assert drop(ws) == 0

    assert [c for c in world.calls if c[0] == "stop"] == [("stop", linked), ("stop", stray)]
    assert query.read_session(linked) is None and query.read_session(stray) is None
    assert not wt.exists()


def test_an_unattended_caller_is_refused_and_nothing_changes(
    ws: dict[str, Any],
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = wt_of(ws)
    sid = start_session(wt, "lead1", workstream_id=ws["id"], role="lead")
    world.states = {sid: "running"}
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    assert drop(ws) == 3
    first = capsys.readouterr().out
    assert "refused: nothing changed" in first

    answer(monkeypatch, "y")
    assert drop(ws, "--unattended", "--confirm", digest_in(first)) == 3
    assert "refused" in capsys.readouterr().out

    assert (
        wt.exists()
        and query.read_index(ws["id"]) is not None
        and query.read_session(sid) is not None
    )
    assert world.calls == [] and not paths.drop_copy_path(ws["id"]).exists()


def test_a_relayed_approval_drops_only_the_summary_it_approved(
    ws: dict[str, Any],
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = wt_of(ws)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert drop(ws) == 3
    approved = digest_in(capsys.readouterr().out)

    (wt / "late.txt").write_text("new\n", encoding="utf-8")
    assert drop(ws, "--confirm", approved) == 3
    out = capsys.readouterr().out
    assert "late.txt" in out and "replaces the one you approved" in out
    assert wt.exists()

    assert drop(ws, "--confirm", digest_in(out)) == 0
    assert not wt.exists()


def test_facts_that_change_while_you_decide_bring_a_new_summary_and_a_new_question(
    ws: dict[str, Any],
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = wt_of(ws)

    class Replies(Tty):
        def readline(self, *a: Any) -> str:
            if not hasattr(self, "asked"):
                self.asked = True
                (wt / "surprise.txt").write_text("x\n", encoding="utf-8")
                return "y\n"
            return "y\n"

    monkeypatch.setattr("sys.stdin", Replies())

    assert drop(ws) == 0

    out = capsys.readouterr().out
    assert out.count("Drop workstream") == 2
    assert (
        "changed while you were deciding" in out and "surprise.txt" in out.split("changed while")[1]
    )


def test_a_failed_worktree_removal_reports_what_is_left_and_keeps_the_entry(
    ws: dict[str, Any],
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = wt_of(ws)
    linked = start_session(wt, "lead1", workstream_id=ws["id"], role="lead")
    answer(monkeypatch, "y")

    def refuse(cwd: Any, path: Any, *, force: bool = False) -> None:
        raise git_adapter.GitError("git worktree remove failed: locked")

    monkeypatch.setattr(git_adapter, "remove_worktree", refuse)

    assert drop(ws) == 4

    captured = capsys.readouterr()
    assert "dropped:" not in captured.out
    assert "could not remove the worktree: git worktree remove failed: locked" in captured.err
    assert f"worktree {wt}" in captured.err and "stays listed" in captured.err
    assert query.read_index(ws["id"]) is not None and paths.workstream_path(wt).is_file()
    assert query.read_session(linked) is None
    saved = paths.drop_copy_path(ws["id"])
    assert saved.is_file() and ws["id"] in saved.read_text(encoding="utf-8")


def test_a_retry_finishes_a_drop_whose_worktree_is_already_gone(
    ws: dict[str, Any],
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    repo: Path,
) -> None:
    wt = wt_of(ws)
    answer(monkeypatch, "y")
    real = git_adapter.delete_local_branch
    monkeypatch.setattr(
        git_adapter, "delete_local_branch", lambda cwd, branch: "branch is checked out elsewhere"
    )

    assert drop(ws) == 4
    capsys.readouterr()
    assert not wt.exists() and query.read_index(ws["id"]) is not None

    monkeypatch.setattr(git_adapter, "delete_local_branch", real)
    answer(monkeypatch, "y")
    assert drop(ws) == 0

    out = capsys.readouterr().out
    assert "resuming an earlier drop" in out
    assert query.read_index(ws["id"]) is None and not paths.drop_copy_path(ws["id"]).exists()
    assert BRANCH not in git(repo, "branch", "--list", BRANCH)


def test_a_retry_summary_lists_the_branch_commits_that_are_still_unpushed(
    ws: dict[str, Any],
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = wt_of(ws)
    (wt / "extra.txt").write_text("x", encoding="utf-8")
    git(wt, "add", "extra.txt")
    git(wt, "commit", "-m", "unpushed work")
    answer(monkeypatch, "y")
    monkeypatch.setattr(
        git_adapter, "delete_local_branch", lambda cwd, branch: "branch is checked out elsewhere"
    )

    assert drop(ws) == 4
    capsys.readouterr()

    answer(monkeypatch, "n")
    drop(ws)

    out = capsys.readouterr().out
    assert (
        "resuming an earlier drop" in out and "unpushed commits (" in out and "unpushed work" in out
    )


def test_an_unreadable_record_is_reported_and_only_identified_things_are_removed(
    ws: dict[str, Any],
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = wt_of(ws)
    paths.workstream_path(wt).write_text("{not json", encoding="utf-8")
    answer(monkeypatch, "y")

    assert drop(ws) == 0

    out = capsys.readouterr().out
    assert "could not verify: workstream record unreadable" in out
    assert not wt.exists() and query.read_index(ws["id"]) is None


def test_another_hosts_workstream_gets_the_command_to_run_there(
    state_root: Path, world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    record = {
        "id": "ws-0123456789ab",
        "slug": "far",
        "tickets": [],
        "branch": "far",
        "prs": [],
        "stage": "wip",
    }
    store.write_cache_host(
        "otherhost-1",
        {
            "schema_version": 0,
            "host_id": "otherhost-1", "machine": "tower",
            "workstreams": [
                {
                    "id": record["id"],
                    "path": "/elsewhere/far",
                    "status": "ok",
                    "reason": "",
                    "record": record,
                }
            ],
            "sessions": [],
            "running_checks": [],
        },
        root=state_root,
    )

    assert cli.main(["drop", record["id"]]) == 3

    out = capsys.readouterr().out
    assert f"fovea drop {record['id']}" in out and "belongs to host tower" in out
    assert world.calls == []


def test_a_session_outside_a_workstream_is_stopped_and_dismissed_and_its_folder_stays(
    ws: dict[str, Any],
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = wt_of(ws)
    stray = start_session(wt, "stray1")
    world.states = {stray: "running"}
    answer(monkeypatch, "y")

    assert cli.main(["drop", stray]) == 0

    assert ("stop", stray) in world.calls and query.read_session(stray) is None
    assert wt.exists() and query.read_index(ws["id"]) is not None


def test_a_lead_session_points_at_its_workstream(
    ws: dict[str, Any], world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    lead = start_session(wt_of(ws), "lead1", workstream_id=ws["id"], role="lead")

    assert cli.main(["drop", lead]) == 3

    assert ws["id"] in capsys.readouterr().err and query.read_session(lead) is not None


def test_the_calling_session_inside_the_folder_blocks_the_drop(
    ws: dict[str, Any], world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    caller = start_session(wt_of(ws), "me1", workstream_id=ws["id"], role="lead")

    assert drop(ws, "--session", caller) == 3

    assert "run the drop from outside" in capsys.readouterr().err
    assert wt_of(ws).exists()


def test_a_worktree_with_no_record_is_dropped_by_branch(
    state_root: Path,
    repo: Path,
    tmp_path: Path,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = tmp_path / "loose"
    git(repo, "worktree", "add", "-q", "-b", "loose", str(wt))
    answer(monkeypatch, "y")

    assert cli.main(["drop", "loose", "--dir", str(repo)]) == 0

    assert "Drop worktree" in capsys.readouterr().out
    assert not wt.exists() and "loose" not in git(repo, "branch", "--list", "loose")


def test_an_indexed_workstream_dropped_by_its_branch_is_closed_like_one_dropped_by_id(
    ws: dict[str, Any], world: World, monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    wt = wt_of(ws)
    answer(monkeypatch, "y")

    assert cli.main(["drop", BRANCH, "--dir", str(repo)]) == 0

    assert not wt.exists()
    assert query.read_index(ws["id"]) is None


def test_the_main_checkout_is_never_dropped(
    state_root: Path, repo: Path, world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["drop", "main", "--dir", str(repo)]) == 1
    assert repo.exists()


def test_a_repo_with_no_remote_has_no_remote_branch_to_delete(repo: Path) -> None:
    git(repo, "remote", "remove", "origin")
    assert not REAL_REMOTE_BRANCH_PRESENT(repo, "main")


def test_a_save_failure_stops_before_anything_is_deleted(
    ws: dict[str, Any],
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = wt_of(ws)
    answer(monkeypatch, "y")

    def broken(*_: Any, **__: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("fovea.lifecycle.drop.save", broken)

    assert drop(ws) == 4

    assert "could not save the records: disk full" in capsys.readouterr().err
    assert wt.is_dir() and query.read_index(ws["id"]) is not None


def test_a_failed_worktree_drop_does_not_promise_a_retry(
    state_root: Path,
    repo: Path,
    tmp_path: Path,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = tmp_path / "loose"
    git(repo, "worktree", "add", "-q", "-b", "loose", str(wt))
    answer(monkeypatch, "y")
    monkeypatch.setattr(
        git_adapter, "delete_local_branch", lambda cwd, branch: "branch is checked out"
    )

    assert cli.main(["drop", "loose", "--dir", str(repo)]) == 4

    err = capsys.readouterr().err
    assert (
        "could not delete the local branch" in err
        and "stays listed" not in err
        and "again" not in err
    )


def test_a_save_failure_on_a_loose_worktree_leaves_it_safe_to_rerun(
    state_root: Path,
    repo: Path,
    tmp_path: Path,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wt = tmp_path / "loose"
    git(repo, "worktree", "add", "-q", "-b", "loose", str(wt))
    answer(monkeypatch, "y")

    def broken(*_: Any, **__: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("fovea.lifecycle.drop.save", broken)

    assert cli.main(["drop", "loose", "--dir", str(repo)]) == 4

    assert wt.is_dir() and "by hand" not in capsys.readouterr().err


def test_a_pr_close_timeout_is_a_partial_failure_not_a_crash(
    ws: dict[str, Any],
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world.pr = PrFacts(number=35, state="open")
    answer(monkeypatch, "y")

    def hang(repo: str, number: int, **_: Any) -> None:
        raise subprocess.TimeoutExpired(["gh", "pr", "close"], 60)

    monkeypatch.setattr("fovea.adapters.forge.github.close_pr", hang)

    assert drop(ws) == 4

    err = capsys.readouterr().err
    assert "could not close the PR" in err and "stays listed" in err
    assert query.read_index(ws["id"]) is not None and paths.drop_copy_path(ws["id"]).is_file()


def test_the_live_worktree_branch_wins_over_a_stale_recorded_one(
    ws: dict[str, Any],
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    repo: Path,
) -> None:
    wt = wt_of(ws)
    git(wt, "branch", "-m", "Is7-renamed")
    answer(monkeypatch, "y")

    assert drop(ws) == 0

    assert "branch: Is7-renamed" in capsys.readouterr().out
    assert "Is7-renamed" not in git(repo, "branch", "--list", "Is7-renamed")


def test_a_failed_cleanup_of_the_saved_copy_does_not_undo_a_finished_drop(
    ws: dict[str, Any],
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answer(monkeypatch, "y")

    def broken(key: str, env: Any) -> None:
        raise OSError("read-only")

    monkeypatch.setattr("fovea.lifecycle.drop.discard", broken)

    assert drop(ws) == 0

    captured = capsys.readouterr()
    assert (
        f"dropped: {ws['id']}" in captured.out and "could not remove the saved copy" in captured.err
    )
    assert query.read_index(ws["id"]) is None


def test_a_parked_workstream_drops(
    ws: dict[str, Any], world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wt = wt_of(ws)
    park_lc.park(wt, env=ENV)
    answer(monkeypatch, "y")
    assert drop(ws) == 0, capsys.readouterr().out
    assert not wt.exists()
