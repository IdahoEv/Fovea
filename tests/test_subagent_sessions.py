"""A subagent's child session joins its parent's workstream, so finish can clean it up."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import git
from fovea.adapters.agent import opencode
from fovea.adapters.exec import CommandResult
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query

ENV = LifecycleEnv()


class Probe:
    tool = "opencode"

    def __init__(self, caller: str, parents: dict[str, str | None]) -> None:
        self.caller, self.parents = caller, parents

    def env_native_id(self) -> str:
        return self.caller

    def headless_run(self) -> bool:
        return False

    def listed_native_ids(self, cwd: str) -> list[str] | None:
        return []

    def running_state(self, record: dict[str, object], caller_native_id: str = "") -> str:
        return "unknown"

    def parent_native_id(self, native_id: str) -> str | None:
        return self.parents.get(native_id, "")


@pytest.fixture
def ws(state_root: Path, repo: Path, tmp_path: Path) -> Path:
    wt = tmp_path / "Is7-add-widget"
    git(repo, "worktree", "add", "-q", "-b", "Is7-add-widget", str(wt))
    workstream_lc.create(wt, slug="add-widget", tickets=[], branch="Is7-add-widget", origin="ticket", env=ENV)
    return wt


def start(ws: Path, native_id: str, *, linked: bool) -> str:
    record = query.read_workstream(ws)
    assert record is not None
    declaration = {"workstream_id": record.record["id"], "role": "lead"} if linked else None
    session_lc.start(AgentSessionFacts("opencode", native_id, cwd=str(ws)), env=ENV, declaration=declaration)
    return str(record.record["id"])


def calling(ws: Path, native_id: str, parents: dict[str, str | None]) -> dict[str, object]:
    return session_lc.resolve_calling(cwd=str(ws), probe=Probe(native_id, parents), env=ENV).record


def test_a_child_session_joins_its_parents_workstream_as_a_helper(ws: Path) -> None:
    ws_id = start(ws, "ses_lead", linked=True)

    child = calling(ws, "ses_child", {"ses_child": "ses_lead"})

    assert (child["workstream_id"], child["role"], child["parent_id"]) == (ws_id, "helper", "opencode-ses_lead")


def test_a_grandchild_joins_through_a_parent_that_never_ran_fovea(ws: Path) -> None:
    ws_id = start(ws, "ses_lead", linked=True)

    child = calling(ws, "ses_deep", {"ses_deep": "ses_middle", "ses_middle": "ses_lead"})

    assert (child["workstream_id"], child["parent_id"]) == (ws_id, "opencode-ses_middle")


def test_a_child_of_an_unlinked_session_stays_unlinked_and_leaves_a_pending_launch(ws: Path) -> None:
    start(ws, "ses_talk", linked=False)
    session_lc.prepare_launch(ws, tool="opencode", workstream_id="ws-0123456789ab", env=ENV)

    child = calling(ws, "ses_child", {"ses_child": "ses_talk"})

    assert "workstream_id" not in child and child["parent_id"] == "opencode-ses_talk"
    assert calling(ws, "ses_launched", {})["workstream_id"] == "ws-0123456789ab"


def test_a_failed_parent_lookup_keeps_the_pending_launch_for_the_next_session(ws: Path) -> None:
    start(ws, "ses_talk", linked=False)
    session_lc.prepare_launch(ws, tool="opencode", workstream_id="ws-0123456789ab", role="lead", env=ENV)

    child = calling(ws, "ses_child", {"ses_child": None})

    assert "workstream_id" not in child and child.get("parent_unresolved") is True
    launched = calling(ws, "ses_launched", {})
    assert (launched["workstream_id"], launched["role"]) == ("ws-0123456789ab", "lead")


def test_parent_discovery_retries_after_a_failed_lookup(ws: Path) -> None:
    ws_id = start(ws, "ses_lead", linked=True)
    failed = calling(ws, "ses_child", {"ses_child": None})
    assert "workstream_id" not in failed and failed.get("parent_unresolved") is True

    child = calling(ws, "ses_child", {"ses_child": "ses_lead"})

    assert (child["workstream_id"], child["role"], child["parent_id"]) == (ws_id, "helper", "opencode-ses_lead")
    assert "parent_unresolved" not in child


def test_a_confirmed_top_level_session_clears_its_unresolved_marker(ws: Path) -> None:
    calling(ws, "ses_top", {"ses_top": None})

    top = calling(ws, "ses_top", {})

    assert "parent_id" not in top and "parent_unresolved" not in top


def test_a_confirmed_top_level_session_consumes_its_pending_launch(ws: Path) -> None:
    session_lc.prepare_launch(ws, tool="opencode", workstream_id="ws-0123456789ab", role="lead", env=ENV)
    failed = calling(ws, "ses_top", {"ses_top": None})
    assert "workstream_id" not in failed and failed.get("parent_unresolved") is True

    top = calling(ws, "ses_top", {})

    assert (top["workstream_id"], top["role"]) == ("ws-0123456789ab", "lead")
    assert "parent_unresolved" not in top
    assert "workstream_id" not in calling(ws, "ses_launched", {})


def test_recovering_a_launch_keeps_an_explicit_link_and_purpose(ws: Path) -> None:
    record = query.read_workstream(ws)
    assert record is not None
    real_ws = str(record.record["id"])
    session_lc.prepare_launch(
        ws, tool="opencode", workstream_id="ws-0123456789ab", role="lead", purpose="implement", env=ENV
    )
    calling(ws, "ses_top", {"ses_top": None})
    sid = "opencode-ses_top"
    session_lc.link(sid, real_ws, "helper", reason="takeover", env=ENV)
    session_lc.set_purpose(sid, "review", source="user", env=ENV)

    top = calling(ws, "ses_top", {})

    assert (top["workstream_id"], top["role"]) == (real_ws, "helper")
    assert (top["purpose"], top["purpose_source"]) == ("review", "user")
    assert "parent_unresolved" not in top
    assert "workstream_id" not in calling(ws, "ses_launched", {})


def test_parent_recovery_keeps_an_explicit_link_and_role(ws: Path) -> None:
    start(ws, "ses_lead", linked=True)
    failed = calling(ws, "ses_child", {"ses_child": None})
    assert failed.get("parent_unresolved") is True
    session_lc.link("opencode-ses_child", "ws-0123456789ab", "lead", reason="takeover", env=ENV)

    child = calling(ws, "ses_child", {"ses_child": "ses_lead"})

    assert (child["workstream_id"], child["role"]) == ("ws-0123456789ab", "lead")
    assert "parent_unresolved" not in child


def test_parent_recovery_keeps_a_talk_purpose_unlinked(ws: Path) -> None:
    start(ws, "ses_lead", linked=True)
    calling(ws, "ses_child", {"ses_child": None})
    session_lc.set_purpose("opencode-ses_child", "talk", source="user", env=ENV)

    child = calling(ws, "ses_child", {"ses_child": "ses_lead"})

    assert (child["purpose"], child["purpose_source"]) == ("talk", "user")
    assert "workstream_id" not in child and "role" not in child
    assert "parent_unresolved" not in child


def test_recovering_a_launch_keeps_an_unlinked_purpose(ws: Path) -> None:
    session_lc.prepare_launch(ws, tool="opencode", workstream_id="ws-0123456789ab", role="lead", env=ENV)
    calling(ws, "ses_top", {"ses_top": None})
    session_lc.set_purpose("opencode-ses_top", "talk", source="user", env=ENV)

    top = calling(ws, "ses_top", {})

    assert (top["purpose"], top["purpose_source"]) == ("talk", "user")
    assert "workstream_id" not in top and "role" not in top
    assert "parent_unresolved" not in top


def test_a_child_of_an_unresolved_parent_stays_unresolved_until_the_parent_links(ws: Path) -> None:
    ws_id = start(ws, "ses_lead", linked=True)
    parent = calling(ws, "ses_mid", {"ses_mid": None})
    assert parent.get("parent_unresolved") is True

    child = calling(ws, "ses_child", {"ses_child": "ses_mid"})
    assert "workstream_id" not in child and child.get("parent_unresolved") is True
    assert child["parent_id"] == "opencode-ses_mid"

    session_lc.link("opencode-ses_mid", ws_id, "helper", reason="takeover", env=ENV)
    linked = calling(ws, "ses_child", {"ses_child": "ses_mid"})

    assert (linked["workstream_id"], linked["role"]) == (ws_id, "helper")
    assert "parent_unresolved" not in linked


def test_the_adapter_reads_the_parent_from_the_server() -> None:
    def run(argv: list[str], **_: object) -> CommandResult:
        cases = {
            "ses_child": CommandResult(
                0, json.dumps({"data": {"id": "ses_child", "parentID": "ses_lead"}}), ""
            ),
            "ses_top": CommandResult(0, json.dumps({"data": {"id": "ses_top"}}), ""),
            "ses_down": CommandResult(1, "", "connection refused"),
        }
        return cases.get(argv[-1].partition("=")[2], CommandResult(
            1, json.dumps({"_tag": "SessionNotFoundError"}), "HTTP 404 Not Found"
        ))

    assert opencode.parent_native_id("ses_child", run) == "ses_lead"
    assert opencode.parent_native_id("ses_top", run) == ""
    assert opencode.parent_native_id("ses_gone", run) is None
    assert opencode.parent_native_id("ses_down", run) is None

    def timeout(argv: list[str], **_: object) -> CommandResult:
        raise TimeoutError

    assert opencode.parent_native_id("ses_child", timeout) is None


def test_session_exists_recognizes_the_structured_not_found_response() -> None:
    def run(argv: list[str], **_: object) -> CommandResult:
        return CommandResult(1, json.dumps({"_tag": "SessionNotFoundError"}), "HTTP 404 Not Found")

    assert opencode.session_exists("ses_gone", run) is False

    def down(argv: list[str], **_: object) -> CommandResult:
        return CommandResult(1, "", "connection refused")

    assert opencode.session_exists("ses_gone", down) is None


def test_a_live_child_missing_from_the_top_level_list_is_not_removed(tmp_path: Path) -> None:
    def run(argv: list[str], **_: object) -> CommandResult:
        return CommandResult(0, "[]" if argv[2] == "list" else "{}", "")

    assert opencode.running_state("ses_child", str(tmp_path), run=run) == "unknown"


def test_an_unlisted_session_is_looked_up_without_exporting_its_transcript(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def run(argv: list[str], **_: object) -> CommandResult:
        calls.append(argv)
        return CommandResult(0, '{"data": {"id": "ses_child"}}', "")

    assert opencode.running_state("ses_child", str(tmp_path), run=run, listed=lambda cwd: []) == "unknown"
    assert calls == [["opencode", "api", "session.get", "--param", "sessionID=ses_child"]]
