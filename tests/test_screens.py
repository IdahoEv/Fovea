"""Default templates for one-line titles and the list row, rendered from the Triage List fixtures.

Set FOVEA_UPDATE_GOLDEN=1 to rewrite the expected renders after an intended change, then review the diff."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest

from fovea.contracts import TreeState
from fovea.record.query import WorkstreamEntry
from fovea.settings.layers import SettingsContext, load_yaml_with_lines
from fovea.ui import screens, triage
from fovea.ui.view import Alert, Row, current_pr_number, workstream_row

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).parent / "fixtures"
NOW = "2026-12-11T12:00:00Z"


def settings(user: str = "") -> SettingsContext:
    defaults = (ROOT / "assets" / "defaults" / "config.yaml").read_text(encoding="utf-8")
    layers = [load_yaml_with_lines(defaults, "defaults", "D")]
    if user:
        layers.append(load_yaml_with_lines(user, "user", "U"))
    return SettingsContext(layers=tuple(layers))


def entries() -> list[Row]:
    load = lambda name: json.loads((FIXTURES / "triage" / name).read_text(encoding="utf-8"))  # noqa: E731
    rows = triage.build([load("local.json")], now=NOW, prs=load("local-prs.json"), dir_exists=lambda p: True)
    return [entry for row in rows for entry in (row, *row.helpers)]


def assert_golden(name: str, text: str) -> None:
    path = FIXTURES / "screens" / name
    if os.environ.get("FOVEA_UPDATE_GOLDEN"):
        path.parent.mkdir(exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
    assert text + "\n" == path.read_text(encoding="utf-8")


@pytest.mark.parametrize("screen", ["rich_title", "simple_list"])
def test_default_titles(screen: str) -> None:
    ctx = settings()
    assert_golden(f"{screen}.txt", "\n".join(screens.render_title(screen, row, ctx) for row in entries()))


def test_default_list_row() -> None:
    assert_golden("list_row.txt", "\n".join(screens.render_list_rows(entries(), settings())))


def helper_row(**fields: Any) -> Row:
    base: dict[str, Any] = dict(
        kind="helper", glyph="↳", agent="claude", name="check redirects", tags=("!", "TALK"), status="idle", group=7,
        goal="check redirects",
    )
    return Row(**{**base, **fields})


def test_titles_mark_helpers_and_attention() -> None:
    assert screens.render_title("simple_list", helper_row(), settings()) == "↳[!][TALK] check redirects NA"


def test_rich_title_adds_project_and_pr() -> None:
    row = helper_row(kind="workstream", tags=("PR",), project="acme/widget", ticket="Is7", pr=12)
    assert screens.render_title("rich_title", row, settings()) == "[PR] widget Is7 check redirects NA PR #12"


MERGED = {"number": 4, "state": "merged", "merged_at": "2026-12-10T00:00:00Z"}
CLOSED = {"number": 5, "state": "closed"}
OPEN = {"number": 6, "state": "open"}


@pytest.mark.parametrize(
    ("stage", "stage_updated_at", "prs", "number"),
    [
        ("wip", "2026-12-09T00:00:00Z", [OPEN, CLOSED], 6),
        ("wip", "2026-12-09T00:00:00Z", [CLOSED], 0),
        ("done", "2026-12-09T00:00:00Z", [CLOSED], 0),
        ("done", "2026-12-09T00:00:00Z", [MERGED], 4),
        ("review", "2026-12-09T00:00:00Z", [MERGED], 4),
        ("wip", "2026-12-11T00:00:00Z", [MERGED], 0),
    ],
)
def test_only_the_current_pr_is_numbered(stage: str, stage_updated_at: str, prs: list[dict[str, Any]], number: int) -> None:
    record = {"stage": stage, "stage_updated_at": stage_updated_at, "prs": prs}
    assert current_pr_number(record) == number


@pytest.mark.parametrize(
    "override",
    [
        'simple_list: "{goal} [{status}]"',
        'simple_list: ["{goal}", "[{status}]"]',
        'simple_list: {separator: " ", lines: [["{goal}", "[{status}]"]]}',
    ],
)
def test_user_setting_overrides_a_title(override: str) -> None:
    ctx = settings(f"ui:\n  templates:\n    {override}\n")
    assert screens.render_title("simple_list", helper_row(), ctx) == "check redirects [idle]"


def test_user_setting_overrides_the_list_row_columns() -> None:
    ctx = settings('ui:\n  templates:\n    list_row: {separator: " | ", lines: [["{row}", "{agent}", "{goal}"]]}\n')
    rows = [helper_row(), helper_row(agent="opencode", goal="tests")]
    assert "\n".join(screens.render_list_rows(rows, ctx)) == "1 | claude   | check redirects\n2 | opencode | tests"


@pytest.mark.parametrize(
    "override",
    [
        "simple_list: {}",
        'simple_list: {lines: ["{goal}", "{status}"]}',
        "simple_list: [1, 2]",
    ],
)
def test_a_template_of_the_wrong_shape_is_rejected(override: str) -> None:
    ctx = settings(f"ui:\n  templates:\n    {override}\n")
    with pytest.raises(screens.ScreenTemplateError, match="ui.templates.simple_list"):
        screens.render_title("simple_list", helper_row(), ctx)


def test_an_empty_list_has_no_rows() -> None:
    assert screens.render_list_rows([], settings()) == []


def test_rich_title_shows_git_sync_for_a_known_tree() -> None:
    tree = TreeState(changed=1, ahead=2, compared_with="origin/x")
    title = screens.render_title("rich_title", helper_row(), settings(), tree=tree)
    assert title == "↳[!][TALK] check redirects NA *↑2"


def test_rich_title_shows_color_and_links_only_when_rich() -> None:
    row = helper_row(
        kind="workstream", tags=("!", "PR"), project="acme/widget", ticket="Is7", pr=12,
        pr_url="https://example.test/pr/12", ticket_url="https://example.test/issues/7",
    )
    rich = screens.render_title("rich_title", row, settings(), rich=True)
    plain = screens.render_title("rich_title", row, settings())
    assert "\x1b[" in rich and "\x1b]8;;https://example.test/pr/12\a" in rich
    assert "\x1b]8;;https://example.test/issues/7\a" in rich
    assert "\x1b" not in plain and "https://" not in plain


def test_list_row_keeps_a_trailing_empty_row() -> None:
    ctx = settings('ui:\n  templates:\n    list_row: "{ticket}"\n')
    rows = [helper_row(ticket="Is7"), helper_row()]
    assert screens.render_list_rows(rows, ctx) == ["Is7", ""]


def test_rich_title_fits_by_visible_width() -> None:
    row = helper_row(
        kind="workstream", tags=("!", "PR"), project="acme/widget", ticket="Is7", pr=12,
        pr_url="https://example.test/pr/12", ticket_url="https://example.test/issues/7",
    )
    plain = screens.render_title("rich_title", row, settings())
    rich = screens.render_title("rich_title", row, settings(), rich=True, width=len(plain))
    strip = re.compile(r"\x1b\[[0-9;]*m|\x1b\]8;;[^\a]*\a").sub
    assert strip("", rich) == plain
    narrow = screens.render_title("rich_title", row, settings(), rich=True, width=10)
    assert len(strip("", narrow)) <= 10
    assert not re.search(r"\x1b(\[[0-9;]*|\][^\a]*)?$", narrow)


def test_rows_with_different_list_templates_keep_their_own_separator_and_widths() -> None:
    separated = settings('ui:\n  templates:\n    list_row: {separator: " | ", lines: [["{ticket}", "{goal}"]]}\n')
    plain = settings('ui:\n  templates:\n    list_row: {separator: "  ", lines: [["{ticket}", "{goal}"]]}\n')
    rows = [helper_row(ticket="Is100", goal="one"), helper_row(ticket="Is2", goal="two")]
    assert screens.render_list_rows(rows, separated, row_contexts=[separated, plain]) == [
        "Is100 | one", "Is2  two",
    ]


def test_list_table_header_aligns_and_widens_columns() -> None:
    ctx = settings('ui:\n  templates:\n    list_row: ["{ticket}", "{goal}"]\n')
    rows = [helper_row(ticket="Is7", goal="a"), helper_row(ticket="Is100", goal="longer goal")]
    table = screens.render_list_table(rows, ctx, now=NOW, header=True)
    assert table.header == "ticket  goal"
    assert table.lines == ["Is7     a", "Is100   longer goal"]
    assert table.lines[0].index("a") == table.header.index("goal")
    assert table.lines[1].index("longer") == table.header.index("goal")


def test_list_table_header_is_suppressed_when_rows_have_different_shapes() -> None:
    narrow = settings('ui:\n  templates:\n    list_row: ["{ticket}", "{goal}"]\n')
    wide = settings('ui:\n  templates:\n    list_row: ["{ticket}", "{goal}", "{status}"]\n')
    rows = [
        helper_row(ticket="Is1", goal="one"),
        helper_row(ticket="Is100", goal="two", status="working"),
    ]
    table = screens.render_list_table(rows, narrow, now=NOW, row_contexts=[narrow, wide], header=True)
    plain = screens.render_list_table(rows, narrow, now=NOW, row_contexts=[narrow, wide], header=False)
    assert table.header == ""
    assert table.lines == plain.lines


def test_list_table_header_is_suppressed_when_same_shape_templates_differ() -> None:
    first = settings('ui:\n  templates:\n    list_row: ["{ticket}", "{goal}"]\n')
    second = settings('ui:\n  templates:\n    list_row: ["{status}", "{memory}"]\n')
    rows = [
        helper_row(ticket="Is1", goal="one"),
        helper_row(status="idle", memory="~90 MB"),
    ]
    table = screens.render_list_table(rows, first, now=NOW, row_contexts=[first, second], header=True)
    plain = screens.render_list_table(rows, first, now=NOW, row_contexts=[first, second], header=False)
    assert table.header == ""
    assert table.lines == plain.lines


def test_list_table_uses_now_for_time_dependent_columns() -> None:
    ctx = settings('ui:\n  templates:\n    list_row: ["{disposition}", "{alerts}"]\n')
    row = helper_row(
        status="ended",
        last_activity="waiting",
        stale=True,
        read_at="2026-12-11T11:00:00Z",
        alerts=(Alert(wait_id="w1", cause="question", request="Which DB?", since="2026-12-11T11:50:00Z",
                      scope="session"),),
    )
    table = screens.render_list_table([row], ctx, now=NOW, header=False)
    assert "read 1h ago" in table.lines[0] and "10m" in table.lines[0]


def test_list_table_header_omits_columns_empty_on_every_row() -> None:
    ctx = settings('ui:\n  templates:\n    list_row: ["{id}", "{ticket}"]\n')
    table = screens.render_list_table(
        [helper_row(kind="standalone", session_id="opencode-ses_1")], ctx, now=NOW, header=True
    )
    assert table.header == "id"
    assert table.lines == ["opencode-ses_1"]


def test_default_panel_row_name() -> None:
    ctx = settings()
    assert screens.render_title("panel_row_name", helper_row(memory="~90 MB"), ctx) == "check redirects · ~90 MB"
    assert screens.render_title("panel_row_name", helper_row(), ctx) == "check redirects"
    assert screens.render_title(
        "panel_row_name", helper_row(goal="", name="", memory="~90 MB"), ctx
    ) == "~90 MB"


def test_default_panel_row_detail_joins_populated_fields() -> None:
    ctx = settings()
    row = helper_row(
        path="/w/repo", summary="Add widget", status="ended", last_activity="waiting 1d ago",
        alerts=(Alert(wait_id="w1", cause="question", request="Which DB?", since="2026-12-11T11:50:00Z",
                      scope="session"),),
    )
    assert screens.render_title("panel_row_detail", row, ctx, now=NOW) == (
        '/w/repo · Add widget · question "Which DB?" 10m · ended (waiting 1d ago)'
    )
    assert screens.render_title("panel_row_detail", helper_row(path="/w/repo"), ctx, now=NOW) == "/w/repo"


def test_list_row_id_is_the_actionable_identifier() -> None:
    rows = [
        helper_row(kind="workstream", workstream_id="ws-aaaaaaaaaaa1", session_id="claude-1"),
        helper_row(kind="standalone", session_id="opencode-ses_1"),
        helper_row(kind="helper", workstream_id="ws-aaaaaaaaaaa1", session_id="claude-2"),
        helper_row(kind="worktree", path="/work/Is7-add-widget"),
    ]
    ctx = settings('ui:\n  templates:\n    list_row: ["{id}"]\n')
    assert screens.render_list_rows(rows, ctx) == [
        "ws-aaaaaaaaaaa1", "opencode-ses_1", "claude-2", "/work/Is7-add-widget",
    ]


def test_memory_fallback_treats_na_as_unavailable() -> None:
    ctx = settings('ui:\n  templates:\n    simple_list: "{memory|unknown}"\n')
    assert screens.render_title("simple_list", helper_row(memory="NA"), ctx) == "unknown"
    assert screens.render_title("simple_list", helper_row(kind="workstream", memory="NA"), ctx) == "unknown"
    assert screens.render_title("simple_list", helper_row(memory="~630 MB"), ctx) == "~630 MB"


def test_usage_values_show_na_without_a_reading() -> None:
    ctx = settings(
        'ui:\n  templates:\n    simple_list: "{model} {effort} {context} {context.bar} {cost} {quota_5h} {quota_7d}"\n'
    )
    assert screens.render_title("simple_list", helper_row(), ctx) == "NA NA NA NA $NA NA NA"


@pytest.mark.parametrize(
    ("kind", "template", "prefix"),
    [("workstream", "{goal<}", "≋ "), ("helper", "{kind} {goal<}", "↳ ")],
)
def test_show_rich_title_fits_with_the_kind_glyph(
    monkeypatch: pytest.MonkeyPatch, kind: str, template: str, prefix: str
) -> None:
    from types import SimpleNamespace

    from fovea.commands import snapshot
    from fovea.ui import detail, templates

    ctx = settings('ui:\n  templates:\n    rich_title: "' + template + '"\n')
    monkeypatch.setattr(snapshot, "sys", SimpleNamespace(stdout=SimpleNamespace(isatty=lambda: True)))
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr(snapshot.shutil, "get_terminal_size", lambda *a, **k: os.terminal_size((40, 24)))
    found: dict[str, Any] = {"kind": kind, "name": "x", "goal": "a very long goal that needs shortening"}
    header = snapshot._title_header(found, ctx, None, now=NOW, titled=True)
    assert header is not None
    line = detail._titled(header, kind, "legacy")
    assert line.startswith(prefix) and templates.visible_width(line) == 40


def test_title_fits_a_width_by_shortening_the_goal() -> None:
    ctx = settings('ui:\n  templates:\n    simple_list: "{goal<}"\n')
    title = screens.render_title("simple_list", helper_row(goal="a very long goal here"), ctx, width=10)
    assert len(title) <= 10 and title.endswith("…")


def test_a_malformed_title_template_is_rejected() -> None:
    from fovea.ui.templates import TemplateSyntaxError

    ctx = settings('ui:\n  templates:\n    simple_list: "{goal"\n')
    with pytest.raises(TemplateSyntaxError):
        screens.render_title("simple_list", helper_row(), ctx)


def test_an_unreadable_record_supplies_no_identity_to_screens() -> None:
    record = {
        "slug": "someone-elses-work", "summary": "theirs", "tickets": [{"provider": "github", "id": "9"}],
        "prs": [{"number": 9, "state": "open"}],
        "attention": [{"cause": "question", "request": "which?", "since": NOW}],
    }
    entry = WorkstreamEntry("ws-000000000001", "/x", "unreadable", record, "record id does not match")
    row = workstream_row(entry, [], {}, None, NOW)
    assert (row.ticket, row.goal, row.pr, row.summary) == ("", entry.id, 0, "")
    assert (row.name, row.alerts, row.tags) == (entry.id, (), ())


def test_default_panel_row_detail_keeps_the_rows_outcome_reason() -> None:
    ctx = settings()
    ready = helper_row(kind="workstream", path="/w/repo", ready_to_merge=True)
    remaining = helper_row(kind="workstream", path="/w/repo", remaining=("checks pending", "conflicts"))
    assert screens.render_title("panel_row_detail", ready, ctx, now=NOW) == "/w/repo · ready to merge"
    assert screens.render_title("panel_row_detail", remaining, ctx, now=NOW) == (
        "/w/repo · remains: checks pending, conflicts"
    )
