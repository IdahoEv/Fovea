"""Row naming: topic, agent session name, folder; and specific workstream labels."""

from __future__ import annotations

import pytest

from fovea.settings.layers import SettingsContext
from fovea.ui.row_names import session_name, workstream_label
from fovea.ui.view import standalone_row, workstream_name

SESSION = {"id": "claude-a", "purpose": "talk", "cwd": "/src/main"}
NOW = "2027-01-01T00:00:00Z"


def test_the_topic_wins_over_the_agent_name() -> None:
    session = {**SESSION, "goal": "diagnose pane rows"}
    assert session_name(session, {"session_name": "other"}) == "diagnose pane rows"


def test_the_agent_name_is_used_without_a_topic_and_loses_its_tags() -> None:
    assert session_name(SESSION, {"session_name": "[!] [TALK] pane rows"}) == "pane rows"


@pytest.mark.parametrize("reading", [None, {}, {"session_name": "[TALK]"}, {"session_name": "  "}])
def test_the_folder_is_the_last_resort(reading: dict[str, str] | None) -> None:
    assert session_name(SESSION, reading) == "talk main"


def test_a_standalone_row_takes_the_agent_name() -> None:
    row = standalone_row(SESSION, "running", NOW, lambda _p: True, reading={"session_name": "pane rows"})
    assert row is not None and row.name == "pane rows"


@pytest.mark.parametrize(
    ("record", "label"),
    [
        ({"slug": "name rows", "title": "M2: Name rows"}, "name rows"),
        ({"slug": "ticket 12", "title": "Fix the thing"}, "Fix the thing"),
        ({"slug": "ticket sc-12", "title": ""}, "ticket sc-12"),
        ({"slug": "ticket triage", "title": "Other"}, "ticket triage"),
        ({"title": "Only a title"}, "Only a title"),
        ({"id": "ws-1"}, "ws-1"),
    ],
)
def test_workstream_label_is_the_most_specific_name(record: dict[str, str], label: str) -> None:
    assert workstream_label(record) == label


def test_workstream_name_uses_the_label() -> None:
    record = {"slug": "ticket 12", "title": "Fix the thing", "tickets": [{"provider": "github", "id": "12"}]}
    assert workstream_name(record, SettingsContext(layers=())).endswith("Fix the thing")
