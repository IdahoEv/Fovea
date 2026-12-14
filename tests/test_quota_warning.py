"""Quota warnings (group 4) and reading-backed usage values (`ui.quota_warning.<agent>`)."""

from __future__ import annotations

from pathlib import Path

import pytest

from fovea.record.query import WorkstreamEntry
from fovea.settings.layers import SettingsContext, load_yaml_with_lines
from fovea.ui import detail, screens, triage, values
from fovea.ui.view import standalone_row, workstream_row

NOW = "2026-12-11T12:00:00Z"
FRESH = "2026-12-11T11:59:00Z"
STALE = "2026-12-11T11:00:00Z"
ROOT = Path(__file__).resolve().parent.parent


def ctx(user: str = "") -> SettingsContext:
    defaults = (ROOT / "assets" / "defaults" / "config.yaml").read_text(encoding="utf-8")
    layers = [load_yaml_with_lines(defaults, "defaults", "D")]
    if user:
        layers.append(load_yaml_with_lines(user, "user", "U"))
    return SettingsContext(layers=tuple(layers))


CLAUDE_CTX = 'ui:\n  quota_warning:\n    claude: 80\n'


def reading(pct: float, *, read_at: str = FRESH, tool: str = "claude") -> dict:
    return {
        "read_at": read_at,
        "tool": tool,
        "session_id": "claude-1",
        "model": {"name": "Opus"},
        "effort": "high",
        "context": {"used_percentage": 42},
        "cost_usd": 1.5,
        "quota": {"5h": {"used_percentage": pct}, "7d": {"used_percentage": 10}},
    }


def lead(tool: str = "claude") -> dict:
    return {
        "id": f"{tool}-1", "tool": tool, "state": "open", "role": "lead", "workstream_id": "ws-1",
        "activity": {"value": "working", "updated_at": NOW}, "cwd": "/work/x", "repo": "acme/widget",
    }


def entry() -> WorkstreamEntry:
    record = {"id": "ws-1", "slug": "add widget", "tickets": [{"provider": "github", "id": "7"}]}
    return WorkstreamEntry("ws-1", "/work/x", "ok", record)


def ws_row(read: dict | None, *, settings: SettingsContext | None = None, tool: str = "claude"):
    readings = {f"{tool}-1": read} if read is not None else {}
    return workstream_row(
        entry(), [lead(tool)], {f"{tool}-1": "running"}, settings if settings is not None else ctx(CLAUDE_CTX),
        NOW, readings=readings,
    )


def quota_alerts(row) -> list:
    return [a for a in row.alerts if a.cause == "quota"]


def test_a_fresh_reading_over_the_threshold_raises_a_group_4_warning() -> None:
    row = ws_row(reading(96))
    assert row.group == 4 and "!" in row.tags
    [alert] = quota_alerts(row)
    assert "96%" in alert.request and "80%" in alert.request and alert.since == FRESH
    assert (row.quota_5h_pct, row.quota_7d_pct, row.model, row.effort) == (96, 10, "Opus", "high")
    assert row.context_percent == 42 and row.cost_usd == 1.5 and not row.quota_stale


def test_the_warning_clears_on_a_fresh_reading_below_the_threshold() -> None:
    row = ws_row(reading(50))
    assert quota_alerts(row) == [] and row.group != 4 and "!" not in row.tags


def test_a_stale_over_threshold_reading_still_warns_but_is_marked_stale() -> None:
    row = ws_row(reading(96, read_at=STALE))
    assert row.group == 4 and quota_alerts(row) and row.quota_stale


def test_a_stale_below_threshold_reading_does_not_warn() -> None:
    row = ws_row(reading(50, read_at=STALE))
    assert quota_alerts(row) == []


def test_no_reading_shows_na_and_no_warning() -> None:
    row = ws_row(None)
    assert quota_alerts(row) == [] and row.quota_5h_pct is None
    title_ctx = ctx('ui:\n  templates:\n    simple_list: "5h {quota_5h} cost {cost}"\n')
    assert screens.render_title("simple_list", row, title_ctx) == "5h NA cost $NA"


def test_unset_threshold_means_no_warning_but_values_still_show() -> None:
    row = ws_row(reading(96), settings=ctx())
    assert quota_alerts(row) == [] and row.quota_5h_pct == 96


def test_the_threshold_is_per_agent() -> None:
    opencode_reading = reading(96, tool="opencode")
    row = ws_row(opencode_reading, tool="opencode")  # only claude threshold set
    assert quota_alerts(row) == [] and row.quota_5h_pct == 96
    both = ctx("ui:\n  quota_warning:\n    claude: 80\n    opencode: 90\n")
    assert quota_alerts(ws_row(opencode_reading, settings=both, tool="opencode"))


