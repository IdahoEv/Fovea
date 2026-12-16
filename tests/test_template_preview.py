"""`fovea template preview`: sample or live rendering, narrow widths, and why a value is missing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from fovea import cli
from fovea.lifecycle import attention
from fovea.lifecycle import pr as pr_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import store
from fovea.ui import templates

ENV = LifecycleEnv()


@pytest.fixture
def ws(state_root: Path, worktree: Path) -> dict[str, Any]:
    return workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7", "title": "Add the widget"}],
        branch=worktree.name, origin="ticket", env=ENV, title="Add the widget",
    )


def preview(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, list[str]]:
    rc = cli.main(["template", "preview", *args])
    out = capsys.readouterr()
    text = out.out + out.err
    head, _, missing = out.out.partition("missing:\n")
    return rc, head.rstrip("\n") if rc == 0 else text, [line.strip() for line in missing.splitlines()]


def test_template_fields_lists_each_reference_once() -> None:
    fields = templates.template_fields(["{goal<} ({pr?|none})", "{goal} {cost}"])
    assert [(f.key, f.fallback) for f in fields] == [("goal", None), ("pr", "none"), ("cost", None)]


def test_live_preview_of_the_entry_here(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, line, missing = preview(capsys, "{ticket} {goal} | {summary}", "--dir", str(worktree))
    assert rc == 0, line
    assert line == "Is7 add widget | Add the widget"
    assert missing == []


@pytest.mark.parametrize(
    ("field", "shown", "reason"),
    [
        ("{pr}", "hidden", "no PR yet"),
        ("{pr.state}", "hidden", "no PR yet"),
        ("{reviews}", "hidden", "no reviews planned or run"),
        ("{attention}", "hidden", "no open alert"),
        ("{kind.helper}", "hidden", "shown only for helpers"),
        ("{cost}", "shows $NA", "Fovea doesn't collect this yet"),
        ("{model}", "shows NA", "Fovea doesn't collect this yet"),
        ("{git.sync}", "shows git NA", "Fovea doesn't collect this yet"),
        ("{model|unknown}", "shows unknown", "Fovea doesn't collect this yet"),
        ("{nonsense}", "shows nothing", "no such item or format"),
        ("{goal.long}", "shows nothing", "no such item or format"),
    ],
)
def test_each_missing_value_is_explained(
    ws: dict[str, Any], capsys: pytest.CaptureFixture[str], field: str, shown: str, reason: str
) -> None:
    rc, out, missing = preview(capsys, f"x {field}", ws["id"])
    assert rc == 0, out
    key = field.strip("{}").split("|")[0]
    assert missing == [f"{key}: {reason} ({shown})"]


def test_an_unread_pr_state_says_why(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pr_lc.record_pr(worktree, number=12, state="open", env=ENV)
    rc, line, missing = preview(capsys, "{pr} {pr.state}", ws["id"])
    assert rc == 0, line
    assert line == "#12 NA"
    assert missing == ["pr.state: GitHub state not read yet (shows NA)"]


def test_a_read_pr_state_shows(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pr_lc.record_pr(worktree, number=12, state="open", env=ENV)
    store.write_cache_pr("acme", "widget", 12, {"read_at": ENV.now(), "pr": {"state": "open"}})
    rc, line, missing = preview(capsys, "{pr} {pr.state}", ws["id"])
    assert (line, missing) == ("#12 open", [])


def test_open_alerts_show(ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    attention.raise_workstream(worktree, cause="auth", request="log in", env=ENV)
    rc, line, _ = preview(capsys, "{attention} {tags}", ws["id"])
    assert line == "[!] [PLAN]"


def test_a_named_screen_uses_the_configured_template(
    ws: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    rc, line, missing = preview(capsys, "simple_list", ws["id"])
    assert rc == 0, line
    assert line == "[PLAN] Is7 add widget NA"
    assert [m.split(":")[0] for m in missing] == ["kind.helper", "attention", "memory"]


def test_the_default_screen_is_the_plain_title(ws: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    assert preview(capsys, "--dir", str(Path.cwd()), "--sample")[1] == preview(capsys, "simple_list", "--sample")[1]


def test_a_multi_line_screen_from_settings(
    ws: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "xdg-config" / "fovea" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        'ui:\n  templates:\n    two:\n      separator: " | "\n      lines:\n'
        '        - ["{ticket}", "{goal}"]\n        - ["{branch}"]\n',
        encoding="utf-8",
    )
    rc, out, _ = preview(capsys, "two", ws["id"])
    assert out == "Is7 | add widget\nIs7-add-widget"


def test_narrow_width_shortens(ws: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    rc, line, _ = preview(capsys, "{ticket} {goal<}", ws["id"], "--width", "8")
    assert line == "Is7 add…"


def test_sample_data_needs_no_records(state_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, line, missing = preview(capsys, "{ticket} {goal} {cost}", "--sample")
    assert rc == 0, line
    assert line.endswith("$NA") and line.startswith("Is")
    assert missing == ["cost: Fovea doesn't collect this yet (shows $NA)"]


def test_with_no_entry_here_it_says_it_used_sample_data(
    state_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["template", "preview", "{goal}"]) == 0
    out = capsys.readouterr()
    assert "sample data" in out.err


def test_a_session_preview(ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from fovea.contracts import AgentSessionFacts
    from fovea.lifecycle import session as session_lc

    sid = session_lc.start(AgentSessionFacts(tool="claude", native_id="s1", cwd=str(worktree)), env=ENV).record["id"]
    rc, out, missing = preview(capsys, "{kind.long} {ticket} {goal}", str(sid))
    assert out == "standalone"
    assert missing == [
        "ticket: only workstreams have tickets (hidden)",
        "goal: no goal set for this session (hidden)",
    ]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("{goal",), "unclosed field at position 1"),
        (("no_such_screen",), "no template named"),
        (("{goal}", "ws-000000000000"), "no workstream or session"),
        (("{goal}", "--width", "-1"), "width"),
    ],
)
def test_bad_input_fails(
    state_root: Path, capsys: pytest.CaptureFixture[str], args: tuple[str, ...], message: str
) -> None:
    rc, out, _ = preview(capsys, *args)
    assert rc == 1
    assert message in out


@pytest.mark.parametrize(
    ("states", "shown"),
    [(("merged",), "#11 merged"), (("open", "closed"), "#12 closed")],
    ids=["merged", "open-then-closed"],
)
def test_a_finished_pr_shows_its_recorded_state(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], states: tuple[str, ...], shown: str
) -> None:
    for number, state in enumerate(states, start=11):
        pr_lc.record_pr(worktree, number=number, state=state, env=ENV)
    store.write_cache_pr("acme", "widget", 11, {"read_at": ENV.now(), "pr": {"state": "open"}})
    rc, line, missing = preview(capsys, "{pr} {pr.state}", ws["id"])
    assert (line, missing) == (shown, [])


def test_a_named_screen_comes_from_the_previewed_entrys_settings(
    ws: dict[str, Any], worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = worktree / ".fovea" / "config.yaml"
    config.parent.mkdir(exist_ok=True)
    config.write_text('ui:\n  templates:\n    simple_list: "theirs {goal}"\n', encoding="utf-8")
    rc, line, _ = preview(capsys, "simple_list", ws["id"], "--dir", str(tmp_path))
    assert (rc, line) == (0, "theirs add widget")


def test_a_sessions_named_screen_comes_from_its_folders_settings(
    ws: dict[str, Any], worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from fovea.contracts import AgentSessionFacts
    from fovea.lifecycle import session as session_lc

    config = worktree / ".fovea" / "config.yaml"
    config.parent.mkdir(exist_ok=True)
    config.write_text('ui:\n  templates:\n    simple_list: "theirs {kind.long}"\n', encoding="utf-8")
    sid = session_lc.start(AgentSessionFacts(tool="claude", native_id="s1", cwd=str(worktree)), env=ENV).record["id"]
    rc, line, _ = preview(capsys, "simple_list", str(sid), "--dir", str(tmp_path))
    assert (rc, line) == (0, "theirs standalone")
