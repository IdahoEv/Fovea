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

    def __init__(self, caller: str, parents: dict[str, str]) -> None:
        self.caller, self.parents = caller, parents

    def env_native_id(self) -> str:
        return self.caller

    def listed_native_ids(self, cwd: str) -> list[str] | None:
        return []

    def running_state(self, record: dict[str, object], caller_native_id: str = "") -> str:
        return "unknown"

    def parent_native_id(self, native_id: str) -> str:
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


def calling(ws: Path, native_id: str, parents: dict[str, str]) -> dict[str, object]:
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


def test_the_adapter_reads_the_parent_from_the_server() -> None:
    def run(argv: list[str], **_: object) -> CommandResult:
        if argv == ["opencode", "api", "session.get", "--param", "sessionID=ses_child"]:
            return CommandResult(0, json.dumps({"data": {"id": "ses_child", "parentID": "ses_lead"}}), "")
        return CommandResult(1, json.dumps({"_tag": "SessionNotFoundError"}), "HTTP 404 Not Found")

    assert opencode.parent_native_id("ses_child", run) == "ses_lead"
    assert opencode.parent_native_id("ses_gone", run) == ""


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
