"""agy: hook payloads, presence locks and the conversation summaries DB as session evidence."""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from fovea.adapters.agent import agy

CONV = "ec33ebf9-0cba-4100-8142-c61503f6c587"
OTHER = "11111111-2222-3333-4444-555555555555"
CHILD = "99999999-2222-3333-4444-555555555555"

SCHEMA = """CREATE TABLE conversation_summaries (
  conversation_id text PRIMARY KEY, title text NOT NULL DEFAULT '', preview text NOT NULL DEFAULT '',
  last_modified_time datetime NOT NULL DEFAULT '2026-12-14 05:36:33+00:00',
  workspace_uris text NOT NULL DEFAULT '', status text NOT NULL DEFAULT '',
  parent_conversation_id text NOT NULL DEFAULT '', not_fully_idle numeric NOT NULL DEFAULT false,
  killed numeric NOT NULL DEFAULT false)"""


@pytest.fixture
def root(tmp_path: Path) -> Path:
    base = tmp_path / "antigravity-cli"
    (base / "presence").mkdir(parents=True)
    return base


def add_row(root: Path, conv: str, **cols: object) -> None:
    db = sqlite3.connect(root / "conversation_summaries.db")
    names = ", ".join(["conversation_id", *cols])
    marks = ", ".join("?" * (len(cols) + 1))
    db.execute(f"INSERT INTO conversation_summaries ({names}) VALUES ({marks})", [conv, *cols.values()])
    db.commit()
    db.close()


def make_db(root: Path) -> None:
    db = sqlite3.connect(root / "conversation_summaries.db")
    db.execute(SCHEMA)
    db.commit()
    db.close()


def lock_file(root: Path, conv: str) -> Path:
    path = root / "presence" / f"{conv}.lock"
    path.touch()
    return path


