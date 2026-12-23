"""Hidden Triage List rows: stable keys, new activity, and record-only forget."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from conftest import git
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import close as close_lc
from fovea.lifecycle import hidden as hidden_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query, write
from fovea.record.schema import RecordError
from fovea.ui import hidden, view

ENV = LifecycleEnv()
NOW = "2026-12-22T10:00:00Z"


def alert(wait_id: str = "w1", cause: str = "question", request: str = "Which DB?") -> view.Alert:
    return view.Alert(wait_id=wait_id, cause=cause, request=request, since=NOW, scope="session", session_id="claude-a")


def row(**extra: Any) -> view.Row:
    base: dict[str, Any] = {
        "kind": "standalone", "glyph": "◇", "agent": "claude", "name": "work", "tags": (),
        "status": "idle", "group": 7, "host": "h1", "session_id": "claude-a",
        "status_since": NOW, "summary": "first",
    }
    base.update(extra)
    return view.Row(**base)


def hide(row_value: view.Row) -> dict[str, dict[str, Any]]:
    return {hidden.row_key(row_value): {"baseline": hidden.baseline(row_value), "hidden_at": NOW}}


def test_a_hidden_row_stays_hidden_while_its_activity_is_unchanged() -> None:
    value = row()

    assert hidden.is_hidden(value, hide(value))


def test_a_workstream_key_ignores_which_session_leads_it() -> None:
    first = row(kind="workstream", workstream_id="ws-0123456789ab", session_id="claude-a")
    second = row(kind="workstream", workstream_id="ws-0123456789ab", session_id="opencode-b")

    assert hidden.row_key(first) == hidden.row_key(second)


def test_a_new_alert_with_the_same_second_brings_a_hidden_row_back() -> None:
    value = row(alerts=(alert(),))
    store = hide(value)

    assert not hidden.is_hidden(row(alerts=(alert(), alert("w2", "permission", "Allow?")), tags=("!",)), store)


def test_new_activity_brings_a_hidden_row_back() -> None:
    value = row()
    store = hide(value)

    assert not hidden.is_hidden(row(status="working", status_since="2026-12-22T10:01:00Z"), store)
    assert not hidden.is_hidden(row(summary="second"), store)
    assert not hidden.is_hidden(row(pr=12), store)


def test_new_activity_in_a_helper_brings_its_hidden_workstream_back() -> None:
    helper = row(kind="helper", session_id="claude-h", workstream_id="ws-0123456789ab")
    value = row(kind="workstream", workstream_id="ws-0123456789ab", helpers=(helper,))
    store = hide(value)

    changed = row(
        kind="workstream", workstream_id="ws-0123456789ab",
        helpers=(row(kind="helper", session_id="claude-h", workstream_id="ws-0123456789ab", status="working"),),
    )

    assert not hidden.is_hidden(changed, store)


def test_going_stale_does_not_bring_a_hidden_row_back() -> None:
    value = row()
    store = hide(value)
    stale = row(stale=True, read_at=NOW, status="unknown", last_activity="last seen idle")

    assert hidden.is_hidden(stale, store)


def test_a_transient_unknown_probe_status_does_not_bring_a_hidden_row_back() -> None:
    idle = row(status="idle")
    unknown = row(status="unknown")

    assert hidden.is_hidden(unknown, hide(idle))
    assert hidden.is_hidden(idle, hide(unknown))
    assert not hidden.is_hidden(row(status="working"), hide(idle))


def test_the_hidden_baseline_keys_are_pinned_as_the_hidden_file_format() -> None:
    pinned = {
        "host", "kind", "name", "project", "revision", "alerts", "status", "status_since", "summary",
        "tags", "pr", "done", "ready_to_merge", "remaining", "waiting_on_teammate", "note", "helpers",
    }

    assert set(hidden.baseline(row())) == pinned


def test_visible_rows_drop_hidden_rows_and_hidden_helpers_but_judge_parents_before_filtering() -> None:
    first = row(session_id="claude-1")
    second = row(session_id="claude-2")
    helper = row(kind="helper", session_id="claude-h", workstream_id="ws-0123456789ab")
    parent = row(kind="workstream", workstream_id="ws-0123456789ab", session_id="", helpers=(helper,))
    store = hide(first)
    store[hidden.row_key(helper)] = {"baseline": hidden.baseline(helper)}
    store.update(hide(parent))

    assert [r.session_id for r in hidden.visible_rows([first, second, parent], store)] == ["claude-2"]


def test_a_hidden_helper_is_removed_from_its_visible_parent() -> None:
    helper = row(kind="helper", session_id="claude-h", workstream_id="ws-0123456789ab")
    parent = row(kind="workstream", workstream_id="ws-0123456789ab", session_id="", helpers=(helper,))
    store = hide(helper)

    [kept] = hidden.visible_rows([parent], store)

    assert kept.helpers == ()


def test_a_hidden_helper_does_not_bring_its_hidden_parent_back() -> None:
    helper = row(kind="helper", session_id="claude-h", workstream_id="ws-0123456789ab")
    parent = row(kind="workstream", workstream_id="ws-0123456789ab", session_id="", helpers=(helper,))
    store = hide(parent)
    store[hidden.row_key(helper)] = {"baseline": hidden.baseline(helper)}

    assert hidden.visible_rows([parent], store) == []


def test_hide_and_unhide_round_trip_through_the_state_root(state_root: Path) -> None:
    value = row()
    key = hidden.row_key(value)

    hidden_lc.hide(key, hidden.baseline(value), env=ENV)

    stored = query.read_hidden()
    assert list(stored) == [key] and hidden.is_hidden(value, stored)
    assert (state_root / "hidden.json").is_file()
    assert hidden_lc.unhide(key, env=ENV) is True
    assert query.read_hidden() == {}
    assert hidden_lc.unhide(key, env=ENV) is False


def test_an_unreadable_hidden_file_counts_as_nothing_hidden(state_root: Path) -> None:
    state_root.mkdir(parents=True, exist_ok=True)
    (state_root / "hidden.json").write_text("{not json", encoding="utf-8")

    assert query.read_hidden() == {}


def test_an_empty_hidden_key_is_refused() -> None:
    with pytest.raises(ValueError):
        write.set_hidden("", {"baseline": {}})


def test_forget_deletes_the_record_and_index_only_and_unlinks_sessions(
    state_root: Path, repo: Path, tmp_path: Path
) -> None:
    wt = tmp_path / "Is7-add-widget"
    git(repo, "worktree", "add", "-q", "-b", "Is7-add-widget", str(wt))
    record = workstream_lc.create(
        wt, slug="add widget", tickets=[], branch="Is7-add-widget", origin="ticket", env=ENV
    )
    lead = session_lc.start(AgentSessionFacts(tool="claude", native_id="lead", cwd=str(wt)), env=ENV).record
    session_lc.link(str(lead["id"]), str(record["id"]), "lead", reason="created", env=ENV)

    close_lc.forget_workstream(str(record["id"]), str(wt), env=ENV)

    assert query.read_workstream(wt) is None
    assert query.read_index(str(record["id"])) is None
    assert not paths.last_good_path(wt).exists()
    kept = query.read_session(str(lead["id"]))
    assert kept is not None and "workstream_id" not in kept
    assert wt.is_dir() and (wt / ".git").exists()
    assert query.read_workstream(wt) is None
    assert paths.git_dir(wt) is not None


def test_record_write_refuses_a_corrupt_hidden_file(state_root: Path) -> None:
    state_root.mkdir(parents=True, exist_ok=True)
    (state_root / "hidden.json").write_text("[]", encoding="utf-8")

    with pytest.raises(RecordError):
        write.set_hidden("h1:standalone:s", {"baseline": {}})


def test_a_returned_row_stays_visible_after_its_activity_fields_revert() -> None:
    value = row(revision="t1")
    store = hide(value)
    raised = row(
        alerts=(alert(),), tags=("!",), status="waiting", status_since="2026-12-22T10:01:00Z", revision="t2"
    )

    assert not hidden.is_hidden(raised, store)
    assert not hidden.is_hidden(row(revision="t2"), store)


def test_a_hidden_row_stays_hidden_when_a_stale_host_returns_fresh_unchanged() -> None:
    value = row()
    store = hide(value)
    stale = row(stale=True, read_at=NOW, status="unknown", last_activity="last seen idle")

    assert hidden.is_hidden(stale, store)
    assert hidden.is_hidden(value, store)


def test_a_hidden_helper_stays_hidden_when_unlink_makes_it_standalone() -> None:
    helper = row(kind="helper", session_id="claude-h", workstream_id="ws-0123456789ab", revision="t1")
    store = hide(helper)
    standalone = row(kind="standalone", session_id="claude-h", revision="t2")

    assert hidden.row_key(helper) == hidden.row_key(standalone)
    assert hidden.is_hidden(standalone, store)


def test_a_different_branch_worktree_at_the_same_path_is_not_hidden() -> None:
    first = row(kind="worktree", name="one", project="acme/a", path="/w/x", status="none")
    store = hide(first)
    second = row(kind="worktree", name="two", project="acme/a", path="/w/x", status="none")

    assert not hidden.is_hidden(second, store)


def test_clear_if_leaves_a_newer_hide_alone(state_root: Path) -> None:
    value = row()
    key = hidden.row_key(value)
    hidden_lc.hide(key, hidden.baseline(value), env=ENV)
    old = query.read_hidden()[key]
    newer = hidden.baseline(row(summary="second"))
    hidden_lc.hide(key, newer, env=ENV)

    assert hidden_lc.clear_if(key, old, env=ENV) is False
    assert query.read_hidden()[key]["baseline"] == newer
    assert hidden_lc.clear_if(key, query.read_hidden()[key], env=ENV) is True
    assert query.read_hidden() == {}


def test_baseline_records_the_owning_host_for_local_pruning() -> None:
    value = row(host="h1")

    assert hidden.owner_host({"baseline": hidden.baseline(value)}) == "h1"
    assert hidden.owner_host({}) == ""
