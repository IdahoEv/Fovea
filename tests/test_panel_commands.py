"""`fovea panel`, `jump`, `footer` and remote `show` over records, a fake `hc` and a collected host."""

from __future__ import annotations

import json
import os
import socket
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from fovea import cli
from fovea.adapters.agent import agy, claude, codex_usage
from fovea.adapters.exec import CommandResult
from fovea.adapters.ui import herdr
from fovea.commands import jump_targets, panel, readings, snapshot
from fovea.commands import terminals as terminal_join
from fovea.contracts import StatusInput
from fovea.record import query
from fovea.record.query import WorkstreamEntry
from fovea.record.schema import utc_now
from fovea.ui import footer, tags
from fovea.ui.join import Join
from test_terminals import CORE, NATIVE, SID, FakeHc, hc, output, terminal

__all__ = ["hc"]

REMOTE = "9b8a7c6d5e4f30211203f4e5d6c7b8a9"
REMOTE_CORE = "df95e5c553e86e18519702a9976ed2a1"


def remote_session(native: str) -> dict[str, Any]:
    return {"schema_version": 0, "id": f"agy-{native}", "tool": "agy", "native_id": native, "state": "open",
            "cwd": "/home/e/repo", "repo": "acme/widget", "started_at": "2026-12-16T09:00:00Z",
            "updated_at": "2026-12-16T09:00:00Z"}


class Tower:
    """`hc` with this host's terminals plus a `tower` machine that answers snapshots."""

    def __init__(self, local: FakeHc) -> None:
        self.local, self.up = local, True
        self.state, self.runs = "running", []
        self.joins = [{"session_id": "agy-r1", "terminal": "t3"}]

    def __call__(self, argv: list[str], **kwargs: Any) -> CommandResult:
        if argv[1] == "machine":
            return CommandResult(0, json.dumps({"machines": [{"name": "tower", "id": REMOTE_CORE}]}), "")
        if argv[1] == "run":
            self.runs.append(argv[2:])
            return CommandResult(0, json.dumps({"address": "t7"}), "")
        if argv[1] != "exec":
            return self.local(argv, **kwargs)
        if not self.up:
            return CommandResult(5, "", "unreachable")
        sessions = [remote_session("r1"), remote_session("r2")]
        return CommandResult(0, json.dumps({
            "schema_version": 0, "host_id": REMOTE, "herdr_core_id": REMOTE_CORE, "sessions": sessions,
            "running_checks": [{"session_id": s["id"], "state": self.state} for s in sessions],
            "workstreams": [], "joins": self.joins,
            "readings": {"agy-r1": {"tool": "agy", "model": {"name": "Gemini"}}},
        }), "")


