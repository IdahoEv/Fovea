"""Single-host `fovea list`, `fovea show`, and `fovea snapshot --host-json` fixtures (ADR-0001 E8, ADR-0003 B10)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from conftest import git
from fovea import cli
from fovea.adapters.forge import github as forge
from fovea.commands import discovery, pr_cache, show_scope
from fovea.commands.settings_resolver import SettingsResolver
from fovea.contracts import AgentSessionFacts, PrStatus
from fovea.lifecycle import attention, reviews
from fovea.lifecycle import pr as pr_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record.query import HostState

ENV = LifecycleEnv()


@pytest.fixture
def running(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Controls the local running check: session id -> state (default unknown)."""
    states: dict[str, str] = {}

    def fake_running_check(caller_session_id: str = "", *_: Any) -> Any:
        return lambda rec: states.get(str(rec.get("id")), "unknown")

    monkeypatch.setattr("fovea.commands.runtime.running_check", fake_running_check)
    return states


def add_worktree(repo: Path, tmp_path: Path, branch: str) -> Path:
    wt = tmp_path / branch
    git(repo, "worktree", "add", "-q", "-b", branch, str(wt))
    return wt


def make_ws(wt: Path, ticket: str, slug: str) -> dict[str, Any]:
    return workstream_lc.create(
        wt, slug=slug, tickets=[{"provider": "github", "id": ticket, "title": slug.title()}],
        branch=wt.name, origin="ticket", env=ENV,
    )


def launch(wt: Path, tool: str, native: str, ws_id: str, role: str = "lead", activity: str = "working") -> str:
    session_lc.prepare_launch(wt, tool=tool, workstream_id=ws_id, role=role, purpose="implement", env=ENV)
    result = session_lc.start_from_pending(AgentSessionFacts(tool=tool, native_id=native, cwd=str(wt)), env=ENV)
    session_lc.set_activity(result.record["id"], activity, env=ENV)
    return str(result.record["id"])


def standalone(tool: str, native: str, cwd: Path, purpose: str) -> str:
    sid = session_lc.start(AgentSessionFacts(tool=tool, native_id=native, cwd=str(cwd)), env=ENV).record["id"]
    session_lc.set_purpose(sid, purpose, source="user", env=ENV)
    session_lc.set_activity(sid, "idle", env=ENV)
    return str(sid)


