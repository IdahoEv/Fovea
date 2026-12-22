"""`fovea show`: the fixed detail layout, one snapshot per entry kind.

Set FOVEA_UPDATE_GOLDEN=1 to rewrite the expected renders after an intended change, then review the diff."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from conftest import git
from fovea import cli
from fovea.adapters.worktree import git as git_adapter
from fovea.commands import targets
from fovea.contracts import AgentSessionFacts, TreeState
from fovea.lifecycle import pr as pr_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import store
from fovea.record.query import WorkstreamEntry
from fovea.settings.layers import SettingsContext
from fovea.ui import detail, triage

FIXTURES = Path(__file__).parent / "fixtures"
NOW = "2026-12-11T12:00:00Z"
HOST = "4f1c2a9e"
ENV = LifecycleEnv()


def load(name: str) -> Any:
    return json.loads((FIXTURES / "triage" / name).read_text(encoding="utf-8"))


def assert_golden(name: str, text: str) -> None:
    path = FIXTURES / "detail" / name
    if os.environ.get("FOVEA_UPDATE_GOLDEN"):
        path.parent.mkdir(exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
    assert text + "\n" == path.read_text(encoding="utf-8")


def resume(tool: str, native_id: str) -> str:
    return f"{tool} --resume {native_id}"


def workstream_text(ws_id: str, *, status: str = "ok", reason: str = "", record: dict[str, Any] | None = None) -> str:
    host, running = triage.host_state(load("local.json"))
    entry = next(w for w in host.workstreams if w.id == ws_id)
    if status != "ok":
        entry = WorkstreamEntry(entry.id, entry.path, status, record or entry.record, reason)
    linked = [s for s in host.sessions if s.get("workstream_id") == ws_id]
    found = detail.workstream_detail(
        entry, linked, running, None, NOW, resume, load("local-prs.json").get(ws_id),
        tree=TreeState(branch="Is21", changed=2, untracked=1, ahead=2, behind=1, compared_with="PR head abc1234"),
        project="acme/widget", host=HOST,
    )
    return detail.render_workstream_detail(found)


def session_text(session_id: str) -> str:
    host, running = triage.host_state(load("local.json"))
    session = next(s for s in host.sessions if s["id"] == session_id)
    found = detail.session_detail(session, running.get(session_id, "unknown"), NOW, resume, host=HOST)
    return detail.render_session_detail(found)


def test_workstream_with_reviews_and_pr() -> None:
    assert_golden("workstream.txt", workstream_text("ws-aaaaaaaaaaa1"))


def test_workstream_with_a_helper_alert() -> None:
    assert_golden("workstream-helpers.txt", workstream_text("ws-aaaaaaaaaaa2"))


def test_helper() -> None:
    assert_golden("helper.txt", session_text("claude-login-helper"))


def test_standalone() -> None:
    text = session_text("claude-governor")
    assert "  state: " in text
    assert_golden("standalone.txt", text)


def test_worktree() -> None:
    found = detail.worktree_detail(
        {"path": "/work/spike", "branch": "spike", "project": "acme/widget"}, [], {}, NOW, resume,
        tree=TreeState(branch="spike"), host=HOST,
    )
    assert_golden("worktree.txt", detail.render_worktree_detail(found))


@pytest.mark.parametrize(
    ("status", "reason"), [("unreadable", "record id does not match the index entry"), ("gone", "worktree is missing")]
)
def test_a_record_that_cannot_be_read_is_unknown_not_finished(status: str, reason: str) -> None:
    done = {"stage": "done", "title": "Someone else's work", "prs": [{"number": 9, "state": "merged"}]}
    text = workstream_text("ws-aaaaaaaaaaa1", status=status, reason=reason, record=done)
    assert "status: unknown (" in text and reason in text
    assert "DONE" not in text and "PR #9" not in text and "Someone else" not in text


@pytest.mark.parametrize(
    ("tree", "expected"),
    [
        (TreeState(compared_with="origin/x"), "≡ (clean; in sync with origin/x)"),
        (TreeState(), "clean; nothing to compare with"),
        (TreeState(changed=1, ahead=2, compared_with="origin/x"), "*↑2 (1 changed; ahead 2, behind 0 of origin/x)"),
        (TreeState(readable=False), "git NA"),
    ],
)
def test_tree_summary(tree: TreeState, expected: str) -> None:
    from dataclasses import asdict

    assert detail.tree_summary(asdict(tree)) == expected


def commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-qm", name)
    return git_adapter.head_sha(repo)


def test_tree_state_counts_changes_and_compares_with_the_pr_head(repo: Path, tmp_path: Path) -> None:
    git(repo, "checkout", "-qb", "feature")
    pr_head = commit(repo, "one")
    git(repo, "branch", "-q", "--set-upstream-to=main")
    commit(repo, "two")
    (repo / "one").write_text("edited", encoding="utf-8")
    (repo / "new").write_text("new", encoding="utf-8")

    against_pr = git_adapter.tree_state(repo, pr_head)
    assert against_pr == TreeState(
        branch="feature", changed=1, untracked=1, ahead=1, compared_with=f"PR head {pr_head[:7]}"
    )
    against_upstream = git_adapter.tree_state(repo, "0" * 40)
    assert against_upstream is not None and (against_upstream.ahead, against_upstream.compared_with) == (2, "main")
    assert git_adapter.tree_state(tmp_path) is None


def run_cli(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    rc = cli.main(list(args))
    out = capsys.readouterr()
    return rc, out.out + out.err


@pytest.fixture
def unrecorded(state_root: Path, repo: Path, tmp_path: Path) -> Path:
    """A worktree with no record, in a project known through another workstream."""
    recorded = tmp_path / "Is7-widget"
    git(repo, "worktree", "add", "-q", "-b", recorded.name, str(recorded))
    workstream_lc.create(recorded, slug="widget", tickets=[], branch=recorded.name, origin="ticket", env=ENV)
    spike = tmp_path / "spike"
    git(repo, "worktree", "add", "-q", "-b", "spike", str(spike))
    return spike


@pytest.mark.parametrize("by", ["branch", "dir"])
def test_show_an_unrecorded_worktree(unrecorded: Path, by: str, capsys: pytest.CaptureFixture[str]) -> None:
    (unrecorded / "scratch").write_text("x", encoding="utf-8")
    args = ["spike"] if by == "branch" else ["--dir", str(unrecorded)]
    rc, out = run_cli(capsys, "show", *args)
    assert rc == 0, out
    assert "○ spike" in out and "no workstream record" in out and "1 untracked" in out


def test_show_an_unrecorded_worktree_from_inside_an_agent_session(
    unrecorded: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    rc, out = run_cli(capsys, "show", "--dir", str(unrecorded))
    assert rc == 0, out
    assert "○ spike" in out and "no workstream record" in out


def test_show_does_not_compare_with_a_head_only_the_record_has(
    state_root: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wt = tmp_path / "Is7-widget"
    git(repo, "worktree", "add", "-q", "-b", wt.name, str(wt))
    git(wt, "branch", "-q", "--set-upstream-to=main")
    ws = workstream_lc.create(wt, slug="widget", tickets=[], branch=wt.name, origin="ticket", env=ENV)
    pr_lc.record_pr(wt, number=9, state="merged", head=commit(wt, "opened"), env=ENV)
    commit(wt, "review-fix")
    rc, out = run_cli(capsys, "show", ws["id"])
    assert rc == 0, out
    assert "PR head" not in out and "ahead 2, behind 0 of main" in out


def test_show_a_corrupt_session_record_as_unknown(state_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (state_root / "sessions").mkdir(parents=True, exist_ok=True)
    (state_root / "sessions" / "claude-broken.json").write_text("{", encoding="utf-8")
    rc, out = run_cli(capsys, "show", "claude-broken")
    assert rc == 0 and "status: unknown (record unreadable" in out
    rc, out = run_cli(capsys, "show", "claude-broken", "--json")
    assert rc == 0 and json.loads(out)["memory"] == "NA"


def test_show_does_not_read_a_session_path_outside_the_store(state_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run_cli(capsys, "show", "claude-../../etc/passwd")
    assert rc == 1 and "found" in out


def test_show_a_linked_session_names_its_workstream(
    state_root: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wt = tmp_path / "Is7-widget"
    git(repo, "worktree", "add", "-q", "-b", wt.name, str(wt))
    ws = workstream_lc.create(wt, slug="widget", tickets=[], branch=wt.name, origin="ticket", env=ENV)
    session_lc.prepare_launch(wt, tool="claude", workstream_id=ws["id"], role="lead", purpose="implement", env=ENV)
    sid = session_lc.start_from_pending(AgentSessionFacts(tool="claude", native_id="c-1", cwd=str(wt)), env=ENV).record["id"]
    rc, out = run_cli(capsys, "show", sid)
    assert rc == 0, out
    assert f"workstream: {ws['id']} (widget)" in out and "resume: claude --resume c-1" in out and "tree: " in out


def test_tree_state_prefers_an_upstream_pushed_past_the_cached_pr_head(repo: Path) -> None:
    git(repo, "checkout", "-qb", "feature")
    pr_head = commit(repo, "one")
    commit(repo, "two")
    git(repo, "update-ref", "refs/remotes/origin/feature", "HEAD")
    git(repo, "branch", "-q", "--set-upstream-to=origin/feature")

    state = git_adapter.tree_state(repo, pr_head)
    assert state is not None and (state.ahead, state.behind, state.compared_with) == (0, 0, "origin/feature")


def test_tree_state_prefers_an_upstream_rewritten_after_the_cached_pr_head(repo: Path) -> None:
    git(repo, "checkout", "-qb", "feature")
    pr_head = commit(repo, "one")
    git(repo, "commit", "-q", "--amend", "-m", "rewritten")
    git(repo, "update-ref", "refs/remotes/origin/feature", "HEAD")
    git(repo, "branch", "-q", "--set-upstream-to=origin/feature")

    state = git_adapter.tree_state(repo, pr_head)
    assert state is not None and (state.ahead, state.behind, state.compared_with) == (0, 0, "origin/feature")


def test_tree_state_keeps_the_pr_head_when_the_upstream_is_another_branch(repo: Path) -> None:
    git(repo, "checkout", "-qb", "feature")
    pr_head = commit(repo, "one")
    commit(repo, "two")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(repo, "branch", "-q", "--set-upstream-to=origin/main")

    state = git_adapter.tree_state(repo, pr_head)
    assert state is not None and (state.ahead, state.compared_with) == (1, f"PR head {pr_head[:7]}")


def test_show_a_session_outside_the_worktree_ignores_the_pr_head(
    state_root: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wt, ws_id, _ = pr_workstream(repo, tmp_path, "open")
    session_lc.prepare_launch(wt, tool="claude", workstream_id=ws_id, role="helper", purpose="implement", env=ENV)
    facts = AgentSessionFacts(tool="claude", native_id="c-2", cwd=str(wt))
    record = session_lc.start_from_pending(facts, env=ENV).record
    (state_root / "sessions" / f"{record['id']}.json").write_text(json.dumps({**record, "cwd": str(repo)}), encoding="utf-8")
    rc, out = run_cli(capsys, "show", record["id"])
    assert rc == 0, out
    assert "PR head" not in out.split("  workstream: ")[0]


def pr_workstream(repo: Path, tmp_path: Path, state: str) -> tuple[Path, str, str]:
    """A workstream with one PR, whose cached GitHub head is one commit behind the checkout."""
    git(repo, "remote", "set-url", "origin", "https://github.com/acme/widget.git")
    wt = tmp_path / "Is7-widget"
    git(repo, "worktree", "add", "-q", "-b", wt.name, str(wt))
    ws = workstream_lc.create(wt, slug="widget", tickets=[], branch=wt.name, origin="ticket", env=ENV)
    head = commit(wt, "opened")
    pr_lc.record_pr(wt, number=9, state=state, merged_at="2099-01-01T00:00:00Z" if state == "merged" else "", env=ENV)
    store.write_cache_pr("acme", "widget", 9, {"number": 9, "read_at": NOW, "pr": {"state": state, "head": head}})
    commit(wt, "review-fix")
    return wt, str(ws["id"]), head


@pytest.mark.parametrize("state", ["open", "merged"])
def test_show_compares_with_the_cached_pr_head(
    state: str, state_root: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, ws_id, head = pr_workstream(repo, tmp_path, state)
    rc, out = run_cli(capsys, "show", ws_id)
    assert rc == 0, out
    assert f"ahead 1, behind 0 of PR head {head[:7]}" in out and "github: " in out


def test_show_a_linked_session_includes_its_workstream_detail(
    state_root: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wt, ws_id, head = pr_workstream(repo, tmp_path, "open")
    session_lc.prepare_launch(wt, tool="claude", workstream_id=ws_id, role="lead", purpose="implement", env=ENV)
    facts = AgentSessionFacts(tool="claude", native_id="c-1", cwd=str(wt))
    sid = session_lc.start_from_pending(facts, env=ENV).record["id"]
    rc, out = run_cli(capsys, "show", sid)
    assert rc == 0, out
    assert out.count(f"ahead 1, behind 0 of PR head {head[:7]}") >= 2
    assert "PR #9: open" in out and f"session {sid}  (lead, open): shown above" in out
    assert out.count("resume: claude --resume c-1") == 1


def test_an_unreadable_record_supplies_no_alerts() -> None:
    alert = {"cause": "question", "request": "which?", "since": NOW}
    entry = WorkstreamEntry("ws-000000000001", "/x", "unreadable", {"attention": [alert]}, "record id does not match")
    found = detail.workstream_detail(entry, [], {}, None, NOW, resume)
    assert found["open_alerts"] == [] and "!" not in found["tags"]


def test_show_does_not_find_an_unreadable_record_by_its_ticket_or_key() -> None:
    record = {"slug": "widget", "tickets": [{"provider": "github", "id": "9"}]}
    entry = WorkstreamEntry("ws-000000000001", "/x", "unreadable", record, "record id does not match")
    assert not targets._ticket_matches(entry, "Is9")
    assert not targets._key_matches(entry, "Is9", SettingsContext(layers=()))


def test_tree_state_keeps_a_pr_head_the_upstream_has_not_reached(repo: Path) -> None:
    git(repo, "checkout", "-qb", "feature")
    commit(repo, "one")
    git(repo, "update-ref", "refs/remotes/origin/feature", "HEAD")
    git(repo, "branch", "-q", "--set-upstream-to=origin/feature")
    pr_head = commit(repo, "two")

    state = git_adapter.tree_state(repo, pr_head)
    assert state is not None and (state.ahead, state.compared_with) == (0, f"PR head {pr_head[:7]}")


def test_workstream_group_is_shown() -> None:
    entry = WorkstreamEntry("ws-000000000001", "/x", "ok", {"slug": "widget", "group": "auth-rework"})
    found = detail.workstream_detail(entry, [], {}, None, NOW, resume)
    assert found["group"] == "auth-rework" and "group: auth-rework" in detail.render_workstream_detail(found)


@pytest.mark.parametrize("ident", ["sc74618", "sc-74618", "74618"])
def test_shortcut_ticket_ids_match_with_or_without_the_dash(ident: str) -> None:
    record = {"slug": "widget", "tickets": [{"provider": "shortcut", "id": "74618"}]}
    entry = WorkstreamEntry("ws-000000000001", "/x", "ok", record, "")
    assert targets._ticket_matches(entry, ident)
