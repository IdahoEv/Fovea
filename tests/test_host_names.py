"""Rows name their host for people while still matching it by ID."""

from __future__ import annotations

import json
import socket
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from fovea.adapters.exec import CommandResult
from fovea.adapters.host import name as adapter
from fovea.commands import host_name
from fovea.ui import header, panel, triage, values
from test_panel import LOCAL, NOW, REMOTE, alert, session, snapshot


def tailscale(
    monkeypatch: pytest.MonkeyPatch, *, state: str = "Running", dns: str = "laptop.tail1.ts.net.",
    code: int = 0, raises: Exception | None = None, out: str | None = None,
) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> CommandResult:
        calls.append(argv)
        assert kwargs["timeout"] <= 1
        if raises:
            raise raises
        body = {"BackendState": state, "Self": {"DNSName": dns, "HostName": "LAPTOP"}}
        return CommandResult(code, json.dumps(body) if out is None else out, "")

    monkeypatch.setattr(adapter, "_run", run)
    monkeypatch.setattr(socket, "gethostname", lambda: "box.local")
    return calls


@pytest.mark.parametrize(("options", "expected"), [
    ({}, "laptop"),
    ({"dns": ""}, "LAPTOP"),
    ({"state": "Stopped"}, "box"),
    ({"code": 1}, "box"),
    ({"out": "not json"}, "box"),
    ({"out": "[]"}, "box"),
    ({"raises": OSError("no tailscale")}, "box"),
    ({"raises": subprocess.TimeoutExpired("tailscale", 1)}, "box"),
])
def test_this_host_is_named_by_tailscale_else_its_hostname(
    monkeypatch: pytest.MonkeyPatch, options: dict[str, Any], expected: str
) -> None:
    tailscale(monkeypatch, **options)

    assert adapter.local_name() == expected


def test_a_host_with_no_name_at_all_is_this_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    tailscale(monkeypatch, code=1)
    monkeypatch.setattr(socket, "gethostname", lambda: "")

    assert adapter.local_name() == "This computer"


def test_the_name_is_asked_for_once_per_interval(monkeypatch: pytest.MonkeyPatch, state_root: Path) -> None:
    calls = tailscale(monkeypatch)

    assert [host_name.local_name(), host_name.local_name()] == ["laptop", "laptop"]
    assert len(calls) == 1

    assert host_name.local_name(now="2099-01-01T00:00:00Z") == "laptop"
    assert len(calls) == 2


def rows() -> list[Any]:
    return triage.build(
        [snapshot(LOCAL, [session("a")]), snapshot(REMOTE, [session("b", attention=alert())], machine="tower")],
        now=NOW, local_host=LOCAL, local_name="laptop", dir_exists=lambda _: True,
    )


def test_rows_carry_the_host_name_beside_the_id() -> None:
    assert {(r.host, r.host_name) for r in rows()} == {(LOCAL[:8], "laptop"), (REMOTE[:8], "tower")}


def test_another_host_without_a_configured_name_still_shows_no_id() -> None:
    [row] = triage.build([snapshot(REMOTE, [session("b")])], now=NOW, local_host=LOCAL, dir_exists=lambda _: True)

    assert row.host_name == "Other computer"


@pytest.mark.parametrize("wanted", ["tower", REMOTE[:4]])
def test_the_host_filter_takes_a_name_or_an_id(wanted: str) -> None:
    assert [r.session_id for r in triage.filter_rows(rows(), host=wanted)] == ["claude-b"]


@pytest.mark.parametrize("wanted", ["tower", REMOTE[:4], REMOTE])
def test_the_panel_filter_takes_a_name_or_an_id(wanted: str) -> None:
    [section] = panel.model(rows(), NOW, host=wanted)["sections"]

    assert [e["session_id"] for e in section["entries"]] == ["claude-b"]


@pytest.mark.parametrize("item", ["host", "disposition"])
def test_display_templates_name_the_host(item: str) -> None:
    row = replace(rows()[0], status="ended", stale=True)

    shown = str(values.session_items(row, {}, NOW)[item].value.text)

    assert row.host_name in shown and row.host not in shown


def test_the_group_header_filter_choices_and_header_agree_on_the_name() -> None:
    found = panel.model(rows(), NOW, group_by="host", local_host=LOCAL[:8])

    assert [s["title"] for s in found["sections"]] == ["tower", "laptop"]
    assert found["hosts"] == [{"id": LOCAL[:8], "name": "laptop"}, {"id": REMOTE[:8], "name": "tower"}]
    assert "tower" in triage.render_list(rows(), NOW, group_by="host")
    assert header.model(rows(), NOW, local_host=LOCAL[:8])["alert"]["where"] == "tower"
    assert panel.model(rows(), NOW, host="tower")["sections"][0]["entries"][0]["host"] == REMOTE[:8]