@pytest.fixture
def tower(hc: FakeHc, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Tower:
    fake = Tower(hc)
    monkeypatch.setattr(herdr, "_run", fake)
    user = tmp_path / "xdg-config" / "fovea" / "config.yaml"
    user.parent.mkdir(parents=True)
    user.write_text(
        "hosts:\n  tower:\n    command: fovea\nui:\n  herdr:\n    agy-statusline: herdr-footer\n", encoding="utf-8"
    )
    return fake


def entries(found: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {e["session_id"]: e for s in found["sections"] for e in s["entries"]}


def test_the_panel_holds_the_same_rows_as_list(tower: Tower, capsys: pytest.CaptureFixture[str]) -> None:
    listed = output(capsys, "list", "--json")["entries"]
    found = entries(output(capsys, "panel"))

    assert set(found) == {r["session_id"] for r in listed}
    assert found["agy-r1"]["terminal"] == "t3" and found["agy-r1"]["host"] == REMOTE[:8]
    assert found["agy-r1"]["name"] == "repo"


def test_the_header_is_empty_until_something_needs_attention(
    tower: Tower, capsys: pytest.CaptureFixture[str]
) -> None:
    assert output(capsys, "header") == {"alert": None}

    assert cli.main(["phase", "--attn", "--cause", "question", "--request", "Which DB?", "--session", SID]) == 0
    capsys.readouterr()
    found = output(capsys, "header")["alert"]

    assert found["session_id"] == SID and (found["cause"], found["request"]) == ("Question", '"Which DB?"')


def test_jump_goes_to_the_terminal_on_the_owning_machine(tower: Tower, capsys: pytest.CaptureFixture[str]) -> None:
    output(capsys, "panel")

    assert output(capsys, "jump", "agy-r1", "--host", REMOTE[:8], "--json")["terminal"] == "tower/t3"
    assert output(capsys, "jump", SID, "--json")["terminal"] == "t1"


def test_jump_and_show_take_either_hosts_name(
    tower: Tower, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: "box.local")
    output(capsys, "panel")

    assert output(capsys, "jump", "agy-r1", "--host", "tower", "--json")["terminal"] == "tower/t3"
    assert output(capsys, "jump", SID, "--host", "box", "--json")["terminal"] == "t1"
    assert output(capsys, "show", "agy-r1", "--host", "tower", "--json")["id"] == "agy-r1"
    assert output(capsys, "show", SID, "--host", "box", "--json")["id"] == SID


def test_show_keeps_the_host_id_beside_the_name_it_prints(
    tower: Tower, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: "box.local")
    output(capsys, "panel")

    remote = output(capsys, "show", "agy-r1", "--host", "tower", "--json")
    local = output(capsys, "show", SID, "--json")
    assert (remote["host"], remote["host_name"]) == (REMOTE[:8], "tower")
    assert local["host_name"] == "box" and local["host"] != "box" and len(local["host"]) == 8

    assert cli.main(["show", "agy-r1", "--host", "tower"]) == 0
    text = capsys.readouterr().out
    assert "host: tower" in text and REMOTE[:8] not in text


def test_a_second_session_in_the_same_folder_is_not_given_the_first_ones_terminal(
    tower: Tower, capsys: pytest.CaptureFixture[str]
) -> None:
    output(capsys, "panel")

    found = output(capsys, "jump", "agy-r2", "--host", REMOTE[:8], "--json")

    assert found["terminal"] == ""
    assert found["command"] == "on tower: cd /home/e/repo && agy --conversation r2"


def test_jump_rereads_the_host_and_refuses_what_it_cannot_reach(
    tower: Tower, capsys: pytest.CaptureFixture[str]
) -> None:
    output(capsys, "panel")
    tower.up = False

    found = output(capsys, "jump", "agy-r1", "--host", REMOTE[:8], "--json")

    assert found["terminal"] == "" and "unreachable" in found["reason"] and found["warning"]


def test_a_terminal_reused_since_the_listing_is_not_jumped_to(
    tower: Tower, hc: FakeHc, capsys: pytest.CaptureFixture[str]
) -> None:
    assert output(capsys, "jump", SID, "--json")["terminal"] == "t1"
    hc.terminals["t1"] = terminal(pid=999)

    assert output(capsys, "jump", SID, "--json")["terminal"] == ""


def test_remote_detail_comes_from_that_hosts_report(tower: Tower, capsys: pytest.CaptureFixture[str]) -> None:
    output(capsys, "panel")

    assert cli.main(["show", "agy-r1", "--host", REMOTE[:8]]) == 0
    assert "/home/e/repo" in capsys.readouterr().out


def codex_draws_both(tmp_path: Path) -> None:
    user = tmp_path / "xdg-config" / "fovea" / "config.yaml"
    user.parent.mkdir(parents=True, exist_ok=True)
    user.write_text("ui:\n  herdr:\n    codex-statusline: both\n", encoding="utf-8")


def test_a_codex_terminal_leaves_the_strip_blank_by_default(
    hc: FakeHc, state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    record = {**remote_session("x"), "id": "codex-x", "tool": "codex", "cwd": str(tmp_path)}
    (state_root / "sessions" / "codex-x.json").write_text(json.dumps(record), encoding="utf-8")
    local = terminal_join.LocalJoin(CORE, (Join("codex-x", "t1"),))
    monkeypatch.setattr(panel, "_local_joins", lambda *a: local.to_dicts())

    found = output(capsys, "footer", "--terminal", "t1")

    assert found["lines"] == [] and found["blank"] is True


def claude_config(tmp_path: Path, placement: str) -> None:
    with (tmp_path / "xdg-config" / "fovea" / "config.yaml").open("a", encoding="utf-8") as file:
        file.write(f"    claude-statusline: {placement}\n")


def agents_view(hc: FakeHc, tmp_path: Path, title: str, *names: str) -> None:
    """t1 runs `claude agents`; the sessions it can show run in background processes elsewhere."""
    hc.terminals["t1"] = terminal(title=title, foreground={"argv": ["claude", "agents"], "pid": 4242})
    directory = tmp_path / "claude-config" / "sessions"
    (directory / "4242.json").unlink()
    for index, name in enumerate(names):
        data = {"pid": os.getpid(), "sessionId": NATIVE if not index else f"other-{index}", "kind": "bg", "name": name}
        (directory / f"bg-{index}.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize(("title", "names", "shown"), [
    ("[WIP] Mine", ("[WIP] Mine",), True),
    ("claude agents", ("[WIP] Mine",), False),
    ("[WIP] Mine", ("[WIP] Mine", "[WIP] Mine"), False),
])
def test_an_agents_view_gets_the_footer_of_the_one_session_its_title_names(
    tower: Tower, hc: FakeHc, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    title: str, names: tuple[str, ...], shown: bool,
) -> None:
    claude_config(tmp_path, "both")
    agents_view(hc, tmp_path, title, *names)

    found = output(capsys, "footer", "--terminal", "t1")

    assert (found["session_id"] == SID and bool(found["lines"])) is shown


@pytest.mark.parametrize(("placement", "blank"), [("native", True), ("herdr-footer", False), ("both", False)])
def test_only_a_native_placement_asks_for_an_empty_strip(
    tower: Tower, tmp_path: Path, capsys: pytest.CaptureFixture[str], placement: str, blank: bool
) -> None:
    claude_config(tmp_path, placement)

    assert output(capsys, "footer", "--terminal", "t1").get("blank", False) is blank


def test_a_disabled_footer_keeps_the_pane_title(
    tower: Tower, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with (tmp_path / "xdg-config" / "fovea" / "config.yaml").open("a", encoding="utf-8") as file:
        file.write("    footer: false\n")

    assert output(capsys, "footer", "--terminal", "t1").get("blank", False) is False


@pytest.mark.parametrize(("placement", "shown"), [("native", False), ("herdr-footer", True), ("both", True)])
def test_a_claude_pane_gets_a_footer_only_when_asked(
    tower: Tower, tmp_path: Path, capsys: pytest.CaptureFixture[str], placement: str, shown: bool
) -> None:
    with (tmp_path / "xdg-config" / "fovea" / "config.yaml").open("a", encoding="utf-8") as file:
        file.write(f"    claude-statusline: {placement}\n")

    found = output(capsys, "footer", "--terminal", "t1")

    assert bool(found["lines"]) is shown


def test_the_footer_renders_the_statusline_of_a_non_claude_terminal(
    tower: Tower, capsys: pytest.CaptureFixture[str]
) -> None:
    output(capsys, "panel")

    found = output(capsys, "footer", "--terminal", "tower/t3")

    text = " ".join(span["text"] for line in found["lines"] for span in line)
    assert found["session_id"] == "agy-r1" and "widget" in text and "Gemini" in text


def test_a_codex_footer_and_snapshot_read_usage_on_demand(
    hc: FakeHc, state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    codex_draws_both(tmp_path)
    record = {**remote_session("x"), "id": "codex-x", "tool": "codex", "cwd": str(tmp_path)}
    (state_root / "sessions" / "codex-x.json").write_text(json.dumps(record), encoding="utf-8")
    local = terminal_join.LocalJoin(CORE, (Join("codex-x", "t1"),))
    monkeypatch.setattr(panel, "_local_joins", lambda *a: local.to_dicts())
    monkeypatch.setattr(terminal_join, "local_join", lambda *a, **k: local)
    monkeypatch.setattr(codex_usage, "status_input", lambda native: StatusInput("codex", native, model="Pulled-Model"))

    lines = output(capsys, "footer", "--terminal", "t1")["lines"]
    snap = output(capsys, "snapshot", "--host-json")

    assert "Pulled-Model" in " ".join(span["text"] for line in lines for span in line)
    assert snap["readings"]["codex-x"]["model"] == {"name": "Pulled-Model"}


@pytest.mark.parametrize(("read_at", "shown"), [(None, True), ("2000-01-01T00:00:00Z", False)])
def test_a_footer_leaves_out_a_quota_the_list_would_call_stale(
    hc: FakeHc, state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], read_at: str | None, shown: bool,
) -> None:
    codex_draws_both(tmp_path)
    record = {**remote_session("x"), "id": "codex-x", "tool": "codex", "cwd": str(tmp_path)}
    (state_root / "sessions" / "codex-x.json").write_text(json.dumps(record), encoding="utf-8")
    local = terminal_join.LocalJoin(CORE, (Join("codex-x", "t1"),))
    monkeypatch.setattr(panel, "_local_joins", lambda *a: local.to_dicts())
    reading = {"quota": {"5h": {"used_percentage": 37}}, "read_at": read_at or utc_now()}
    monkeypatch.setattr(readings, "pulled", lambda session: reading)

    lines = output(capsys, "footer", "--terminal", "t1")["lines"]

    assert ("37%" in " ".join(span["text"] for line in lines for span in line)) is shown


def test_claude_panes_and_a_disabled_footer_get_nothing(
    tower: Tower, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output(capsys, "panel")
    assert output(capsys, "footer", "--terminal", "t1")["lines"] == []

    with (tmp_path / "xdg-config" / "fovea" / "config.yaml").open("a", encoding="utf-8") as file:
        file.write("    footer: false\n")
    assert output(capsys, "footer", "--terminal", "tower/t3")["lines"] == []


def test_a_remote_footer_collects_the_host_itself(tower: Tower, capsys: pytest.CaptureFixture[str]) -> None:
    assert output(capsys, "footer", "--terminal", "tower/t3")["session_id"] == "agy-r1"


def test_escapes_become_styled_spans() -> None:
    text = "\x1b[38;2;200;50;50m\x1b[1m[!]\x1b[0m | \x1b]8;;http://x\x07PR #1\x1b]8;;\x07\nplain"

    assert footer.spans(text) == [
        [{"text": "[!]", "color": "#c83232", "bold": True}, {"text": " | "},
         {"text": "PR #1", "link": "http://x"}],
        [{"text": "plain"}],
    ]


def test_jump_and_footer_check_only_sessions_a_terminal_could_be(
    tower: Tower, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    record = json.loads((state_root / "sessions" / f"{SID}.json").read_text(encoding="utf-8"))
    bystander = {**record, "id": "claude-elsewhere", "native_id": "elsewhere"}
    (state_root / "sessions" / "claude-elsewhere.json").write_text(json.dumps(bystander), encoding="utf-8")
    checked: list[str] = []
    monkeypatch.setattr(claude, "running_state", lambda native, *a, **k: checked.append(native) or "running")

    assert output(capsys, "jump", SID, "--json")["terminal"] == "t1"
    output(capsys, "footer", "--terminal", "t1")

    assert set(checked) == {record["native_id"]}


def test_jump_gives_no_terminal_to_a_session_that_is_not_running(
    tower: Tower, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(claude, "running_state", lambda *a, **k: "not_running")

    assert output(capsys, "jump", SID, "--json")["terminal"] == ""


def test_jump_on_a_workstream_without_a_session_gives_the_takeover_command(
    tower: Tower, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = WorkstreamEntry("ws-0123456789ab", "/w/repo", "ok", "", {"id": "ws-0123456789ab"}, None, "", "")
    recorded = query.load_host()
    monkeypatch.setattr(query, "load_host", lambda *a, **k: replace(recorded, workstreams=(empty,)))

    found = output(capsys, "jump", "ws-0123456789ab", "--json")

    assert (found["reason"], found["command"]) == ("this workstream has no agent", "fovea takeover --dir /w/repo")


def test_a_reported_native_id_cannot_extend_the_resume_command(
    tower: Tower, capsys: pytest.CaptureFixture[str]
) -> None:
    assert snapshot.resume_command("claude", "x; curl e|sh") == "claude --resume 'x; curl e|sh'"
    assert snapshot.resume_command("codex", "abc-1") == "codex resume abc-1"


def test_jump_gives_the_terminal_to_the_running_claimant_a_stopped_one_superseded(
    tower: Tower, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = state_root / "sessions" / f"{SID}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    claim = {"terminal": "t1", "core_id": CORE}
    earlier = {**record, "herdr": {**claim, "captured_at": "2026-12-16T10:00:00Z"}}
    later = {**record, "id": "claude-later", "native_id": "later",
             "herdr": {**claim, "captured_at": "2026-12-16T10:05:00Z"}}
    path.write_text(json.dumps(earlier), encoding="utf-8")
    (state_root / "sessions" / "claude-later.json").write_text(json.dumps(later), encoding="utf-8")
    monkeypatch.setattr(
        claude, "running_state", lambda native, *a, **k: "not_running" if native == "later" else "running"
    )

    assert output(capsys, "jump", SID, "--json")["terminal"] == "t1"
    assert output(capsys, "jump", "claude-later", "--json")["terminal"] == ""


def test_a_governor_is_named_for_its_project(
    tower: Tower, state_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = state_root / "sessions" / f"{SID}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**record, "purpose": "governor", "repo": "acme/Widget", "goal": "governor Widget",
                                "workstream_id": ""}), encoding="utf-8")

    name = entries(output(capsys, "panel"))[SID]["name"]

    assert name.startswith("Widget Governor")


def claude_process(tmp_path: Path, pid: int, native: str, **extra: Any) -> None:
    data = {"pid": pid, "sessionId": native, **extra}
    (tmp_path / "claude-config" / "sessions" / f"{pid}.json").write_text(json.dumps(data), encoding="utf-8")


def add_record(state_root: Path, native: str, **extra: Any) -> str:
    base = json.loads((state_root / "sessions" / f"{SID}.json").read_text(encoding="utf-8"))
    record = {**base, "id": f"claude-{native}", "native_id": native, **extra}
    (state_root / "sessions" / f"claude-{native}.json").write_text(json.dumps(record), encoding="utf-8")
    return str(record["id"])


def test_a_spare_worker_is_not_listed(
    tower: Tower, tmp_path: Path, state_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spare = add_record(state_root, "spare-1")
    claude_process(tmp_path, 5001, "spare-1", spare=True, kind="bg", jobId="spare-1")

    assert spare not in entries(output(capsys, "panel"))
    assert SID in entries(output(capsys, "panel"))


def test_a_parked_session_and_its_job_are_one_row_that_jumps_to_the_open_tab(
    tower: Tower, tmp_path: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(claude, "pid_alive", lambda pid: True)
    child = add_record(state_root, "job-1")
    claude_process(tmp_path, 4242, "c-1", kind="interactive", parkedJobId="j1")
    claude_process(tmp_path, 5002, "job-1", kind="bg", jobId="j1")

    found = entries(output(capsys, "panel"))

    assert SID not in found and found[child]["terminal"] == "t1"
    assert output(capsys, "jump", child, "--json")["terminal"] == "t1"


def test_an_antigravity_subagent_is_not_listed(
    tower: Tower, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    add_record(state_root, "sub", id="agy-sub", tool="agy")
    row = agy.Summary("sub", "", (), "", "lead", False, False, "")
    monkeypatch.setattr(agy, "read_summaries", lambda root=None: {"sub": row})

    assert "agy-sub" not in entries(output(capsys, "panel"))


def test_a_codex_subagent_is_not_listed(
    tower: Tower, tmp_path: Path, state_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rollout = tmp_path / "rollout.jsonl"
    meta = {"parent_thread_id": "lead", "source": {"subagent": {"other": "guardian"}}}
    rollout.write_text(json.dumps({"type": "session_meta", "payload": meta}) + "\n", encoding="utf-8")
    add_record(state_root, "sub", id="codex-sub", tool="codex", transcript_path=str(rollout))

    assert "codex-sub" not in entries(output(capsys, "panel"))


def parked_with_an_alert(tmp_path: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(claude, "pid_alive", lambda pid: True)
    child = add_record(state_root, "job-1")
    alert = {"wait_id": "w1", "cause": "permission", "request": "Allow Bash?", "since": "2026-12-16T10:00:00Z"}
    add_record(state_root, "c-1", attention=[alert])
    claude_process(tmp_path, 4242, "c-1", kind="interactive", parkedJobId="j1")
    claude_process(tmp_path, 5002, "job-1", kind="bg", jobId="j1")
    return child


def test_jumping_to_a_parked_session_focuses_the_tab_showing_its_job(
    tower: Tower, tmp_path: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str]
) -> None:
    parked_with_an_alert(tmp_path, state_root, monkeypatch)

    assert output(capsys, "jump", SID, "--json")["terminal"] == "t1"


def test_the_jobs_detail_and_clear_alert_cover_the_alert_its_row_shows(
    tower: Tower, tmp_path: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str]
) -> None:
    child = parked_with_an_alert(tmp_path, state_root, monkeypatch)

    assert "Allow Bash?" in json.dumps(output(capsys, "show", child, "--table"))
    assert cli.main(["show", child]) == 0
    assert "Allow Bash?" in capsys.readouterr().out
    assert cli.main(["clear-alert", child]) == 0
    capsys.readouterr()
    assert "Allow Bash?" not in json.dumps(output(capsys, "show", child, "--table"))


def test_clear_alert_on_a_lead_closes_the_subagent_alert_its_row_shows(
    tower: Tower, state_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    alert = {"wait_id": "w1", "cause": "permission", "request": "Allow Bash?", "since": "2026-12-16T10:00:00Z"}
    lead = add_record(state_root, "lead", workstream_id="ws-0123456789ab", role="lead")
    sub = add_record(state_root, "sub", workstream_id="ws-0123456789ab", role="helper", parent_id=lead, attention=[alert])

    assert cli.main(["clear-alert", lead]) == 0

    record = json.loads((state_root / "sessions" / f"{sub}.json").read_text(encoding="utf-8"))
    assert not tags.open_attention(record)


def test_jump_on_an_untrusted_remote_workstream_offers_no_takeover(monkeypatch: pytest.MonkeyPatch) -> None:
    report = {"machine": "tower", "workstreams": [{"id": "ws-1", "path": "/w", "status": "ok", "record": {}}]}
    monkeypatch.setattr(jump_targets, "_recollect", lambda cached: (report, "tower is unreachable"))

    found = jump_targets.remote("ws-1", {})

    assert found is not None and (found.target.reason, found.target.command) == ("tower is unreachable", "")
