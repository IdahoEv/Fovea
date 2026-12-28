"""The Codex footer: snapshot mapping, the UI tree and the MCP exchange that carries them."""

from __future__ import annotations

import io
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from fovea import cli
from fovea.adapters.agent import codex_statusline as adapter
from fovea.commands import codex_statusline as server
from fovea.contracts import QuotaWindow, StatusInput
from fovea.ui import codex_tree

SNAPSHOT: dict[str, Any] = {
    "account": {"rate_limits": [
        {"limit_id": "other", "primary_limit": {"used_percent": 99, "window_minutes": 300}},
        {
            "limit_id": "codex",
            "primary_limit": {"used_percent": 12.5, "window_minutes": 300, "resets_at": 2_000},
            "secondary_limit": {"used_percent": 40, "window_minutes": 10080, "resets_at": 500},
        },
    ]},
    "thread": {
        "id": "abc",
        "name": "tidy up",
        "model": {"id": "gpt-x", "display_name": "GPT X", "reasoning_level": "high"},
        "workspace": {"cwd": "/work"},
        "usage": {"context": {"used_percentage": 30, "used_tokens": 6000}, "cost": {"total_cost_usd": 1.5}},
    },
}


def test_the_snapshot_maps_to_a_status_input() -> None:
    assert adapter.status_input(SNAPSHOT, now=1_000) == StatusInput(
        tool="codex", native_id="abc", cwd="/work", session_name="tidy up",
        model_id="gpt-x", model="GPT X", effort="high",
        context_percent=30, context_tokens=6000, cost_usd=1.5,
        quota_5h=QuotaWindow(12.5, 2_000), quota_7d=None,
    )


def test_another_limit_never_stands_in_for_the_account_quota() -> None:
    limits = [
        {"limit_id": "other", "primary_limit": {"used_percent": 99, "window_minutes": 300}},
        {"limit_id": "codex", "primary_limit": {"used_percent": 40, "window_minutes": 10080}},
    ]
    status = adapter.status_input({"account": {"rate_limits": limits}}, now=1_000)
    assert status.quota_5h is None and status.quota_7d == QuotaWindow(40, None)


def test_a_model_s_limit_alone_is_not_the_account_quota() -> None:
    limits = [{"limit_id": "codex_spark", "primary_limit": {"used_percent": 99, "window_minutes": 300}}]
    assert adapter.status_input({"account": {"rate_limits": limits}}, now=1_000).quota_5h is None


def test_an_unnamed_limit_is_the_account_quota() -> None:
    limits = [{"primary_limit": {"used_percent": 7, "window_minutes": 300}}]
    assert adapter.status_input({"account": {"rate_limits": limits}}, now=1_000).quota_5h == QuotaWindow(7, None)


def test_the_codex_command_draws_the_thread_with_its_turn_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rollout = Path(__file__).parent / "fixtures" / "usage" / "codex-rollout.jsonl"
    with sqlite3.connect(tmp_path / "state_5.sqlite") as db:
        db.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT)")
        db.execute("INSERT INTO threads VALUES ('abc', ?)", (str(rollout),))
    db.close()
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    snapshot = {"thread": {**SNAPSHOT["thread"], "workspace": {"cwd": str(tmp_path)}}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"jsonrpc": "2.0", **read(snapshot)}) + "\n"))

    assert cli.main(["statusline", "--tool", "codex"]) == 0

    line = drawn(json.loads(capsys.readouterr().out))
    assert "GPT X" in line and "turn 36s" in line


def test_missing_and_mistyped_snapshot_fields_are_left_out() -> None:
    assert adapter.status_input({"thread": {"model": 3}, "account": []}) == StatusInput("codex", "")


def test_colors_bold_and_links_survive_into_the_tree() -> None:
    line = "\x1b[38;2;1;2;3m\x1b[1mred\x1b[0m | \x1b]8;;https://x.test/1\x07PR\x1b]8;;\x07"
    assert codex_tree.tree(line) == {"type": "col", "props": {"gap": 0}, "children": [{
        "type": "text", "props": {"preserveWhitespace": True}, "children": [
            {"type": "bold", "children": [{"type": "text", "props": {"color": "#010203"}, "children": ["red"]}]},
            " | ",
            {"type": "link", "props": {"href": "https://x.test/1"}, "children": ["PR"]},
        ],
    }]}


def test_only_web_links_are_linked_and_nothing_clears_the_footer() -> None:
    tree = codex_tree.tree("\x1b]8;;file:///etc\x07x\x1b]8;;\x07")
    assert tree is not None and tree["children"][0]["children"] == ["x"]
    assert codex_tree.tree("") is None


def test_a_line_too_rich_for_codex_is_drawn_plain() -> None:
    line = "\x1b[38;2;1;2;3ma\x1b[0m " * 200
    tree = codex_tree.tree(line)
    assert tree is not None and tree["children"][0]["children"] == ["a " * 200]


def exchange(*requests: Any, render: Any = lambda status: f"model {status.model}") -> list[dict[str, Any]]:
    lines = [r if isinstance(r, str) else json.dumps({"jsonrpc": "2.0", **r}) for r in requests]
    out = io.StringIO()
    server.serve(render, io.StringIO("".join(f"{line}\n" for line in lines)), out)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def read(snapshot: Any) -> dict[str, Any]:
    params = {"uri": server.URI, "_meta": {"com.openai/codex-statusline-state": snapshot}}
    return {"id": 1, "method": "resources/read", "params": params}


def drawn(reply: dict[str, Any]) -> str:
    return str(json.loads(reply["result"]["contents"][0]["text"]))


def test_the_tool_advertises_the_footer_and_stays_hidden_from_the_model() -> None:
    hello, listed = exchange(
        {"id": 1, "method": "initialize", "params": {}},
        {"id": 2, "method": "tools/list"},
    )
    assert {"tools", "resources"} <= set(hello["result"]["capabilities"])
    tool = listed["result"]["tools"][0]
    assert tool["name"] == server.TOOL_NAME
    assert tool["_meta"]["openai/ui"]["entrypoints"] == [{"type": "statusline", "resourceUri": server.URI}]
    assert tool["_meta"]["ui"]["visibility"] == ["app"]


def test_a_read_renders_the_displayed_thread() -> None:
    (reply,) = exchange(read(SNAPSHOT))
    assert "model GPT X" in drawn(reply)


def test_a_render_failure_is_shown_in_the_footer() -> None:
    def broken(status: StatusInput) -> str:
        raise ValueError("bad template")

    (reply,) = exchange(read(SNAPSHOT), render=broken)
    assert "bad template" in drawn(reply)


def test_notifications_get_no_reply_and_bad_requests_get_errors() -> None:
    replies = exchange(
        {"method": "notifications/initialized"},
        "not json",
        {"id": 2, "method": "nope"},
        {"id": 3, "method": "resources/read", "params": {"uri": "ui://else"}},
        {"id": 4, "method": "ping"},
    )
    assert [r.get("error", {}).get("code") for r in replies] == [-32700, -32601, -32602, None]