def test_an_ended_session_gets_no_quota_warning() -> None:
    ended = {**lead(), "state": "ended"}
    row = workstream_row(entry(), [ended], {"claude-1": "not_running"}, ctx(CLAUDE_CTX), NOW,
                         readings={"claude-1": reading(96)})
    assert quota_alerts(row) == []


def test_standalone_session_warns_in_group_4() -> None:
    session = {**lead(), "workstream_id": ""}
    row = standalone_row(session, "running", NOW, lambda p: True,
                         reading=reading(99), ctx=ctx(CLAUDE_CTX))
    assert row is not None and row.group == 4 and "!" in row.tags and quota_alerts(row)


def test_usage_values_reach_screens_values_and_detail() -> None:
    row = ws_row(reading(96, read_at=STALE))
    title_ctx = ctx('ui:\n  templates:\n    simple_list: "{quota_5h} {cost} {context} {model}"\n')
    assert screens.render_title("simple_list", row, title_ctx) == "96% (stale) $1.50 (stale) 42% (stale) Opus"

    items = values.workstream_items(row, entry().record or {}, ctx(CLAUDE_CTX), None, NOW)
    assert items["quota_5h"].value.text == "96%" and items["quota_5h"].value.stale
    assert items["cost"].value.text == "$1.50"
    missing = values.workstream_items(ws_row(None), entry().record or {}, ctx(CLAUDE_CTX), None, NOW)
    assert missing["quota_5h"].value.text is None and missing["quota_5h"].value.unavailable == "NA"

    found = detail.workstream_detail(
        entry(), [lead()], {"claude-1": "running"}, ctx(CLAUDE_CTX), NOW,
        lambda tool, native: "", readings={"claude-1": reading(96, read_at=STALE)},
    )
    text = detail.render_workstream_detail(found)
    assert "[!] quota:" in text and "96%" in text and "stale" in text


@pytest.mark.parametrize("reading_value", [None, {}])
def test_detail_shows_na_usage_for_an_agent_without_a_reading(reading_value: dict | None) -> None:
    found = detail.session_detail(
        lead("opencode"), "running", NOW, lambda t, n: "", reading=reading_value,
    )
    text = detail.render_session_detail(found)
    for line in ("model: NA", "effort: NA", "context: NA", "cost: $NA", "quota 5h: NA", "quota 7d: NA"):
        assert line in text


def test_quota_warning_sorts_after_ready_and_before_waiting() -> None:
    from fovea.ui.view import Alert, urgency_group

    quota = Alert(wait_id="", cause="quota", request="5h", since=NOW, scope="session")
    assert urgency_group([quota], True, "waiting")[0] == 3  # ready to merge outranks quota
    assert urgency_group([quota], False, "waiting")[0] == 4
    assert urgency_group([quota], False, "working")[0] == 4


def test_triage_list_shows_the_quota_outcome_after_a_reading_snapshot() -> None:
    snapshot = {
        "schema_version": 0, "host_id": "h" * 32, "read_at": NOW,
        "sessions": [lead()], "running_checks": [{"session_id": "claude-1", "state": "running"}],
        "workstreams": [{"id": "ws-1", "path": "/work/x", "status": "ok", "reason": "", "record": entry().record}],
        "readings": {"claude-1": reading(96)},
    }
    rows = triage.build([snapshot], now=NOW, settings={"ws-1": ctx(CLAUDE_CTX)}, dir_exists=lambda p: True)
    assert rows[0].group == 4
    text = triage.render_list(rows, NOW, settings={"ws-1": ctx(CLAUDE_CTX)}, default_settings=ctx(CLAUDE_CTX))
    assert "quota" in text and "96%" in text


@pytest.mark.parametrize("pct,over", [(80, False), (81, True)])
def test_the_threshold_is_strictly_over(pct: int, over: bool) -> None:
    assert bool(quota_alerts(ws_row(reading(pct)))) is over


def snapshot_for(host_id: str, sessions: list[dict], workstreams: list[dict] | None = None) -> dict:
    return {
        "schema_version": 0, "host_id": host_id, "read_at": NOW,
        "sessions": sessions,
        "running_checks": [{"session_id": s["id"], "state": "running"} for s in sessions],
        "workstreams": workstreams or [],
        "readings": {s["id"]: reading(96, tool=s["tool"]) for s in sessions},
    }