@contextmanager
def held(path: Path) -> Iterator[None]:
    fd = os.open(path, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        yield
    finally:
        os.close(fd)


def uri(path: str) -> str:
    return json.dumps([f"file://{path}"])


class TestHookPayload:
    def payload(self, **extra: object) -> dict[str, object]:
        return {
            "conversationId": CONV,
            "workspacePaths": ["/work/repo"],
            "transcriptPath": "/work/repo/.gemini/antigravity-cli/transcript.jsonl",
            "cwd": "/work/repo/sub",
            "hookEventName": "SessionStart",
            **extra,
        }

    def test_facts_carry_conversation_id_transcript_and_cwd(self) -> None:
        facts = agy.facts_from_payload(self.payload(), {})
        assert (facts.tool, facts.native_id, facts.cwd) == ("agy", CONV, "/work/repo/sub")
        assert facts.transcript_path.endswith("transcript.jsonl")

    def test_env_id_fills_a_payload_without_one(self) -> None:
        facts = agy.facts_from_payload({"workspacePaths": ["/w"]}, {"ANTIGRAVITY_CONVERSATION_ID": OTHER})
        assert (facts.native_id, facts.cwd) == (OTHER, "/w")

    def test_no_identity_gives_an_empty_native_id(self) -> None:
        assert agy.facts_from_payload({}, {}).native_id == ""

    def test_env_native_id(self) -> None:
        assert agy.env_native_id({"ANTIGRAVITY_CONVERSATION_ID": f" {CONV} "}) == CONV
        assert agy.env_native_id({}) == ""

    @pytest.mark.parametrize(
        ("name", "payload", "expected"),
        [
            ("SessionStart", {}, "session-start"),
            ("PreInvocation", {"invocationNum": 0}, "user-prompt-submit"),
            ("PreInvocation", {}, "user-prompt-submit"),
            ("PreInvocation", {"invocationNum": 3}, ""),
            ("Stop", {}, "stop"),
            ("PostToolUse", {}, ""),
        ],
    )
    def test_event_mapping(self, name: str, payload: dict[str, object], expected: str) -> None:
        assert agy.event_for(name, payload) == expected


class TestLockState:
    def test_held_lock_is_held(self, root: Path) -> None:
        path = lock_file(root, CONV)
        with held(path):
            assert agy.lock_state(CONV, root) == agy.HELD

    def test_released_lock_file_is_free(self, root: Path) -> None:
        lock_file(root, CONV)
        assert agy.lock_state(CONV, root) == agy.FREE

    def test_missing_lock_is_absent(self, root: Path) -> None:
        assert agy.lock_state(CONV, root) == agy.ABSENT

    def test_probe_leaves_the_lock_takeable(self, root: Path) -> None:
        path = lock_file(root, CONV)
        agy.lock_state(CONV, root)
        with held(path):
            pass

    def test_unsafe_ids_are_absent(self, root: Path) -> None:
        assert agy.lock_state("../escape", root) == agy.ABSENT


class TestSummaries:
    def test_missing_db_is_unreadable(self, root: Path) -> None:
        assert agy.read_summaries(root) is None

    def test_rows_parse_workspaces_and_flags(self, root: Path) -> None:
        make_db(root)
        add_row(root, CONV, title="Fix it", workspace_uris=json.dumps(["file:///a/b", "file:///c"]),
                status="CASCADE_RUN_STATUS_RUNNING", not_fully_idle=1)
        add_row(root, CHILD, parent_conversation_id=CONV, killed=1)
        rows = agy.read_summaries(root)
        assert rows is not None
        assert rows[CONV].workspaces == ("/a/b", "/c")
        assert (rows[CONV].running, rows[CONV].not_fully_idle) == (True, True)
        assert (rows[CHILD].parent_id, rows[CHILD].killed) == (CONV, True)

    def test_empty_or_garbled_workspaces_are_empty(self, root: Path) -> None:
        make_db(root)
        add_row(root, CONV, workspace_uris="")
        add_row(root, OTHER, workspace_uris="not json")
        rows = agy.read_summaries(root)
        assert rows is not None
        assert rows[CONV].workspaces == () and rows[OTHER].workspaces == ()

    def test_unreadable_file_is_none(self, root: Path) -> None:
        (root / "conversation_summaries.db").write_text("not a database")
        assert agy.read_summaries(root) is None

    def test_reading_does_not_write(self, root: Path) -> None:
        make_db(root)
        before = (root / "conversation_summaries.db").read_bytes()
        agy.read_summaries(root)
        assert (root / "conversation_summaries.db").read_bytes() == before


class TestRunningState:
    def test_held_lock_is_running(self, root: Path) -> None:
        with held(lock_file(root, CONV)):
            assert agy.running_state(CONV, root) == agy.RUNNING

    def test_stale_lock_is_not_running(self, root: Path) -> None:
        make_db(root)
        add_row(root, CONV, status="CASCADE_RUN_STATUS_IDLE")
        lock_file(root, CONV)
        assert agy.running_state(CONV, root) == agy.NOT_RUNNING

    def test_stale_lock_without_a_db_is_not_running(self, root: Path) -> None:
        lock_file(root, CONV)
        assert agy.running_state(CONV, root) == agy.NOT_RUNNING

    def test_row_without_lock_is_not_running(self, root: Path) -> None:
        make_db(root)
        add_row(root, CONV, status="CASCADE_RUN_STATUS_IDLE")
        assert agy.running_state(CONV, root) == agy.NOT_RUNNING

    def test_db_says_running_but_no_holder_is_unknown(self, root: Path) -> None:
        make_db(root)
        add_row(root, CONV, status="CASCADE_RUN_STATUS_RUNNING")
        lock_file(root, CONV)
        assert agy.running_state(CONV, root) == agy.UNKNOWN

    def test_idle_status_but_not_fully_idle_is_unknown(self, root: Path) -> None:
        make_db(root)
        add_row(root, CONV, status="CASCADE_RUN_STATUS_IDLE", not_fully_idle=1)
        assert agy.running_state(CONV, root) == agy.UNKNOWN

    def test_session_before_its_first_prompt_is_unknown(self, root: Path) -> None:
        make_db(root)
        assert agy.running_state(CONV, root) == agy.UNKNOWN

    def test_no_evidence_at_all_is_unknown(self, tmp_path: Path) -> None:
        assert agy.running_state(CONV, tmp_path / "missing") == agy.UNKNOWN

    def test_killed_row_is_not_running_even_with_a_stale_lock(self, root: Path) -> None:
        make_db(root)
        add_row(root, CONV, status="CASCADE_RUN_STATUS_RUNNING", killed=1)
        lock_file(root, CONV)
        assert agy.running_state(CONV, root) == agy.NOT_RUNNING


class TestDiscover:
    def test_live_conversation_is_found_with_its_workspace(self, root: Path) -> None:
        make_db(root)
        add_row(root, CONV, workspace_uris=uri("/work/repo"), status="CASCADE_RUN_STATUS_RUNNING")
        with held(lock_file(root, CONV)):
            found = agy.discover(root)
        assert [(f.native_id, f.cwd, f.running_state) for f in found] == [(CONV, "/work/repo", "running")]

    def test_stale_locks_and_finished_rows_are_not_sessions(self, root: Path) -> None:
        make_db(root)
        add_row(root, OTHER, workspace_uris=uri("/w"), status="CASCADE_RUN_STATUS_IDLE")
        lock_file(root, OTHER)
        assert agy.discover(root) == []

    def test_subagent_conversations_are_skipped(self, root: Path) -> None:
        make_db(root)
        add_row(root, CHILD, parent_conversation_id=CONV, workspace_uris=uri("/w"))
        with held(lock_file(root, CHILD)):
            assert agy.discover(root) == []

    def test_live_lock_before_its_db_row_is_found_without_a_cwd(self, root: Path) -> None:
        make_db(root)
        with held(lock_file(root, CONV)):
            [found] = agy.discover(root)
        assert (found.native_id, found.cwd, found.running_state) == (CONV, "", "running")

    def test_db_running_without_a_lock_is_unknown_not_dropped(self, root: Path) -> None:
        make_db(root)
        add_row(root, CONV, workspace_uris=uri("/w"), status="CASCADE_RUN_STATUS_RUNNING")
        [found] = agy.discover(root)
        assert found.running_state == "unknown"

    def test_unreadable_db_still_finds_held_locks(self, root: Path) -> None:
        with held(lock_file(root, CONV)):
            [found] = agy.discover(root)
        assert found.running_state == "running"

    def test_nothing_installed_finds_nothing(self, tmp_path: Path) -> None:
        assert agy.discover(tmp_path / "missing") == []


class TestListedNativeIds:
    def test_scoped_to_cwd_newest_first_without_subagents_or_killed(self, root: Path) -> None:
        make_db(root)
        add_row(root, CONV, workspace_uris=uri("/w"), last_modified_time="2026-12-14 01:00:00+00:00")
        add_row(root, OTHER, workspace_uris=uri("/w"), last_modified_time="2026-12-14 02:00:00+00:00")
        add_row(root, CHILD, workspace_uris=uri("/w"), parent_conversation_id=CONV)
        add_row(root, "dead", workspace_uris=uri("/w"), killed=1)
        add_row(root, "elsewhere", workspace_uris=uri("/x"))
        assert agy.listed_native_ids("/w", root) == [OTHER, CONV]

    def test_unreadable_db_is_none(self, root: Path) -> None:
        assert agy.listed_native_ids("/w", root) is None


def test_resume_command() -> None:
    assert agy.resume_command(CONV) == f"agy --conversation {CONV}"