def run_cli(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    rc = cli.main(list(args))
    out = capsys.readouterr()
    return rc, out.out + out.err


def list_json(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    rc, out = run_cli(capsys, "list", "--json")
    assert rc == 0
    return list(json.loads(out)["entries"])


@pytest.fixture
def two_agents(state_root: Path, repo: Path, tmp_path: Path, running: dict[str, str]) -> dict[str, Any]:
    wt_a = add_worktree(repo, tmp_path, "Is7-add-widget")
    wt_b = add_worktree(repo, tmp_path, "Is8-fix-login")
    ws_a = make_ws(wt_a, "7", "add widget")
    ws_b = make_ws(wt_b, "8", "fix login")
    sid_a = launch(wt_a, "claude", "c-a", ws_a["id"])
    sid_b = launch(wt_b, "opencode", "ses_b", ws_b["id"], activity="idle")
    running.update({sid_a: "running", sid_b: "running"})
    return {"wt_a": wt_a, "wt_b": wt_b, "ws_a": ws_a, "ws_b": ws_b, "sid_a": sid_a, "sid_b": sid_b}


def write_user_config(tmp_path: Path, text: str) -> None:
    path = tmp_path / "xdg-config" / "fovea" / "config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_show_header_and_list_row_follow_the_template_settings(
    two_agents: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_config(
        tmp_path,
        'ui:\n  templates:\n    simple_list: "TITLE {goal}"\n    list_row: ["{ticket}", "{goal}"]\n',
    )
    rc, out = run_cli(capsys, "show", two_agents["ws_a"]["id"])
    assert rc == 0 and out.splitlines()[0] == "≋ TITLE add widget"
    rc, text = run_cli(capsys, "list")
    assert rc == 0 and "Is7" in text.splitlines()[0] and "add widget" in text.splitlines()[0]


def test_invalid_templates_warn_without_breaking_list_or_show(
    two_agents: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_user_config(tmp_path, "ui:\n  templates:\n    simple_list: {}\n    list_row: {}\n")
    rc, out = run_cli(capsys, "show", two_agents["ws_a"]["id"])
    assert rc == 0 and "warning: ui.templates.simple_list" in out and "≋ Is7 add widget" in out
    rc, text = run_cli(capsys, "list")
    assert rc == 0 and "warning: ui.templates.list_row" in text and "add widget" in text


def test_show_on_an_unreadable_workstream_keeps_repo_templates_and_quota_warning(
    two_agents: dict[str, Any], state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from fovea.record.schema import utc_now

    write_user_config(tmp_path, "ui:\n  quota_warning:\n    claude: 80\n")
    wt_a = Path(two_agents["wt_a"])
    (wt_a / ".fovea").mkdir(exist_ok=True)
    (wt_a / ".fovea" / "config.yaml").write_text(
        'ui:\n  templates:\n    simple_list: "TITLE {goal}"\n',
        encoding="utf-8",
    )
    (wt_a / ".workstream.json").write_text("{not json", encoding="utf-8")
    readings = state_root / "readings"
    readings.mkdir(parents=True, exist_ok=True)
    (readings / f"{two_agents['sid_a']}.json").write_text(
        json.dumps({
            "read_at": utc_now(), "tool": "claude", "session_id": two_agents["sid_a"],
            "quota": {"5h": {"used_percentage": 96}, "7d": {"used_percentage": 10}},
        }),
        encoding="utf-8",
    )
    rc, out = run_cli(capsys, "show", two_agents["sid_a"])
    assert rc == 0 and out.splitlines()[0].startswith("◇ TITLE ")
    assert "[!] quota:" in out and "96%" in out


def test_empty_state(state_root: Path, running: dict[str, str], capsys: pytest.CaptureFixture[str]) -> None:
    assert list_json(capsys) == []
    rc, out = run_cli(capsys, "list")
    assert rc == 0 and "No open workstreams" in out


def test_two_agent_workstreams_render_agent_ticket_stage_and_activity(
    two_agents: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    reviews.set_stage(two_agents["wt_a"], "wip", env=ENV)
    entries = list_json(capsys)
    by_ws = {e["workstream_id"]: e for e in entries}
    a = by_ws[two_agents["ws_a"]["id"]]
    b = by_ws[two_agents["ws_b"]["id"]]
    assert (a["kind"], a["glyph"], a["agent"], a["name"], a["tags"], a["status"]) == (
        "workstream", "≋", "claude", "Is7 add widget", ["WIP"], "working",
    )
    assert (b["agent"], b["name"], b["tags"], b["status"]) == ("opencode", "Is8 fix login", ["PLAN"], "idle")
    assert [e["workstream_id"] for e in entries] == [two_agents["ws_a"]["id"], two_agents["ws_b"]["id"]]

    rc, text = run_cli(capsys, "list")
    assert rc == 0
    first, second = text.splitlines()[:2]
    assert first.startswith("≋  claude") and "Is7" in first and "[WIP]" in first and "working" in first
    assert second.startswith("≋  opencode") and "Is8" in second and "[PLAN]" in second and "idle" in second


def test_list_header_aligns_columns_with_rows(
    two_agents: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = run_cli(capsys, "list", "--header")
    assert rc == 0
    header, *lines = out.splitlines()
    assert header.startswith("   agent")
    assert header.split() == ["agent", "id", "ticket", "tags", "status", "memory", "goal"]
    a_line = next(line for line in lines if two_agents["ws_a"]["id"] in line)
    assert a_line.index(two_agents["ws_a"]["id"]) == header.index("id")
    assert a_line.index("working") == header.index("status")
    assert a_line.index("add widget") == header.index("goal")
    assert json.loads(run_cli(capsys, "list", "--header", "--json")[1])["entries"]


def test_attention_on_one_session_flags_only_its_row_and_sorts_first(
    two_agents: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    before = {e["workstream_id"]: e for e in list_json(capsys)}
    attention.raise_session(two_agents["sid_b"], cause="question", request="Use Postgres?", env=ENV)
    after = list_json(capsys)
    assert after[0]["workstream_id"] == two_agents["ws_b"]["id"]
    assert after[0]["tags"][0] == "!" and after[0]["group"] == 1
    assert after[0]["alerts"][0]["cause"] == "question" and after[0]["alerts"][0]["request"] == "Use Postgres?"
    other = next(e for e in after if e["workstream_id"] == two_agents["ws_a"]["id"])
    assert other == before[two_agents["ws_a"]["id"]]

    rc, text = run_cli(capsys, "list")
    assert 'question "Use Postgres?"' in text.splitlines()[0]

    session_lc.reconcile(two_agents["sid_b"], env=ENV, clear_attention=True, activity="idle")
    cleared = {e["workstream_id"]: e for e in list_json(capsys)}
    assert cleared[two_agents["ws_a"]["id"]] == before[two_agents["ws_a"]["id"]]
    assert "!" not in cleared[two_agents["ws_b"]["id"]]["tags"]


def test_list_clips_long_alert_text_but_show_and_json_keep_it(
    two_agents: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    question = "PR #14 conflicts with main: " + "resolve the README merge and re-review " * 4 + "before landing?"
    attention.raise_session(two_agents["sid_b"], cause="question", request=question, env=ENV)

    rc, text = run_cli(capsys, "list")
    shown = text.splitlines()[0].split('question "', 1)[1].split('"', 1)[0]
    assert len(shown) <= 80 and shown.endswith("…") and question.startswith(shown[:-1])
    assert list_json(capsys)[0]["alerts"][0]["request"] == question
    rc, text = run_cli(capsys, "show", two_agents["ws_b"]["id"])
    assert question in text


def github_open_and_clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        pr_cache, "fetch_status",
        lambda repo, number: PrStatus(number=number, state="open", checks="passing", approval="approved",
                                      conflicts="clean"),
    )


def accepted_with_pr(wt: Path) -> None:
    for source, reviewer in (("local", ""), ("github", "copilot")):
        reviews.transition(wt, source, "start", env=ENV, reviewer=reviewer)
        reviews.transition(wt, source, "accept", env=ENV, reviewer=reviewer)
    pr_lc.record_pr(wt, number=11, state="open", env=ENV)


def test_unavailable_github_cannot_make_a_workstream_ready(
    two_agents: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    accepted_with_pr(two_agents["wt_a"])
    ws_id = two_agents["ws_a"]["id"]
    entry = next(e for e in list_json(capsys) if e["workstream_id"] == ws_id)
    assert not entry["ready_to_merge"] and "!" not in entry["tags"]
    assert entry["remaining"] == ["GitHub refresh failed (GitHub is offline in tests); never read"]

    github_open_and_clean(monkeypatch)
    assert run_cli(capsys, "refresh")[0] == 0
    assert next(e for e in list_json(capsys) if e["workstream_id"] == ws_id)["ready_to_merge"]

    def offline(repo: str, number: int) -> PrStatus:
        raise forge.ForgeError("gh pr view failed: offline")

    monkeypatch.setattr(pr_cache, "fetch_status", offline)
    assert run_cli(capsys, "refresh")[0] == 1
    entry = next(e for e in list_json(capsys) if e["workstream_id"] == ws_id)
    assert not entry["ready_to_merge"] and entry["group"] != 3 and "!" not in entry["tags"]
    assert entry["remaining"][0].startswith("GitHub refresh failed (gh pr view failed: offline); last read ")
    rc, text = run_cli(capsys, "list", "--no-refresh")
    assert "remains: GitHub refresh failed" in text
    rc, text = run_cli(capsys, "show", ws_id)
    assert "github: refresh failed (gh pr view failed: offline); open, checks passing" in text


def test_ready_raises_its_flag_with_no_agent_running(
    two_agents: dict[str, Any], running: dict[str, str], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github_open_and_clean(monkeypatch)
    accepted_with_pr(two_agents["wt_a"])
    session_lc.end(two_agents["sid_a"], reason="exit", env=ENV, destroy_unlinked=False)
    running[two_agents["sid_a"]] = "not_running"
    entry = next(e for e in list_json(capsys) if e["workstream_id"] == two_agents["ws_a"]["id"])
    assert (entry["agent"], entry["status"]) == ("", "ended")
    assert entry["ready_to_merge"] and entry["group"] == 3 and entry["tags"][0] == "!"


def test_urgency_groups_and_ready_to_merge(
    two_agents: dict[str, Any], state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    github_open_and_clean(monkeypatch)
    wt_a, wt_b = two_agents["wt_a"], two_agents["wt_b"]
    for source, reviewer in (("local", ""), ("github", "copilot")):
        reviews.transition(wt_a, source, "start", env=ENV, reviewer=reviewer)
        reviews.transition(wt_a, source, "accept", env=ENV, reviewer=reviewer)
    pr_lc.record_pr(wt_a, number=11, state="open", env=ENV)
    attention.raise_workstream(wt_b, cause="review-stalled", request="bot silent", env=ENV)
    attention.raise_session(two_agents["sid_a"], cause="permission", request="Allow Bash?", env=ENV)

    entries = list_json(capsys)
    assert [e["group"] for e in entries] == [1, 2]
    attention.clear_session(two_agents["sid_a"], cleared_by="reply", resolution="approved", env=ENV)
    entries = list_json(capsys)
    ready = next(e for e in entries if e["workstream_id"] == two_agents["ws_a"]["id"])
    assert ready["ready_to_merge"] and ready["group"] == 3 and ready["tags"] == ["!", "L1✓ G1✓", "PR"]
    assert [e["group"] for e in entries] == [2, 3]


def test_required_condition_without_cached_result_is_not_ready(
    two_agents: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    wt_a = two_agents["wt_a"]
    for source, reviewer in (("local", ""), ("github", "copilot")):
        reviews.transition(wt_a, source, "start", env=ENV, reviewer=reviewer)
        reviews.transition(wt_a, source, "accept", env=ENV, reviewer=reviewer)
    pr_lc.record_pr(wt_a, number=11, state="open", env=ENV)
    (wt_a / ".fovea").mkdir()
    (wt_a / ".fovea" / "config.yaml").write_text("merge:\n  conditions:\n    checks:\n      required: true\n")
    entry = next(e for e in list_json(capsys) if e["workstream_id"] == two_agents["ws_a"]["id"])
    assert not entry["ready_to_merge"]


def test_standalone_governor_and_talk_sessions_and_unknown_status(
    state_root: Path, repo: Path, running: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    gov = standalone("claude", "gov", repo, "governor")
    talk = standalone("opencode", "ses_talk", repo, "talk")
    gone = standalone("claude", "gone", repo, "talk")
    running.update({gov: "running", talk: "unknown", gone: "not_running"})
    entries = {e["session_id"]: e for e in list_json(capsys)}
    assert set(entries) == {gov, talk}
    assert (entries[gov]["kind"], entries[gov]["glyph"], entries[gov]["agent"], entries[gov]["status"]) == (
        "standalone", "◇", "claude", "idle",
    )
    assert entries[talk]["tags"] == ["TALK"]
    assert entries[talk]["agent"] == "opencode?" and entries[talk]["status"] == "unknown"
    assert entries[talk]["last_activity"].startswith("idle")


def test_standalone_session_in_a_removed_directory_is_hidden_unless_flagged(
    state_root: Path, tmp_path: Path, running: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    gone = tmp_path / "removed-worktree"
    gone.mkdir()
    sid = standalone("opencode", "ses_left", gone, "implement")
    running[sid] = "unknown"
    assert [e["session_id"] for e in list_json(capsys)] == [sid]

    gone.rmdir()
    assert list_json(capsys) == []
    attention.raise_session(sid, cause="question", request="still there?", env=ENV)
    assert [e["session_id"] for e in list_json(capsys)] == [sid]


def test_finished_session_keeps_its_row_name_after_changing_directory(
    two_agents: dict[str, Any], tmp_path: Path, running: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    sid = two_agents["sid_a"]
    session_lc.release_for_close(
        two_agents["ws_a"]["id"], outcome="finished", running_check=lambda r: "running", env=ENV
    )
    shutil.rmtree(two_agents["wt_a"])
    elsewhere = tmp_path / "subagents"
    elsewhere.mkdir()
    session_lc.start(AgentSessionFacts(tool="claude", native_id="c-a", cwd=str(elsewhere)), env=ENV)

    entry = next(e for e in list_json(capsys) if e["session_id"] == sid)
    assert entry["kind"] == "standalone" and entry["name"] == "implement Is7-add-widget"
    assert entry["path"] == str(elsewhere)


def test_list_filters_groups_and_fits_from_the_local_snapshot(
    two_agents: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = run_cli(capsys, "snapshot", "--host-json")
    host_id = json.loads(out)["host_id"]
    entries = list_json(capsys)
    assert {(e["project"], e["host"]) for e in entries} == {("acme/widget", host_id[:8])}

    rc, text = run_cli(capsys, "list", "--project", "acme/widget", "--group-by", "project", "--width", "40")
    lines = text.splitlines()
    assert rc == 0 and lines[0] == "acme/widget (2)" and max(len(line) for line in lines) <= 40
    rc, text = run_cli(capsys, "list", "--host", host_id[:4])
    assert "Is7" in text and "add widget" in text
    for flag, value in (("--project", "acme/other"), ("--host", "zzzz")):
        rc, text = run_cli(capsys, "list", flag, value)
        assert rc == 0 and "No open workstreams" in text


def test_helpers_collapse_unless_flagged(
    two_agents: dict[str, Any], running: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    helper = launch(two_agents["wt_a"], "opencode", "ses_help", two_agents["ws_a"]["id"], role="helper")
    running[helper] = "unknown"
    rc, text = run_cli(capsys, "list")
    assert "(+1 helper)" in text and "↳" not in text
    attention.raise_session(helper, cause="question", request="which file?", env=ENV)
    rc, text = run_cli(capsys, "list")
    lines = text.splitlines()
    assert lines[0].startswith("≋") and "[!]" in lines[0]
    assert lines[1].startswith("  ↳") and "which file?" in lines[1]


def test_missing_and_unreadable_worktrees(
    two_agents: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    shutil.rmtree(two_agents["wt_b"])
    (two_agents["wt_a"] / ".workstream.json").write_text("{not json", encoding="utf-8")
    entries = {e["workstream_id"]: e for e in list_json(capsys)}
    assert entries[two_agents["ws_b"]["id"]]["status"] == "gone"
    assert entries[two_agents["ws_a"]["id"]]["status"] == "unreadable"
    assert all(e["group"] == 8 for e in entries.values())


def test_show_resolves_workstream_session_ticket_and_current_worktree(
    two_agents: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    ws_a = two_agents["ws_a"]
    rc, out = run_cli(capsys, "show", ws_a["id"], "--json")
    detail = json.loads(out)
    assert rc == 0 and detail["id"] == ws_a["id"] and detail["name"] == "Is7 add widget"
    [lead] = detail["sessions"]
    assert lead["id"] == two_agents["sid_a"] and lead["role"] == "lead"
    assert lead["resume"] == "claude --resume c-a" and lead["has_reading"] is False

    for ident in ("7", "Is7", "github#7"):
        rc, out = run_cli(capsys, "show", ident, "--json")
        assert rc == 0 and json.loads(out)["id"] == ws_a["id"]

    rc, out = run_cli(capsys, "show", two_agents["sid_b"], "--json")
    session = json.loads(out)
    assert session["id"] == two_agents["sid_b"] and session["resume"] == "opencode --session ses_b"
    assert session["has_reading"] is False and session["workstream"]["id"] == two_agents["ws_b"]["id"]

    rc, out = run_cli(capsys, "show", "--dir", str(two_agents["wt_b"]))
    assert rc == 0 and "≋ [PLAN] Is8 fix login" in out and "opencode --session ses_b" in out

    rc, out = run_cli(capsys, "show", "999")
    assert rc == 1 and "no workstream or session" in out


def test_snapshot_host_json_shape(two_agents: dict[str, Any], state_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run_cli(capsys, "snapshot", "--host-json")
    snap = json.loads(out)
    assert rc == 0
    assert list(snap) == [
        "schema_version", "host_id", "read_at", "sessions", "running_checks", "workstreams", "readings",
        "unlinked_worktrees", "projects", "joins",
    ]
    assert snap["schema_version"] == 0 and len(snap["host_id"]) == 32
    assert {s["id"] for s in snap["sessions"]} == {two_agents["sid_a"], two_agents["sid_b"]}
    assert {c["state"] for c in snap["running_checks"]} == {"running"}
    assert {w["id"] for w in snap["workstreams"]} == {two_agents["ws_a"]["id"], two_agents["ws_b"]["id"]}
    host = json.loads((state_root / "telemetry" / "host.json").read_text(encoding="utf-8"))
    assert snap["host_id"] == host["host_id"]


def test_corrupt_index_entry_is_listed_as_unreadable(
    two_agents: dict[str, Any], state_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (state_root / "open" / "ws-deadbeef0000.json").write_text("{", encoding="utf-8")
    entries = {e["workstream_id"]: e for e in list_json(capsys)}
    assert entries["ws-deadbeef0000"]["status"] == "unreadable"
    assert two_agents["ws_a"]["id"] in entries


def test_show_unindexed_worktree_with_corrupt_record_fails_cleanly(
    state_root: Path, repo: Path, tmp_path: Path, running: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    wt = add_worktree(repo, tmp_path, "Is9-broken")
    (wt / ".workstream.json").write_text("{", encoding="utf-8")
    rc, out = run_cli(capsys, "show", "--dir", str(wt))
    assert rc == 1 and "unreadable workstream record" in out


def test_show_does_not_match_title_words_without_a_ticket_key(
    state_root: Path, repo: Path, tmp_path: Path, running: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    wt = add_worktree(repo, tmp_path, "no-ticket")
    workstream_lc.create(wt, slug="fix login", tickets=[], branch=wt.name, origin="ticket", env=ENV)
    rc, out = run_cli(capsys, "show", "fix")
    assert rc == 1 and "no workstream or session" in out


def test_ended_sessions_are_not_probed(
    two_agents: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session_lc.end(two_agents["sid_b"], reason="exit", env=ENV, destroy_unlinked=False)
    probed: list[str] = []

    def check_factory(caller: str = "", *_: Any) -> Any:
        def check(rec: dict[str, Any]) -> str:
            probed.append(str(rec.get("id")))
            return "running"

        return check

    monkeypatch.setattr("fovea.commands.runtime.running_check", check_factory)
    list_json(capsys)
    assert probed == [two_agents["sid_a"]]


@pytest.mark.parametrize("command", [("list", "--json"), ("panel", "--no-refresh")])
def test_lists_do_not_check_opencode_sessions_they_would_hide(
    state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    command: tuple[str, ...],
) -> None:
    folder = tmp_path / "removed-worktree"
    folder.mkdir()
    hidden, flagged, read = (standalone("opencode", n, folder, "implement") for n in ("ses_h", "ses_f", "ses_r"))
    other = standalone("codex", "thread", folder, "implement")
    folder.rmdir()
    attention.raise_session(flagged, cause="question", request="still there?", env=ENV)
    (state_root / "readings").mkdir(parents=True, exist_ok=True)
    (state_root / "readings" / f"{read}.json").write_text(json.dumps({"tool": "opencode"}), encoding="utf-8")
    probed: list[str] = []
    monkeypatch.setattr(
        "fovea.commands.runtime.running_check",
        lambda *_: lambda rec: probed.append(str(rec["id"])) or "unknown",
    )

    rc, out = run_cli(capsys, *command)
    assert rc == 0 and flagged in out and hidden not in out
    assert sorted(probed) == sorted([flagged, read, other])

    probed.clear()
    assert run_cli(capsys, "snapshot", "--host-json")[0] == 0
    assert hidden in probed


def test_show_session_json_includes_transcript_path(
    state_root: Path, repo: Path, tmp_path: Path, running: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    sid = session_lc.start(
        AgentSessionFacts(tool="claude", native_id="c-t", cwd=str(repo), transcript_path="/t/c-t.jsonl"), env=ENV
    ).record["id"]
    rc, out = run_cli(capsys, "show", sid, "--json")
    assert rc == 0 and json.loads(out)["transcript_path"] == "/t/c-t.jsonl"


def test_default_show_title_includes_session_memory(
    state_root: Path, repo: Path, running: dict[str, str],
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from fovea.contracts import MemorySample

    sid = str(session_lc.start(
        AgentSessionFacts(tool="claude", native_id="c-default-mem", cwd=str(repo), pid=4321), env=ENV
    ).record["id"])
    session_lc.set_purpose(sid, "default memory", source="user", env=ENV)
    running[sid] = "running"

    def fake_sample(_sessions: Any, **_kwargs: Any) -> MemorySample:
        return MemorySample(
            pressure_state="ok", available_mb=100, total_agent_rss_mb=630,
            per_session_rss_mb={sid: 630},
        )

    monkeypatch.setattr("fovea.commands.snapshot.host_memory.sample_memory", fake_sample)
    rc, out = run_cli(capsys, "show", sid)
    assert rc == 0 and out.splitlines()[0].endswith("~630 MB")
    rc, text = run_cli(capsys, "list")
    assert rc == 0 and "~630 MB" in text


def test_list_and_show_use_one_memory_sample_per_command(
    two_agents: dict[str, Any], repo: Path, tmp_path: Path, running: dict[str, str],
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from fovea.contracts import MemorySample

    sid = str(
        session_lc.start(
            AgentSessionFacts(
                tool="claude", native_id="c-mem", cwd=str(repo), pid=4321,
                process_started_at="Wed Dec 10 14:23:01 2026",
            ),
            env=ENV,
        ).record["id"]
    )
    session_lc.set_purpose(sid, "governor", source="user", env=ENV)
    running[sid] = "running"
    write_user_config(
        tmp_path,
        'ui:\n  templates:\n    simple_list: "{goal} {memory}"\n'
        '    list_row: ["{agent}", "{memory}", "{goal}"]\n',
    )
    calls: list[list[AgentSessionFacts]] = []

    def fake_sample(sessions: Any, **_kwargs: Any) -> MemorySample:
        calls.append(list(sessions))
        return MemorySample(
            pressure_state="ok", available_mb=100, total_agent_rss_mb=630,
            per_session_rss_mb={sid: 630, two_agents["sid_a"]: 999},
        )

    monkeypatch.setattr("fovea.commands.snapshot.host_memory.sample_memory", fake_sample)

    rc, text = run_cli(capsys, "list")
    assert rc == 0
    lines = text.splitlines()
    standalone_line = next(line for line in lines if "governor" in line)
    assert "~630 MB" in standalone_line
    workstream_lines = [line for line in lines if "add widget" in line or "fix login" in line]
    assert workstream_lines and all("NA" in line and "~630 MB" not in line for line in workstream_lines)
    assert len(calls) == 1
    fact = next(fact for fact in calls[0] if fact.native_id == "c-mem")
    assert (fact.pid, fact.process_started_at, fact.running_state, fact.cwd) == (
        4321, "Wed Dec 10 14:23:01 2026", "running", str(repo),
    )

    calls.clear()
    rc, out = run_cli(capsys, "show", sid)
    assert rc == 0 and out.splitlines()[0].endswith("~630 MB")
    assert len(calls) == 1

    calls.clear()
    rc, out = run_cli(capsys, "show", two_agents["ws_a"]["id"])
    assert rc == 0 and out.splitlines()[0].endswith("NA")
    assert calls == []

    calls.clear()
    rc, out = run_cli(capsys, "show", sid, "--json")
    assert rc == 0 and json.loads(out)["memory"] == "~630 MB"
    assert len(calls) == 1

    calls.clear()
    rc, out = run_cli(capsys, "show", two_agents["ws_a"]["id"], "--json")
    assert rc == 0 and json.loads(out)["memory"] == "NA"
    assert calls == []

    entries = {entry["session_id"]: entry for entry in list_json(capsys) if entry.get("session_id")}
    assert entries[sid]["memory"] == "~630 MB"
    assert entries[two_agents["sid_a"]]["memory"] == "NA"


def test_shared_server_memory_shows_na_and_failed_sample_degrades_to_na(
    state_root: Path, repo: Path, tmp_path: Path, running: dict[str, str], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from fovea.contracts import MemorySample

    first = str(session_lc.start(
        AgentSessionFacts(tool="claude", native_id="distinct", cwd=str(repo), pid=1234), env=ENV
    ).record["id"])
    second = str(session_lc.start(AgentSessionFacts(tool="opencode", native_id="shared", cwd=str(repo)), env=ENV).record["id"])
    session_lc.set_purpose(first, "distinct", source="user", env=ENV)
    session_lc.set_purpose(second, "shared", source="user", env=ENV)
    running.update({first: "running", second: "running"})
    write_user_config(
        tmp_path,
        'ui:\n  templates:\n    simple_list: "{goal} {memory}"\n'
        '    list_row: ["{memory}", "{goal}"]\n',
    )

    def shared_server(sessions: Any, **_kwargs: Any) -> MemorySample:
        return MemorySample(
            pressure_state="ok", available_mb=100, total_agent_rss_mb=630,
            per_session_rss_mb={first: 630, second: None},
        )

    monkeypatch.setattr("fovea.commands.snapshot.host_memory.sample_memory", shared_server)
    rc, text = run_cli(capsys, "list")
    assert rc == 0
    lines = {goal: line for line in text.splitlines() for goal in ("distinct", "shared") if goal in line}
    assert "~630 MB" in lines["distinct"] and "~630 MB" not in lines["shared"]
    assert " NA " in lines["shared"]

    def failed_sample(_sessions: Any, **_kwargs: Any) -> MemorySample:
        raise RuntimeError("ps failed")

    monkeypatch.setattr("fovea.commands.snapshot.host_memory.sample_memory", failed_sample)
    rc, text = run_cli(capsys, "list")
    assert rc == 0 and "~630 MB" not in text and text.count("NA") >= 2
    rc, out = run_cli(capsys, "show", first)
    assert rc == 0 and out.splitlines()[0].endswith("NA")


def test_sessions_without_a_recorded_pid_are_na_without_sampling(
    state_root: Path, repo: Path, running: dict[str, str], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sid = str(session_lc.start(
        AgentSessionFacts(tool="claude", native_id="no-pid", cwd=str(repo)), env=ENV
    ).record["id"])
    session_lc.set_purpose(sid, "no pid", source="user", env=ENV)
    running[sid] = "running"

    calls: list[Any] = []

    def record_sample(*args: Any, **_kwargs: Any) -> Any:
        calls.append(args)
        raise AssertionError("unexpected sample")

    monkeypatch.setattr("fovea.commands.snapshot.host_memory.sample_memory", record_sample)
    rc, out = run_cli(capsys, "show", sid, "--json")
    assert rc == 0 and json.loads(out)["memory"] == "NA"
    entries = {entry["session_id"]: entry for entry in list_json(capsys) if entry.get("session_id")}
    assert entries[sid]["memory"] == "NA"
    assert calls == []


def test_an_unlinked_worktree_is_found_by_path_when_branches_collide(monkeypatch: pytest.MonkeyPatch) -> None:
    found = [{"path": "/a/chore", "branch": "chore"}, {"path": "/b/chore", "branch": "chore"}]
    monkeypatch.setattr(discovery, "unlinked_worktrees", lambda host, **_: found)

    assert show_scope.unlinked_worktree(HostState((), ()), "/b/chore", ".", SettingsResolver()) == found[1]


def test_show_resolves_a_remote_unlinked_worktree_path(
    state_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from fovea.record import store

    snapshot = {
        "schema_version": 0, "host_id": "remote123456", "read_at": "2026-12-11T12:00:00Z",
        "sessions": [], "running_checks": [], "workstreams": [], "readings": {},
        "unlinked_worktrees": [
            {"path": "/w/loose", "branch": "loose", "repo": "/w/.git", "project": "acme/widget"}
        ],
        "projects": {}, "joins": [],
    }
    store.write_cache_host("remote123456", snapshot, root=state_root)
    rc, out = run_cli(capsys, "show", "/w/loose", "--host", "remote12")
    assert rc == 0 and "worktree" in out and "/w/loose" in out and "loose" in out


def test_every_text_form_of_show_hides_a_subagent_that_can_still_be_named(
    two_agents: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    ws_id = two_agents["ws_a"]["id"]
    session_lc.start(
        AgentSessionFacts(tool="claude", native_id="c-sub", cwd=str(two_agents["wt_a"])), env=ENV,
        declaration={"parent_id": two_agents["sid_a"], "workstream_id": ws_id, "role": "helper"},
    )

    for target in ([ws_id], ["7"], ["--dir", str(two_agents["wt_a"])]):
        rc, out = run_cli(capsys, "show", *target)
        assert rc == 0 and "c-a" in out and "c-sub" not in out

    rc, out = run_cli(capsys, "show", "claude-c-sub")
    assert rc == 0 and "c-sub" in out