def test_a_helper_session_warns_through_its_workstreams_settings() -> None:
    helper = {**lead(), "id": "claude-2", "role": "helper"}
    row = workstream_row(
        entry(), [lead(), helper], {"claude-1": "running", "claude-2": "running"}, ctx(CLAUDE_CTX), NOW,
        readings={"claude-1": reading(10), "claude-2": reading(99)},
    )
    [helper_row] = row.helpers
    assert helper_row.group == 4 and quota_alerts(helper_row) and "!" in helper_row.tags
    assert row.group != 4 and quota_alerts(row) == []


def test_show_details_the_warning_on_an_over_threshold_session() -> None:
    found = detail.session_detail(
        {**lead(), "workstream_id": ""}, "running", NOW, lambda t, n: "",
        reading=reading(96), ctx=ctx(CLAUDE_CTX),
    )
    text = detail.render_session_detail(found)
    assert "[!] quota:" in text and "96%" in text and "80%" in text
    assert "!" in found["tags"] and found["quota_warning"]


def test_a_workstream_uses_folder_settings_for_identity() -> None:
    ws = {"id": "ws-1", "path": "/work/x", "status": "ok", "reason": "", "record": entry().record}
    rows = triage.build(
        [snapshot_for("h" * 32, [lead()], [ws])], now=NOW, settings={}, dir_exists=lambda p: True,
        local_host="h" * 32, settings_for=lambda path: ctx(),
    )
    assert (rows[0].ticket, rows[0].name) == ("Is7", "Is7 add widget")


def test_a_workstream_detail_without_readings_shows_na_quota() -> None:
    found = detail.workstream_detail(
        entry(), [lead()], {"claude-1": "running"}, ctx(CLAUDE_CTX), NOW,
        lambda tool, native: "", readings={},
    )
    assert found["has_reading"] and not found["quota_warning"]
    assert "quota: 5h NA, 7d NA" in detail.render_workstream_detail(found)


def test_template_preview_session_carries_the_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    from fovea.commands import template

    monkeypatch.setattr(template.runtime, "running_check", lambda *a: (lambda record: "running"))
    items = template._session_items(
        {**lead(), "workstream_id": ""}, NOW, reading(96), ctx(CLAUDE_CTX)
    )
    assert items["attention"].value.text == "[!]"


def test_a_remote_hosts_rows_do_not_borrow_the_local_threshold() -> None:
    local, remote = "h" * 32, "r" * 32
    ws = {"id": "ws-1", "path": "/work/x", "status": "ok", "reason": "", "record": entry().record}
    remote_rows = triage.build(
        [snapshot_for(remote, [lead()], [ws])], now=NOW, settings={}, dir_exists=lambda p: True,
        local_host=local, settings_fallback=ctx(CLAUDE_CTX),
    )
    assert quota_alerts(remote_rows[0]) == [] and remote_rows[0].group != 4
    local_rows = triage.build(
        [snapshot_for(local, [lead()], [ws])], now=NOW, settings={}, dir_exists=lambda p: True,
        local_host=local, settings_fallback=ctx(CLAUDE_CTX),
    )
    assert quota_alerts(local_rows[0])


def test_a_local_standalone_session_warns_from_the_local_threshold() -> None:
    standalone = {**lead(), "workstream_id": ""}
    rows = triage.build(
        [snapshot_for("h" * 32, [standalone])], now=NOW, settings={}, dir_exists=lambda p: True,
        local_host="h" * 32, settings_fallback=ctx(CLAUDE_CTX),
    )
    assert quota_alerts(rows[0]) and rows[0].group == 4


def test_a_local_standalone_session_uses_its_own_folder_settings() -> None:
    standalone = {**lead(), "workstream_id": "", "cwd": "/repos/B"}
    lookup = {"/repos/B": ctx(CLAUDE_CTX), "/repos/A": ctx()}
    rows = triage.build(
        [snapshot_for("h" * 32, [standalone])], now=NOW, settings={}, dir_exists=lambda p: True,
        local_host="h" * 32, settings_fallback=ctx(), settings_for=lookup.get,
    )
    assert quota_alerts(rows[0]) and rows[0].group == 4

    outside = {**standalone, "cwd": "/repos/A"}
    quiet = triage.build(
        [snapshot_for("h" * 32, [outside])], now=NOW, settings={}, dir_exists=lambda p: True,
        local_host="h" * 32, settings_fallback=ctx(CLAUDE_CTX), settings_for=lookup.get,
    )
    assert quota_alerts(quiet[0]) == [] and quiet[0].group != 4


