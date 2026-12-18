"""Convert-on-write legacy `.workstream.json` and `<git-dir>/chain` migration (ADR-0003, schema migration table)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from fovea.lifecycle import workstream
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.record.migrate import convert_legacy, legacy_reader_view
from fovea.record.schema import validate

NOW = "2026-11-30T12:00:00Z"

LEGACY_PLAN = {
    "version": 1,
    "kind": "ticket",
    "tickets": [
        {"id": "1", "url": "https://github.com/IdahoEv/Fovea/issues/1"},
        {"id": "2", "url": "https://github.com/IdahoEv/Fovea/issues/2"},
    ],
    "ticket_provider": "github",
    "key": "Is1+2",
    "key_aliases": [],
    "desc": "layer boundaries validate layered settings",
    "type": "",
    "template_source": "default",
    "tags": ["PLAN"],
    "pr": None,
    "reviews": {"local": 0, "remote": 0},
    "claude_sessions": ["3f2a9c10"],
    "codex_sessions": [],
}

LEGACY_MERGED = {
    "version": 1,
    "kind": "ticket",
    "tickets": [{"id": "88", "url": ""}],
    "ticket_provider": "shortcut",
    "key": "sc-88",
    "desc": "fix login",
    "type": "bug",
    "tags": ["L2✓", "G1✓", "MERGED"],
    "pr": {"number": 41, "url": "https://github.com/acme/widget/pull/41", "head": "8b4a0ea", "head_source": "push"},
    "reviews": {"local": 2, "remote": 1},
    "claude_sessions": [],
    "codex_sessions": ["thread-1"],
}

LEGACY_RUNNING = {
    "version": 1,
    "kind": "ticket",
    "tickets": [{"id": "9", "url": ""}],
    "ticket_provider": "github",
    "desc": "",
    "tags": ["WIP", "PR", "!"],
    "pr": {"number": 12, "state": "open", "head": "abc1234"},
    "reviews": {"local": 3, "remote": 0, "remote_running": True},
}


def test_plan_record_converts_to_v0() -> None:
    rec = convert_legacy(LEGACY_PLAN, branch="Is1+2-layer-boundaries", now=NOW, new_id="ws-0123456789ab")
    validate("workstream", rec)
    assert rec["schema_version"] == 0
    assert rec["id"] == "ws-0123456789ab"
    assert rec["slug"] == "layer boundaries validate layered settings"
    assert rec["tickets"] == [
        {"provider": "github", "id": "1", "url": "https://github.com/IdahoEv/Fovea/issues/1"},
        {"provider": "github", "id": "2", "url": "https://github.com/IdahoEv/Fovea/issues/2"},
    ]
    assert rec["stage"] == "plan"
    assert rec["stage_updated_at"] == NOW
    assert rec["prs"] == [] and rec["reviews"] == []
    assert "created_at" not in rec
    for dropped in ("version", "kind", "key", "key_aliases", "template_source", "tags", "claude_sessions", "codex_sessions", "desc", "ticket_provider", "pr"):
        assert dropped not in rec


def test_merged_record_keeps_review_rounds_and_marks_pr_merged() -> None:
    rec = convert_legacy(LEGACY_MERGED, branch="sc-88-fix-login", now=NOW, new_id="ws-0123456789ab")
    validate("workstream", rec)
    assert rec["stage"] == "review"
    assert rec["type"] == "bug"
    assert rec["tickets"] == [{"provider": "shortcut", "id": "88"}]
    assert rec["prs"] == [
        {
            "number": 41,
            "state": "merged",
            "url": "https://github.com/acme/widget/pull/41",
            "merged_at": NOW,
            "head": "8b4a0ea",
            "head_source": "push",
        }
    ]
    assert rec["reviews"] == [
        {"source": "local", "status": "accepted", "round": 2, "updated_at": NOW},
        {"source": "github", "status": "accepted", "round": 1, "updated_at": NOW},
    ]


def test_running_counts_create_running_entries_and_review_stage() -> None:
    rec = convert_legacy(LEGACY_RUNNING, branch="Is9-tidy-up-imports", now=NOW, new_id="ws-0123456789ab")
    validate("workstream", rec)
    assert rec["slug"] == "tidy up imports"
    assert rec["stage"] == "review"
    assert rec["prs"] == [{"number": 12, "state": "open", "head": "abc1234"}]
    assert rec["reviews"] == [
        {"source": "local", "status": "planned", "round": 3, "updated_at": NOW},
        {"source": "github", "status": "running", "round": 0, "updated_at": NOW},
    ]


@pytest.mark.parametrize(
    ("tags", "stage"),
    [([], "wip"), (["WIP"], "wip"), (["PLAN", "L-", "G-"], "plan"), (["WIP", "L1"], "review"), (["DONE"], "review")],
)
def test_stage_mapping(tags: list[str], stage: str) -> None:
    rec = convert_legacy({"tickets": [], "desc": "x", "tags": tags}, branch="b", now=NOW, new_id="ws-0123456789ab")
    assert rec["stage"] == stage


@pytest.mark.parametrize("legacy", [LEGACY_PLAN, LEGACY_MERGED, LEGACY_RUNNING])
def test_v0_records_answer_the_dotfiles_reader_queries(legacy: dict[str, Any]) -> None:
    """workstream.py, repo_facts.py, repo-facts.sh, open-pr.sh and github-review-state.sh keep working."""
    branch = "Is9-tidy-up-imports" if legacy is LEGACY_RUNNING else "sc-88-fix-login"
    view = legacy_reader_view(convert_legacy(legacy, branch=branch, now=NOW, new_id="ws-0123456789ab"))
    assert view["ticket_provider"] == legacy["ticket_provider"]
    assert view["tickets"] == [{"id": t["id"], "url": t["url"]} for t in legacy["tickets"]]
    assert view["desc"] == (legacy["desc"] or "tidy up imports")
    if legacy.get("key"):
        assert view["key"] == legacy["key"]
    legacy_pr = legacy.get("pr")
    if legacy_pr:
        assert view["pr"]["number"] == legacy_pr["number"]
        assert view["pr"]["head"] == legacy_pr["head"]
    else:
        assert view["pr"] is None
    if legacy is LEGACY_MERGED:
        assert view["tags"] == ["L2✓", "G1✓"]
    if legacy is LEGACY_RUNNING:
        assert "PR" in view["tags"]


def test_reads_leave_legacy_untouched_and_first_write_converts(state_root: Path, worktree: Path) -> None:
    ws_file = worktree / ".workstream.json"
    ws_file.write_text(json.dumps(LEGACY_PLAN), encoding="utf-8")

    read = query.read_workstream(worktree)
    assert read is not None and read.legacy and read.record["id"] == ""
    assert json.loads(ws_file.read_text(encoding="utf-8")) == LEGACY_PLAN
    assert query.list_index() == []

    written = workstream.update(worktree, lambda r: r, env=LifecycleEnv(clock=lambda: NOW))
    assert written is not None
    on_disk = json.loads(ws_file.read_text(encoding="utf-8"))
    assert on_disk["schema_version"] == 0
    assert on_disk["id"] == written["id"]
    assert on_disk["branch"] == "Is7-add-widget"
    assert "claude_sessions" not in on_disk and "codex_sessions" not in on_disk
    index = query.read_index(written["id"])
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None
    assert index == {
        "schema_version": 0, "id": written["id"], "path": str(worktree.resolve()),
        "repo": "acme/widget", "common_dir": str(paths.common_dir(gitdir)),
        "updated_at": NOW,
    }

    again = workstream.update(worktree, lambda r: {**r, "title": "T"}, env=LifecycleEnv())
    assert again is not None and again["id"] == written["id"]


def test_a_legacy_rewrite_keeps_the_indexed_id_and_one_index_entry(state_root: Path, worktree: Path) -> None:
    ws_file = worktree / ".workstream.json"
    ws_file.write_text(json.dumps(LEGACY_PLAN), encoding="utf-8")
    first = workstream.update(worktree, lambda r: r, env=LifecycleEnv(clock=lambda: NOW))
    assert first is not None

    ws_file.write_text(json.dumps(LEGACY_RUNNING), encoding="utf-8")
    again = workstream.update(worktree, lambda r: r, env=LifecycleEnv(clock=lambda: NOW))

    assert again is not None and again["id"] == first["id"]
    assert [e["id"] for e in query.list_index()] == [first["id"]]


def test_a_write_drops_stale_index_entries_for_its_worktree(state_root: Path, worktree: Path) -> None:
    ws_file = worktree / ".workstream.json"
    ws_file.write_text(json.dumps(LEGACY_PLAN), encoding="utf-8")
    current = workstream.update(worktree, lambda r: r, env=LifecycleEnv(clock=lambda: NOW))
    assert current is not None
    stale = paths.index_path("ws-0123456789ab")
    stale.write_text(json.dumps({"schema_version": 0, "id": "ws-0123456789ab", "path": str(worktree.resolve()),
                                 "updated_at": "2026-11-29T12:00:00Z"}), encoding="utf-8")

    workstream.update(worktree, lambda r: {**r, "title": "T"}, env=LifecycleEnv(clock=lambda: NOW))

    assert not stale.exists()
    assert [e["id"] for e in query.list_index()] == [current["id"]]


def test_chain_file_loads_read_only_and_converts_on_first_write(state_root: Path, worktree: Path) -> None:
    gitdir = paths.git_dir(worktree)
    assert gitdir is not None
    (gitdir / "chain").write_text("7\n8\n", encoding="utf-8")

    read = query.read_workstream(worktree)
    assert read is not None and read.source == "chain"
    assert [t["id"] for t in read.record["tickets"]] == ["7", "8"]
    assert read.record["tickets"][0]["provider"] == "github"
    assert not (worktree / ".workstream.json").exists()

    written = workstream.update(worktree, lambda r: r, env=LifecycleEnv())
    assert written is not None and (worktree / ".workstream.json").is_file()
    assert (gitdir / "chain").read_text(encoding="utf-8") == "7\n8\n"


def test_detached_head_without_desc_still_converts_to_a_valid_record() -> None:
    legacy = {"version": 1, "tickets": [{"id": "9"}], "ticket_provider": "github"}
    record = convert_legacy(legacy, branch="", now=NOW, new_id="ws-0123456789ab")
    assert record["slug"] == "9"
    validate("workstream", record)


def test_described_tickets_keep_titles_with_their_own_ticket() -> None:
    record = {"tickets": [{"id": "1"}, {"provider": "github", "id": "2", "title": "B"}]}
    assert workstream.described_tickets(record) == [{"provider": "github", "id": "2", "title": "B"}]
