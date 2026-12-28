"""`fovea prompt <command|kickoff>`: reconciliation, capability gate, and composition (ADR-0008, ADR-0009)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from fovea import cli
from fovea.commands import runtime
from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import attention
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query
from fovea.record.schema import RecordError

ENV = LifecycleEnv()


@pytest.fixture
def ws(state_root: Path, worktree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode"))
    monkeypatch.setattr("fovea.adapters.agent.opencode.listed_native_ids", lambda cwd, run=None: None)
    return workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": "7"}], branch="Is7-add-widget",
        origin="ticket", env=ENV,
    )


def prompt(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    rc = cli.main(["prompt", *args])
    out = capsys.readouterr()
    return rc, out.out, out.err


def session(tool: str, native: str, cwd: Path, ws_id: str = "", role: str = "") -> str:
    decl = {"workstream_id": ws_id, "role": role, "purpose_source": "launcher"} if ws_id else None
    return str(session_lc.start(AgentSessionFacts(tool=tool, native_id=native, cwd=str(cwd)), env=ENV,
                                declaration=decl).record["id"])


def test_prints_identity_rules_providers_defaults_and_settings(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = session("claude", "c1", worktree, ws["id"], "lead")
    attention.raise_session(sid, cause="question", request="stale?", env=ENV)
    rc, out, err = prompt(capsys, "open-pr", "--session", sid, "--dir", str(worktree))
    assert rc == 0, err
    lines = out.splitlines()
    assert lines[0] == f"session_id: {sid}"
    assert lines[1] == f"role: lead (workstream {ws['id']})"
    assert lines[2].startswith("fovea: ") and ("(clean)" in lines[2] or "(dirty)" in lines[2])
    assert "# Fovea session rules" in out
    assert "# Tracker: GitHub issues" in out and "# Review bot: GitHub Copilot" in out
    assert "## AI disclosure" in out
    assert "- `reviews.github.max_rounds`: 3" in out and "- `pr.risk.high`:" in out
    assert "reviews.local.max_rounds" not in out
    assert "Backend adapter" not in out
    rec = query.read_session(sid)
    assert rec is not None and attention.open_entries(rec) == [] and rec["activity"]["value"] == "working"


def test_review_commands_print_confirm_commits_setting(
    ws: dict[str, Any], worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = session("claude", "c-confirm", worktree)
    rc, out, err = prompt(capsys, "local-review-cycle", "--session", sid, "--dir", str(worktree))
    assert rc == 0, err
    assert "- `reviews.local.confirm_commits`: false" in out
    rc, out, err = prompt(capsys, "github-review-comments", "--session", sid, "--dir", str(worktree))
    assert rc == 0, err
    assert "- `reviews.github.confirm_commits`: true" in out

    config = tmp_path / "xdg-config" / "fovea" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text(
        "reviews:\n  local:\n    confirm_commits: true\n  github:\n    confirm_commits: false\n",
        encoding="utf-8",
    )
    rc, out, err = prompt(capsys, "local-review-cycle", "--session", sid, "--dir", str(worktree))
    assert rc == 0, err
    assert "- `reviews.local.confirm_commits`: true" in out
    rc, out, err = prompt(capsys, "github-review-comments", "--session", sid, "--dir", str(worktree))
    assert rc == 0, err
    assert "- `reviews.github.confirm_commits`: false" in out


def test_kickoff_consumes_pending_launch_on_opencode(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    session_lc.prepare_launch(worktree, tool="opencode", workstream_id=ws["id"], role="lead", purpose="implement", env=ENV)
    monkeypatch.setattr("fovea.adapters.agent.opencode.listed_native_ids", lambda cwd, run=None: ["ses_new"])
    rc, out, err = prompt(capsys, "kickoff", "--tool", "opencode", "--dir", str(worktree))
    assert rc == 0, err
    assert out.splitlines()[0] == "session_id: opencode-ses_new"
    assert f"workstream: {ws['id']} — add widget" in out
    assert "Backend adapter: `" in out and "backends/opencode.md" in out
    rec = query.read_session("opencode-ses_new")
    assert rec is not None and rec["role"] == "lead" and rec["purpose"] == "implement"


@pytest.mark.parametrize(("tool", "native"), [("claude", "gov-c"), ("opencode", "gov-o")])
def test_governor_prompt_sets_purpose_and_keeps_a_user_set_one(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], tool: str, native: str
) -> None:
    sid = session(tool, native, worktree)
    rc, _, err = prompt(capsys, "governor", "--session", sid, "--dir", str(worktree))
    assert rc == 0, err
    rec = query.read_session(sid)
    assert rec is not None and rec["purpose"] == "governor" and rec["purpose_source"] == "agent"

    linked_sid = session(tool, f"{native}-linked", worktree, ws["id"], "lead")
    rc, out, err = prompt(capsys, "governor", "--session", linked_sid, "--dir", str(worktree))
    assert rc == 0, err
    assert out.splitlines()[1] == "role: unlinked"
    rec = query.read_session(linked_sid)
    assert rec is not None and rec["purpose"] == "governor"
    assert "workstream_id" not in rec and "role" not in rec

    user_sid = session(tool, f"{native}-user", worktree)
    session_lc.set_purpose(user_sid, "implement", source="user", env=ENV)
    rc, _, err = prompt(capsys, "governor", "--session", user_sid, "--dir", str(worktree))
    assert rc == 0, err
    rec = query.read_session(user_sid)
    assert rec is not None and rec["purpose"] == "implement" and rec["purpose_source"] == "user"

    user_linked_sid = session(tool, f"{native}-user-linked", worktree, ws["id"], "lead")
    session_lc.set_purpose(user_linked_sid, "implement", source="user", env=ENV)
    rc, _, err = prompt(capsys, "governor", "--session", user_linked_sid, "--dir", str(worktree))
    assert rc == 0, err
    rec = query.read_session(user_linked_sid)
    assert rec is not None and rec["purpose"] == "implement" and rec["workstream_id"] == ws["id"]

    stale_sid = session(tool, f"{native}-linked-gov", worktree, ws["id"], "lead")
    session_lc.set_purpose(stale_sid, "governor", source="agent", env=ENV)
    rc, out, err = prompt(capsys, "governor", "--session", stale_sid, "--dir", str(worktree))
    assert rc == 0, err
    assert out.splitlines()[1] == "role: unlinked"
    rec = query.read_session(stale_sid)
    assert rec is not None and rec["purpose"] == "governor"
    assert "workstream_id" not in rec and "role" not in rec


def test_walkthrough_prompt_tags_only_a_session_without_a_purpose_and_keeps_its_link(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fresh = session("claude", "walk", worktree, ws["id"], "lead")
    rc, _, err = prompt(capsys, "walkthrough", "--session", fresh, "--dir", str(worktree))
    assert rc == 0, err
    rec = query.read_session(fresh)
    assert rec is not None and rec["purpose"] == "walkthrough" and rec["workstream_id"] == ws["id"]

    working = session("claude", "impl", worktree)
    session_lc.set_purpose(working, "implement", source="agent", env=ENV)
    rc, _, err = prompt(capsys, "walkthrough", "--session", working, "--dir", str(worktree))
    assert rc == 0, err
    rec = query.read_session(working)
    assert rec is not None and rec["purpose"] == "implement"


def test_governor_prompt_leaves_state_alone_when_settings_fail(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = session("claude", "gov-fail", worktree)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise runtime.BaseRefError("cannot resolve base branch 'main'")

    monkeypatch.setattr("fovea.commands.prompt.runtime.settings_for", boom)
    rc, _, err = prompt(capsys, "governor", "--session", sid, "--dir", str(worktree))
    assert rc == 2 and "cannot resolve base branch" in err
    rec = query.read_session(sid)
    assert rec is not None and "purpose" not in rec


def test_governor_prompt_reports_purpose_write_errors(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = session("claude", "gov-err", worktree)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RecordError("no session record")

    monkeypatch.setattr("fovea.lifecycle.session.set_purpose", boom)
    rc, _, err = prompt(capsys, "governor", "--session", sid, "--dir", str(worktree))
    assert rc == 1 and err.startswith("error: no session record")


def test_missing_required_feature_stops_and_optional_prints_fallback(
    ws: dict[str, Any], worktree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = session("opencode", "ses_r", worktree, ws["id"], "lead")
    rc, out, err = prompt(capsys, "local-review-cycle", "--session", sid, "--dir", str(worktree))
    assert rc == 2
    assert "requires `nested-subagent`" in err and "subagent_depth >= 2" in err and "fovea install" in err

    oc_dir = tmp_path / "opencode"
    oc_dir.mkdir()
    (oc_dir / "opencode.json").write_text(json.dumps(
        {"experimental": {"subagent_depth": 2}, "agents": {"workflow-manager": {"mode": "all"}}}), encoding="utf-8")
    rc, out, err = prompt(capsys, "local-review-cycle", "--session", sid, "--dir", str(worktree))
    assert rc == 0, err
    rc, out, err = prompt(capsys, "open-pr", "--session", sid, "--dir", str(worktree))
    assert rc == 0
    assert "notice: `background-wait` is unavailable on opencode; fallback:" in out


def test_claude_only_command_refused_on_opencode(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = session("opencode", "ses_p", worktree)
    rc, out, err = prompt(capsys, "prompt-audit", "--session", sid, "--dir", str(worktree))
    assert rc == 2 and "/prompt-audit is not available on opencode" in err


def test_unlinked_session_running_delivery_command_gets_lead_check(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = session("claude", "adhoc", worktree)
    rc, out, err = prompt(capsys, "open-pr", "--session", sid, "--dir", str(worktree))
    assert rc == 0, err
    assert "lead-check: ask — I can't find a lead session for this worktree. Shall I take that role?" in out


def test_delivery_command_converts_legacy_workstream_and_refreshes_role_on_takeover(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode"))
    legacy_wt = tmp_path / "legacy-wt"
    (legacy_wt / ".git").mkdir(parents=True)
    (legacy_wt / ".git" / "HEAD").write_text("ref: refs/heads/Is9-legacy\n", encoding="utf-8")
    (legacy_wt / ".workstream.json").write_text(
        json.dumps({"ticket": "#9", "label": "Legacy", "phase": "WIP"}),
        encoding="utf-8",
    )
    sid = session("claude", "legacy-caller", legacy_wt)
    rc, out, err = prompt(capsys, "open-pr", "--session", sid, "--dir", str(legacy_wt))
    assert rc == 0, err
    assert "lead-check: ask —" in out
    read = query.read_workstream(legacy_wt)
    assert read is not None and not read.legacy and read.record["id"].startswith("ws-")

    old_lead = session("claude", "old-lead", legacy_wt, read.record["id"], "lead")
    session_lc.end(old_lead, reason="exit", env=ENV)
    new_caller = session("claude", "new-caller", legacy_wt)
    rc, out, err = prompt(capsys, "open-pr", "--session", new_caller, "--dir", str(legacy_wt))
    assert rc == 0, err
    lines = out.splitlines()
    assert lines[1] == f"role: lead (workstream {read.record['id']})"
    assert f"lead-check: took — Took over as lead from {old_lead}" in out



def test_unknown_command_and_unidentifiable_caller(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, _, err = prompt(capsys, "bogus", "--session", "claude-x", "--dir", str(worktree))
    assert rc == 1 and "unknown command" in err
    rc, _, err = prompt(capsys, "start", "--tool", "claude", "--dir", str(worktree))
    assert rc == 1 and "pass --session" in err


def test_provider_names_cannot_escape_providers_directory() -> None:
    from fovea.commands import prompt as prompt_cmd
    from fovea.commands import review_bots

    spec = {"providers": ["tracker", "bot"]}
    values = {"tracker.provider": "../../../README", "reviews.x.source": "github", "reviews.x.reviewer": "../../LICENSE"}
    with pytest.raises(review_bots.ProviderError, match="unknown review-bot provider"):
        prompt_cmd.provider_sections(spec, values)
    safe = prompt_cmd.provider_sections({"providers": ["tracker"]}, {"tracker.provider": "../../../README"})
    assert len(safe) == 1 and safe[0].startswith("# Tracker: GitHub")


@pytest.mark.parametrize("tool", ["codex", "agy"])
def test_m1b_agent_runs_command_without_required_features(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], tool: str
) -> None:
    sid = session(tool, f"{tool}-pick", worktree)
    rc, _, err = prompt(capsys, "pick", "--session", sid, "--dir", str(worktree))
    assert rc == 0, err


@pytest.mark.parametrize("tool", ["codex", "agy"])
def test_m1b_agent_listed_in_agents_m1b_is_not_refused_for_agent(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], tool: str
) -> None:
    sid = session(tool, f"{tool}-start", worktree)
    rc, _, err = prompt(capsys, "start", "--session", sid, "--dir", str(worktree))
    assert rc == 0, err


def test_agent_outside_both_lists_is_refused_naming_supported_agents(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = session("agy", "agy-groom", worktree)
    rc, _, err = prompt(capsys, "prompt-audit", "--session", sid, "--dir", str(worktree))
    assert rc == 2
    assert "/prompt-audit is not available on agy (supported: claude)" in err
    assert "milestone" not in err


@pytest.mark.parametrize("tool", ["codex", "agy"])
@pytest.mark.parametrize("command", ["local-review-cycle", "github-review-comments"])
def test_review_commands_run_on_codex_and_agy_once_subagents_are_verified(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], tool: str, command: str
) -> None:
    sid = session(tool, f"{tool}-{command}", worktree)
    rc, out, err = prompt(capsys, command, "--session", sid, "--dir", str(worktree))
    assert rc == 0, err
    for feature in ("subagent", "nested-subagent", "parallel-subagents"):
        assert f"`{feature}` is unavailable" not in out + err


@pytest.mark.parametrize("tool", ["codex", "agy"])
@pytest.mark.parametrize("command", ["open-pr", "github-review-comments"])
def test_background_wait_fallback_is_printed_only_where_unverified(
    ws: dict[str, Any], worktree: Path, capsys: pytest.CaptureFixture[str], tool: str, command: str
) -> None:
    sid = session(tool, f"{tool}-{command}-bw", worktree)
    rc, out, err = prompt(capsys, command, "--session", sid, "--dir", str(worktree))
    assert rc == 0, err
    assert ("`background-wait` is unavailable" in out) == (tool == "codex")