def test_a_local_standalone_list_row_uses_its_own_folder_template() -> None:
    standalone = {**lead(), "workstream_id": "", "cwd": "/repos/B"}
    custom = ctx('ui:\n  templates:\n    list_row: ["CUSTOM {agent}"]\n')
    lookup = lambda path: custom if path == "/repos/B" else ctx()  # noqa: E731
    rows = triage.build(
        [snapshot_for("h" * 32, [standalone])], now=NOW, settings={}, dir_exists=lambda p: True,
        local_host="h" * 32, settings_fallback=ctx(), settings_for=lookup,
    )
    text = triage.render_list(
        rows, NOW, settings={}, default_settings=ctx(), settings_for=lookup, local_host="h" * 32,
    )
    assert "CUSTOM claude" in text


def test_render_list_rejects_folder_settings_without_local_host() -> None:
    with pytest.raises(ValueError, match="local_host"):
        triage.render_list([], NOW, settings_for=lambda path: ctx(CLAUDE_CTX))


def test_build_rejects_local_settings_without_local_host() -> None:
    for kwargs in ({"settings_fallback": ctx(CLAUDE_CTX)}, {"settings_for": lambda path: ctx(CLAUDE_CTX)}):
        with pytest.raises(ValueError, match="local_host"):
            triage.build([snapshot_for("h" * 32, [lead()])], now=NOW, settings={}, **kwargs)


def test_render_list_renders_folder_template_with_only_settings_for() -> None:
    standalone = {**lead(), "workstream_id": "", "cwd": "/repos/B"}
    custom = ctx('ui:\n  templates:\n    list_row: ["ONLY {agent}"]\n')
    rows = triage.build(
        [snapshot_for("h" * 32, [standalone])], now=NOW, settings={}, dir_exists=lambda p: True,
        local_host="h" * 32, settings_for=lambda p: custom,
    )
    text = triage.render_list(rows, NOW, settings_for=lambda p: custom, local_host="h" * 32)
    assert "ONLY claude" in text


def test_render_list_only_uses_folder_settings_for_local_hosts() -> None:
    local, remote = "l" * 32, "r" * 32
    session = {**lead(), "workstream_id": "", "cwd": "/repos/B"}
    custom = ctx('ui:\n  templates:\n    list_row: ["REPO {agent}"]\n')
    rows = triage.build(
        [snapshot_for(local, [session]), snapshot_for(remote, [{**session, "id": "claude-9"}])],
        now=NOW, settings={}, dir_exists=lambda p: True, local_host=local,
        settings_fallback=ctx(), settings_for=lambda p: custom,
    )
    text = triage.render_list(
        rows, NOW, settings={}, default_settings=ctx(), settings_for=lambda p: custom, local_host=local,
    )
    lines = [line for line in text.splitlines() if "REPO " in line]
    assert len(lines) == 1 and lines[0].startswith("◇")


def test_build_skips_folder_lookup_for_workstreams_with_settings() -> None:
    ws = {"id": "ws-1", "path": "/work/x", "status": "ok", "reason": "", "record": entry().record}
    calls: list[str] = []

    def lookup(path: str) -> SettingsContext:
        calls.append(path)
        return ctx(CLAUDE_CTX)

    rows = triage.build(
        [snapshot_for("h" * 32, [lead()], [ws])], now=NOW, settings={"ws-1": ctx(CLAUDE_CTX)},
        dir_exists=lambda p: True, local_host="h" * 32, settings_for=lookup,
    )
    assert quota_alerts(rows[0]) and calls == []


def test_template_preview_and_screens_agree_when_there_is_no_reading() -> None:
    from fovea.ui.templates import render_line

    row = ws_row(None)
    template = "{model} {effort} {context} {context.bar} {cost} {quota_5h} {quota_7d}"
    title_ctx = ctx(f'ui:\n  templates:\n    simple_list: "{template}"\n')
    screen_text = screens.render_title("simple_list", row, title_ctx)
    items = values.workstream_items(row, entry().record or {}, ctx(CLAUDE_CTX), None, NOW)
    preview_text = render_line(template, {key: item.value for key, item in items.items()})
    assert screen_text == preview_text == "NA NA NA NA $NA NA NA"


def test_detail_marks_stale_context_and_cost() -> None:
    found = detail.session_detail(
        lead(), "running", NOW, lambda t, n: "", reading=reading(96, read_at=STALE), ctx=ctx(CLAUDE_CTX),
    )
    text = detail.render_session_detail(found)
    assert "context: 42% (stale)" in text and "cost: $1.50 (stale)" in text
