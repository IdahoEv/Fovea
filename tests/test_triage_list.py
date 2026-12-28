"""Triage List built from host snapshots and rendered for a terminal, against fixture snapshots.

Set FOVEA_UPDATE_GOLDEN=1 to rewrite the expected renders after an intended change, then review the diff."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

import pytest

from fovea.settings.layers import SettingsContext, load_yaml_with_lines
from fovea.ui import triage

FIXTURES = Path(__file__).parent / "fixtures" / "triage"
ROOT = Path(__file__).resolve().parent.parent
NOW = "2026-12-11T12:00:00Z"


def screen_settings(user: str = "") -> SettingsContext:
    defaults = (ROOT / "assets" / "defaults" / "config.yaml").read_text(encoding="utf-8")
    layers = [load_yaml_with_lines(defaults, "defaults", "D")]
    if user:
        layers.append(load_yaml_with_lines(user, "user", "U"))
    return SettingsContext(layers=tuple(layers))


def load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def snapshot() -> dict[str, Any]:
    return dict(load("local.json"))


@pytest.fixture
def prs() -> dict[str, Any]:
    return dict(load("local-prs.json"))


def rows_of(*snapshots: dict[str, Any], prs: dict[str, Any] | None = None) -> list[Any]:
    return triage.build(list(snapshots), now=NOW, prs=prs, dir_exists=lambda path: True)


def assert_golden(name: str, text: str) -> None:
    path = FIXTURES / name
    if os.environ.get("FOVEA_UPDATE_GOLDEN"):
        path.write_text(text + "\n", encoding="utf-8")
    assert text + "\n" == path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("golden", "options"),
    [
        ("local-wide.txt", {}),
        ("local-narrow.txt", {"width": 72}),
        ("local-all-helpers.txt", {"show_helpers": True}),
        ("local-by-project.txt", {"group_by": "project", "width": 100}),
    ],
)
def test_fixture_renders(snapshot: dict[str, Any], prs: dict[str, Any], golden: str, options: dict[str, Any]) -> None:
    assert_golden(golden, triage.render_list(rows_of(snapshot, prs=prs), NOW, **options))


@pytest.mark.parametrize("width", [40, 72, 100])
def test_no_line_exceeds_the_width(snapshot: dict[str, Any], prs: dict[str, Any], width: int) -> None:
    text = triage.render_list(rows_of(snapshot, prs=prs), NOW, width=width, show_helpers=True)
    assert max(len(line) for line in text.splitlines()) <= width


@pytest.mark.parametrize("group_by", ["project", "host", "agent", "kind"])
@pytest.mark.parametrize("width", [20, 40])
def test_grouped_headers_fit_the_width(snapshot: dict[str, Any], prs: dict[str, Any], group_by: str, width: int) -> None:
    text = triage.render_list(rows_of(snapshot, prs=prs), NOW, width=width, group_by=group_by, show_helpers=True)
    assert max(len(line) for line in text.splitlines()) <= width


def test_urgency_order(snapshot: dict[str, Any], prs: dict[str, Any]) -> None:
    order = [(r.name, r.group) for r in rows_of(snapshot, prs=prs)]
    assert order == [
        ("fix login redirect", 1),        # question, oldest
        ("implement Is20-old-work", 1),   # permission, newer
        ("add slugify helper", 3),        # ready to merge, no agent running
        ("governor widget", 7),
        ("rate limiter", 7),              # idle; GitHub unavailable so not ready
        ("docs pass", 8),                 # unknown, never idle
        ("talk docs", 8),
        ("ws-aaaaaaaaaaa5", 8),           # worktree gone
    ]


def test_unknown_is_never_shown_as_idle(snapshot: dict[str, Any]) -> None:
    by_name = {r.name: r for r in rows_of(snapshot)}
    for name in ("docs pass", "talk docs"):
        assert by_name[name].status == "unknown" and by_name[name].agent.endswith("?")
        assert by_name[name].last_activity.startswith("idle")


def test_without_a_github_read_nothing_is_ready(snapshot: dict[str, Any]) -> None:
    ready = [r for r in rows_of(snapshot) if r.ready_to_merge]
    assert ready == []
    slugify = next(r for r in rows_of(snapshot) if r.name == "add slugify helper")
    assert slugify.remaining == ("GitHub state not read yet",) and slugify.group == 8


def test_entries_carry_summary_project_and_host(snapshot: dict[str, Any], prs: dict[str, Any]) -> None:
    by_name = {r.name: r for r in rows_of(snapshot, prs=prs)}
    assert by_name["add slugify helper"].summary == "Slugify ticket titles for branch and folder names"
    assert by_name["governor widget"].summary == "Grooming the M1b backlog"
    assert (by_name["docs pass"].project, by_name["talk docs"].project) == ("acme/docs", "acme/docs")
    assert {r.host for r in by_name.values()} == {"4f1c2a9e"}
    assert all(h.host == "4f1c2a9e" for h in by_name["fix login redirect"].helpers)


def test_workstream_project_prefers_the_caller_mapping(snapshot: dict[str, Any]) -> None:
    rows = triage.build([snapshot], now=NOW, projects={"ws-aaaaaaaaaaa5": "acme/old"}, dir_exists=lambda p: True)
    assert next(r for r in rows if r.workstream_id == "ws-aaaaaaaaaaa5").project == "acme/old"


def second_host(snapshot: dict[str, Any]) -> dict[str, Any]:
    other = copy.deepcopy(snapshot)
    other["host_id"] = "9b8a7c6d5e4f30211203f4e5d6c7b8a9"
    other["workstreams"] = [w for w in other["workstreams"] if w["id"] == "ws-aaaaaaaaaaa4"]
    other["sessions"] = [s for s in other["sessions"] if s["id"] == "claude-docs"]
    other["running_checks"] = [{"session_id": "claude-docs", "state": "running"}]
    return other


def test_filter_by_project_and_host(snapshot: dict[str, Any]) -> None:
    rows = rows_of(snapshot, second_host(snapshot))
    docs = triage.filter_rows(rows, project="acme/docs")
    assert sorted((r.name, r.host) for r in docs) == [
        ("docs pass", "4f1c2a9e"), ("docs pass", "9b8a7c6d"), ("talk docs", "4f1c2a9e"),
    ]
    assert {r.host for r in triage.filter_rows(rows, host="9b8a")} == {"9b8a7c6d"}
    assert {r.host for r in triage.filter_rows(rows, host="9b8a7c6d5e4f30211203f4e5d6c7b8a9")} == {"9b8a7c6d"}
    assert triage.filter_rows(rows, project="acme/nothing") == []


def test_group_by_host_orders_groups_by_their_most_urgent_entry(snapshot: dict[str, Any]) -> None:
    text = triage.render_list(rows_of(snapshot, second_host(snapshot)), NOW, group_by="host")
    headers = [line for line in text.splitlines() if not line.startswith(" ")]
    assert headers == ["4f1c2a9e (8)", "9b8a7c6d (1)"]


def test_group_by_agent_counts_rows_names_missing_and_keeps_helpers_nested(
    snapshot: dict[str, Any], prs: dict[str, Any]
) -> None:
    rows = rows_of(snapshot, prs=prs)
    text = triage.render_list(rows, NOW, group_by="agent", show_helpers=True)
    headers = [line for line in text.splitlines() if not line.startswith(" ")]
    counts: dict[str, int] = {}
    for row in rows:
        key = row.agent or "(no agent)"
        counts[key] = counts.get(key, 0) + 1
    assert headers == [f"{name} ({count})" for name, count in counts.items()]
    assert any(h.startswith("(no agent) (") for h in headers)
    assert all(line.startswith("    ↳") for line in text.splitlines() if "↳" in line)


def test_group_by_kind_counts_rows_and_keeps_helpers_nested(
    snapshot: dict[str, Any], prs: dict[str, Any]
) -> None:
    rows = rows_of(snapshot, prs=prs)
    text = triage.render_list(rows, NOW, group_by="kind", show_helpers=True)
    headers = [line for line in text.splitlines() if not line.startswith(" ")]
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.kind] = counts.get(row.kind, 0) + 1
    assert headers == [f"{name} ({count})" for name, count in counts.items()]
    assert all(line.startswith("    ↳") for line in text.splitlines() if "↳" in line)


def test_snapshot_round_trips_to_host_state(snapshot: dict[str, Any]) -> None:
    host, running = triage.host_state(snapshot)
    assert len(host.sessions) == 9 and len(host.workstreams) == 5
    assert running["claude-docs"] == "unknown"
    gone = next(w for w in host.workstreams if w.id == "ws-aaaaaaaaaaa5")
    assert (gone.status, gone.reason, gone.record) == ("gone", "worktree is missing", None)


def every_source(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """The local host with a forgotten worktree, a host whose last report is old, and one in a newer format."""
    local = copy.deepcopy(snapshot)
    local["unlinked_worktrees"] = [
        {"path": "/work/Is30-forgotten", "branch": "Is30-forgotten", "project": "acme/widget"}
    ]
    local["sessions"].append(
        {"id": "claude-stray", "tool": "claude", "state": "open", "cwd": "/work/Is30-forgotten", "goal": "Stray fix"}
    )
    old = second_host(snapshot)
    old["read_at"] = "2026-12-11T11:45:00Z"
    newer = {"schema_version": 99, "host_id": "7e6d5c4b3a2910f8e7d6c5b4a3928170", "read_at": "2026-12-11T11:58:00Z"}
    return [local, old, newer]


@pytest.mark.parametrize(
    ("golden", "options"),
    [
        ("hosts-wide.txt", {}),
        ("hosts-narrow.txt", {"width": 60}),
        ("hosts-by-host.txt", {"group_by": "host", "width": 100}),
    ],
)
def test_every_source_renders(
    snapshot: dict[str, Any], prs: dict[str, Any], golden: str, options: dict[str, Any]
) -> None:
    assert_golden(golden, triage.render_list(rows_of(*every_source(snapshot), prs=prs), NOW, **options))


@pytest.mark.parametrize("group_by", ["", "project", "host", "agent", "kind"])
@pytest.mark.parametrize("width", [40, 60, 100])
def test_every_source_fits_the_width(
    snapshot: dict[str, Any], prs: dict[str, Any], group_by: str, width: int
) -> None:
    rows = rows_of(*every_source(snapshot), prs=prs)
    text = triage.render_list(rows, NOW, width=width, group_by=group_by, show_helpers=True)
    assert max(len(line) for line in text.splitlines()) <= width


def test_helpers_stay_collapsed_unless_they_need_you_or_are_expanded(
    snapshot: dict[str, Any], prs: dict[str, Any]
) -> None:
    login = next(r for r in rows_of(snapshot, prs=prs) if r.name == "fix login redirect")
    needs_you = [h for h in login.helpers if h.alerts]
    assert needs_you and len(needs_you) < len(login.helpers)

    def helper_lines(**options: Any) -> list[str]:
        return [line for line in triage.render_list([login], NOW, **options).splitlines() if "↳" in line]

    assert len(helper_lines()) == len(needs_you)
    assert f"(+{len(login.helpers) - len(needs_you)} helper" in triage.render_list([login], NOW)
    assert len(helper_lines(show_helpers=True)) == len(login.helpers)


def test_an_empty_list_says_so() -> None:
    assert triage.render_list([], NOW) == "No open workstreams, worktrees or sessions."


def test_list_row_template_keeps_alerts_helpers_readiness_and_width(
    snapshot: dict[str, Any], prs: dict[str, Any]
) -> None:
    rows = rows_of(snapshot, prs=prs)
    text = triage.render_list(rows, NOW, show_helpers=True, settings={}, default_settings=screen_settings())
    assert 'question "Which redirect URL' in text  # alert outcome follows the template columns
    assert "ready to merge" in text
    assert "Slugify ticket titles" in text  # summary follows too
    assert sum("↳" in line for line in text.splitlines()) == 2  # helper rows keep their glyph

    narrow = triage.render_list(
        rows, NOW, show_helpers=True, width=72, settings={}, default_settings=screen_settings()
    )
    assert max(len(line) for line in narrow.splitlines()) <= 72
    assert "[!]" in narrow.splitlines()[0]


def test_list_row_template_keeps_grouping_and_stale_section(
    snapshot: dict[str, Any], prs: dict[str, Any]
) -> None:
    rows = rows_of(*every_source(snapshot), prs=prs)
    text = triage.render_list(
        rows, NOW, group_by="host", width=100, settings={}, default_settings=screen_settings()
    )
    assert "Stale (" in text
    assert "4f1c2a9e (" in text
    assert "forgotten" in text


def test_user_list_row_template_changes_the_list(snapshot: dict[str, Any], prs: dict[str, Any]) -> None:
    ctx = screen_settings('ui:\n  templates:\n    list_row: ["{ticket}|{goal}"]\n')
    text = triage.render_list(rows_of(snapshot, prs=prs), NOW, settings={}, default_settings=ctx)
    assert "Is22|fix login redirect" in text


def test_an_invalid_list_row_template_falls_back_and_is_reported(
    snapshot: dict[str, Any], prs: dict[str, Any]
) -> None:
    ctx = screen_settings("ui:\n  templates:\n    list_row: {}\n")
    errors: list[str] = []
    text = triage.render_list(
        rows_of(snapshot, prs=prs), NOW, settings={}, default_settings=ctx, template_errors=errors
    )
    assert errors and "ui.templates.list_row" in errors[0]
    assert "fix login redirect" in text and "≋" in text  # legacy row, screen not broken
