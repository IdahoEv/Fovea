"""`fovea statusline`: captured Claude input, the two default lines, and the session reading."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Any

import pytest

from conftest import git
from fovea import cli
from fovea.adapters.agent import claude
from fovea.record import schema

FIXTURE = Path(__file__).parent / "fixtures" / "statusline" / "claude-input.json"
NATIVE_ID = "11111111-2222-3333-4444-555555555555"
SESSION_ID = f"claude-{NATIVE_ID}"
WS_ID = "ws-0123456789ab"
NOW = "2026-12-12T10:00:00Z"
ANSI = re.compile(r"\x1b\[[0-9;]*m|\x1b\]8;;[^\a]*\a")

GREEN = "\x1b[38;2;55;133;4m"
AMBER = "\x1b[38;2;169;116;0m"
RED = "\x1b[38;2;200;50;50m"
BLUE = "\x1b[38;2;0;135;175m"
ORANGE = "\x1b[38;2;215;95;0m"
DIM = "\x1b[38;2;140;140;140m"


def plain(text: str) -> str:
    return ANSI.sub("", text)


def captured(cwd: Path, **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["cwd"] = data["workspace"]["current_dir"] = str(cwd)
    data.update(overrides)
    return data


def run_statusline(
    payload: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> str:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    assert cli.main(["statusline"]) == 0
    captured_io = capsys.readouterr()
    assert captured_io.err == ""
    return captured_io.out


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def session_record(state_root: Path, **fields: Any) -> None:
    record = {
        "schema_version": 0, "id": SESSION_ID, "tool": "claude", "native_id": NATIVE_ID,
        "state": "open", "started_at": NOW, "updated_at": NOW, **fields,
    }
    schema.validate("session", record)
    write_json(state_root / "sessions" / f"{SESSION_ID}.json", record)


def workstream_record(state_root: Path, worktree: Path, **fields: Any) -> None:
    record = {
        "schema_version": 0, "id": WS_ID, "slug": "add-widget", "branch": "Is7-add-widget",
        "tickets": [{"provider": "github", "id": "7"}], "prs": [], "reviews": [],
        "stage": "wip", "stage_updated_at": NOW, "updated_at": NOW, **fields,
    }
    schema.validate("workstream", record)
    write_json(worktree / ".workstream.json", record)
    write_json(state_root / "open" / f"{WS_ID}.json",
               {"schema_version": 0, "id": WS_ID, "path": str(worktree), "updated_at": NOW})
    exclude = Path(git(worktree, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "info" / "exclude"
    exclude.write_text(".workstream.json\n", encoding="utf-8")


def review(source: str, status: str, round_: int, reviewer: str = "") -> dict[str, Any]:
    entry = {"source": source, "status": status, "round": round_, "updated_at": NOW}
    return {**entry, "reviewer": reviewer} if reviewer else entry


def snapshot_files(*roots: Path) -> dict[str, bytes]:
    return {str(p): p.read_bytes() for root in roots for p in sorted(root.rglob("*")) if p.is_file()}


def test_adapter_reads_captured_claude_input() -> None:
    status = claude.status_input(json.loads(FIXTURE.read_text(encoding="utf-8")))

    assert status.native_id == NATIVE_ID
    assert status.cwd == "/work/widget"
    assert status.project == "widget"
    assert (status.model, status.model_id, status.effort) == ("Haiku 5.5", "claude-haiku-5-5", "medium")
    assert status.context_percent is None
    assert status.cost_usd == 0
    assert status.quota_5h is not None and status.quota_5h.used_percent == 32
    assert status.quota_7d is not None and status.quota_7d.resets_at == 1797285600
    assert status.pr_number is None


@pytest.mark.parametrize("payload", [{}, {"model": None, "workspace": [], "rate_limits": "x",
                                          "context_window": {"used_percentage": "high"}}])
def test_adapter_tolerates_missing_and_mistyped_fields(payload: dict[str, Any]) -> None:
    status = claude.status_input(payload)

    assert status.model == "" and status.context_percent is None and status.quota_5h is None


def test_renders_the_two_default_lines_for_a_workstream_session(
    state_root: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session_record(state_root, workstream_id=WS_ID, role="lead", attention=[
        {"wait_id": "w1", "cause": "permission", "request": "Bash", "since": NOW}])
    workstream_record(
        state_root, worktree, stage="review",
        reviews=[review("local", "running", 4), review("github", "running", 1, "copilot")],
        prs=[{"number": 12, "state": "open", "url": "https://github.com/acme/widget/pull/12"}],
    )
    (worktree / "new.txt").write_text("x\n", encoding="utf-8")
    payload = captured(
        worktree, cost={"total_cost_usd": 4.1},
        context_window={"used_percentage": 36.4, "total_input_tokens": 72_400},
    )

    out = run_statusline(payload, monkeypatch, capsys)

    assert plain(out).splitlines() == [
        "[!] | widget | Is7 add widget | [L4 G1][PR] | PR #12 | * | reviews: 4 local, 1 copilot",
        "Haiku 5.5 | effort medium | ███░░░░░░░ 36% (72k) | $4.10 | 5h 32% | 7d 69%",
    ]
    assert "\x1b]8;;https://github.com/acme/widget/pull/12\a" in out
    assert BLUE + "widget" in out and ORANGE + "[L4 G1][PR]" in out


def test_writes_the_reading_and_no_session_or_workstream_record(
    state_root: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session_record(state_root, workstream_id=WS_ID, role="lead")
    workstream_record(state_root, worktree)
    before = snapshot_files(state_root, worktree)

    run_statusline(captured(worktree), monkeypatch, capsys)

    after = snapshot_files(state_root, worktree)
    reading_path = state_root / "readings" / f"{SESSION_ID}.json"
    assert set(after) - set(before) == {str(reading_path)}
    assert {k: after[k] for k in before} == before
    reading = json.loads(reading_path.read_text(encoding="utf-8"))
    assert reading.pop("read_at")
    assert reading == {
        "tool": "claude",
        "session_id": SESSION_ID,
        "model": {"id": "claude-haiku-5-5", "name": "Haiku 5.5"},
        "effort": "medium",
        "context": {"input_tokens": 0},
        "cost_usd": 0,
        "quota": {"5h": {"used_percentage": 32, "resets_at": 1797104400},
                  "7d": {"used_percentage": 69, "resets_at": 1797285600}},
    }


def test_unrecorded_session_shows_the_worktree_workstream(
    state_root: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workstream_record(state_root, worktree)

    line1 = plain(run_statusline(captured(worktree), monkeypatch, capsys)).splitlines()[0]

    assert line1 == "widget | Is7 add widget | [WIP]"


def test_unlinked_session_in_a_workstream_worktree_shows_no_workstream(
    state_root: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session_record(state_root, purpose="talk", purpose_source="user")
    workstream_record(state_root, worktree)
    payload = captured(worktree, session_name="[TALK] naming ideas")

    line1 = plain(run_statusline(payload, monkeypatch, capsys)).splitlines()[0]

    assert line1 == "widget | naming ideas | [TALK]"


def test_outside_a_repository_hides_git_items(
    state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    payload = captured(tmp_path, workspace={"current_dir": str(tmp_path)})
    for absent in ("effort", "cost", "rate_limits", "context_window"):
        del payload[absent]

    lines = plain(run_statusline(payload, monkeypatch, capsys)).splitlines()

    assert lines == [tmp_path.name, "Haiku 5.5 | ctx NA | $NA"]


@pytest.mark.parametrize("payload", ["", "not json", "[]"])
def test_unusable_input_still_exits_cleanly_and_writes_nothing(
    payload: str, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_statusline(payload, monkeypatch, capsys)

    assert not state_root.exists()


def test_unreadable_workstream_is_reported_not_hidden(
    state_root: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session_record(state_root, workstream_id=WS_ID, role="lead")
    workstream_record(state_root, worktree)
    (worktree / ".workstream.json").write_text("{", encoding="utf-8")

    assert "workstream unreadable" in plain(run_statusline(captured(worktree), monkeypatch, capsys))


def _diverge(repo: Path, *, ahead: int, behind: int) -> None:
    git(repo, "branch", "-q", "upstream")
    for i in range(behind):
        git(repo, "commit", "-q", "--allow-empty", "-m", f"theirs {i}")
    git(repo, "branch", "-q", "-f", "upstream", "HEAD")
    git(repo, "reset", "-q", "--hard", f"HEAD~{behind}")
    for i in range(ahead):
        git(repo, "commit", "-q", "--allow-empty", "-m", f"ours {i}")
    git(repo, "branch", "-q", "--set-upstream-to=upstream")


@pytest.mark.parametrize(
    ("ahead", "behind", "dirty", "glyphs", "color"),
    [
        (0, 0, False, "≡", GREEN),
        (0, 0, True, "*", AMBER),
        (2, 0, False, "↑2", AMBER),
        (0, 1, False, "↓1", RED),
        (2, 1, True, "*↓1↑2", RED),
    ],
)
def test_git_sync_glyphs(
    ahead: int, behind: int, dirty: bool, glyphs: str, color: str, state_root: Path, repo: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    _diverge(repo, ahead=ahead, behind=behind)
    if dirty:
        (repo / "new.txt").write_text("x\n", encoding="utf-8")

    out = run_statusline(captured(repo), monkeypatch, capsys)

    assert out.splitlines()[0].endswith(f"{color}{glyphs}\x1b[0m")


@pytest.mark.parametrize(("dirty", "shown"), [(False, ""), (True, " | *")])
def test_branch_without_an_upstream_is_never_shown_as_in_sync(
    dirty: bool, shown: str, state_root: Path, repo: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    git(repo, "commit", "-q", "--allow-empty", "-m", "unpushed")
    if dirty:
        (repo / "new.txt").write_text("x\n", encoding="utf-8")

    line1 = plain(run_statusline(captured(repo), monkeypatch, capsys)).splitlines()[0]

    assert line1 == f"widget{shown}"


@pytest.mark.parametrize("directory", ["subdirectory", "linked worktree"])
def test_project_without_a_remote_name_is_the_repository(
    directory: str, state_root: Path, repo: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    git(repo, "remote", "remove", "origin")
    if directory == "subdirectory":
        cwd = repo / "src"
        cwd.mkdir()
    else:
        cwd = tmp_path / "side-branch"
        git(repo, "worktree", "add", "-q", str(cwd), "-b", "side")
    payload = captured(cwd, workspace={"current_dir": str(cwd)})

    line1 = plain(run_statusline(payload, monkeypatch, capsys)).splitlines()[0]

    assert line1.split(" | ")[0] == repo.name


@pytest.mark.parametrize(
    ("common_dir", "project"),
    [("proj/.bare", "proj"), ("widget.git", "widget"), ("home/.dotfiles", ".dotfiles")],
)
def test_project_of_a_bare_repository_worktree(
    common_dir: str, project: str, state_root: Path, repo: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    bare = tmp_path / common_dir
    bare.parent.mkdir(parents=True, exist_ok=True)
    git(tmp_path, "clone", "-q", "--bare", str(repo), str(bare))
    git(bare, "remote", "remove", "origin")
    cwd = tmp_path / "linked"
    git(bare, "worktree", "add", "-q", str(cwd), "-b", "side")
    payload = captured(cwd, workspace={"current_dir": str(cwd)})

    line1 = plain(run_statusline(payload, monkeypatch, capsys)).splitlines()[0]

    assert line1.split(" | ")[0] == project


def test_project_without_a_payload_name_matches_the_recorded_remote_name(
    state_root: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "remote", "set-url", "origin", "git@github.com:acme/gadget.git")
    payload = captured(repo, workspace={"current_dir": str(repo)})

    line1 = plain(run_statusline(payload, monkeypatch, capsys)).splitlines()[0]

    assert line1.split(" | ")[0] == "gadget"


def test_accepted_review_mark_and_unused_context_have_their_own_colors(
    state_root: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workstream_record(state_root, worktree, stage="review", reviews=[review("local", "accepted", 2)])
    payload = captured(worktree, context_window={"used_percentage": 36})

    out = run_statusline(payload, monkeypatch, capsys)

    assert f"{GREEN}✓{ORANGE}" in out
    assert f"{GREEN}███{DIM}░░░░░░░" in out


def test_the_payload_pr_takes_precedence_over_the_recorded_one(
    state_root: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workstream_record(
        state_root, worktree,
        prs=[{"number": 12, "state": "open", "url": "https://github.com/acme/widget/pull/12"}],
    )
    url = "https://github.com/acme/widget/pull/34"
    payload = captured(worktree, pr={"number": 34, "url": url, "review_state": "changes_requested"})

    out = run_statusline(payload, monkeypatch, capsys)

    assert f"\x1b]8;;{url}\aPR #34 changes requested\x1b]8;;\a" in out
    assert "PR #12" not in out


def test_a_repository_git_cannot_read_shows_git_na(
    state_root: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / ".git" / "index").write_text("not an index", encoding="utf-8")

    line1 = plain(run_statusline(captured(repo), monkeypatch, capsys)).splitlines()[0]

    assert line1 == "widget | git NA"


def test_control_characters_from_input_and_records_never_reach_the_terminal(
    state_root: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    attack = "\x1b]52;c;ZXZpbA==\x07"
    workstream_record(state_root, worktree, prs=[{"number": 12, "state": "open", "url": f"u{attack}"}])
    payload = captured(worktree, model={"display_name": f"Haiku{attack}"})

    out = run_statusline(payload, monkeypatch, capsys)

    assert "\x1b]52" not in out and "Haiku" in out


@pytest.mark.parametrize(
    ("field", "width", "expected"),
    [("pr", 16, "PR … | Haiku 5.5"), ("tags", 19, "[L2✓][… | Haiku 5.5"), ("context.bar", 18, "███░░… | Haiku 5.5")],
)
def test_width_shortens_linked_and_colored_fields_by_their_visible_text(
    field: str, width: int, expected: str,
    state_root: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workstream_record(
        state_root, worktree, stage="review", reviews=[review("local", "accepted", 2)],
        prs=[{"number": 12, "state": "open", "url": "https://github.com/acme/widget/pull/12"}],
    )
    user_config(worktree.parent, f'ui:\n  width: {{claude_statusline: {width}}}\n  templates:\n'
                                 f'    claude_statusline:\n      lines: [["{{{field}<}}", "{{model}}"]]\n')
    payload = captured(worktree, context_window={"used_percentage": 36})

    out = run_statusline(payload, monkeypatch, capsys)

    assert plain(out).strip() == expected


def test_width_cut_measures_a_link_cut_midway_as_hidden(
    state_root: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    url = "https://github.com/acme/widget/pull/12"
    workstream_record(state_root, worktree, prs=[{"number": 12, "state": "open", "url": url}])
    user_config(worktree.parent, 'ui:\n  width: {claude_statusline: 12}\n  templates:\n    claude_statusline:\n'
                                 '      lines: [["{pr}", "{model}"]]\n')

    out = run_statusline(captured(worktree), monkeypatch, capsys)

    assert plain(out).strip() == "PR #12 | Hai"


@pytest.mark.parametrize(("used", "color"), [(69, GREEN), (70, AMBER), (90, RED)])
def test_context_bar_thresholds(
    used: int, color: str, state_root: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    payload = captured(tmp_path, context_window={"used_percentage": used, "total_input_tokens": 0})

    assert color + "█" in run_statusline(payload, monkeypatch, capsys)


@pytest.mark.parametrize(("used", "color"), [(80, AMBER), (95, RED)])
def test_quota_thresholds(
    used: int, color: str, state_root: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    payload = captured(tmp_path, rate_limits={"five_hour": {"used_percentage": used}})

    assert f"{color}{used}%" in run_statusline(payload, monkeypatch, capsys)


def user_config(tmp_path: Path, text: str) -> None:
    config = tmp_path / "xdg-config" / "fovea" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text(text, encoding="utf-8")


def test_user_template_and_project_color_override_the_defaults(
    state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    user_config(tmp_path, 'project: {color: red}\nui:\n  templates:\n    claude_statusline:\n'
                          '      separator: " / "\n      lines: [["{project}", "{model}"]]\n')

    out = run_statusline(captured(tmp_path), monkeypatch, capsys)

    assert plain(out) == "widget / Haiku 5.5\n"
    assert RED + "widget" in out


def test_configured_width_shortens_without_breaking_color_codes(
    state_root: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workstream_record(state_root, worktree)
    user_config(worktree.parent, "ui: {width: {claude_statusline: 24}}\n")

    out = run_statusline(captured(worktree), monkeypatch, capsys)

    line1, line2 = out.splitlines()
    assert plain(line1) == "widget | Is7 ad… | [WIP]"
    assert len(plain(line2)) <= 24
    assert "\x1b" not in plain(out)


def test_malformed_template_is_named_in_the_output(
    state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    user_config(tmp_path, 'ui: {templates: {claude_statusline: {lines: [["{broken"]]}}}\n')

    out = run_statusline(captured(tmp_path), monkeypatch, capsys)

    assert "fovea statusline: unclosed field" in out
    assert (state_root / "readings" / f"{SESSION_ID}.json").is_file()


def test_statusline_registers_no_project(
    state_root: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(repo)

    run_statusline(captured(repo), monkeypatch, capsys)

    assert not (state_root / "projects.json").exists()


def test_statusline_with_a_tool_flag_registers_no_project(
    state_root: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"conversation_id": "a1", "cwd": str(repo)})))

    assert cli.main(["statusline", "--tool", "agy"]) == 0

    assert not (state_root / "projects.json").exists()


def test_statusline_is_listed_in_help(capsys: pytest.CaptureFixture[str]) -> None:
    cli.main([])

    assert "statusline" in capsys.readouterr().out


def test_last_output_and_turn_come_from_the_transcript(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        '{"type": "assistant", "timestamp": "2026-12-20T10:00:00+00:00"}\n'
        '{"type": "system", "subtype": "turn_duration", "durationMs": 72000}\n'
    )

    out = plain(run_statusline(captured(tmp_path, transcript_path=str(transcript)), monkeypatch, capsys))

    assert re.search(r"last \d\d:\d\d \| turn 1m12s", out)


@pytest.mark.parametrize(
    ("placement", "terminal", "drawn"),
    [("native", "t1", True), ("both", "t1", True), ("herdr-footer", "t1", False), ("herdr-footer", "", True)],
)
def test_the_herdr_footer_placement_silences_claude_only_in_herdr(
    tmp_path: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    placement: str, terminal: str, drawn: bool,
) -> None:
    config = tmp_path / "xdg-config" / "fovea" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(f"ui:\n  herdr:\n    claude-statusline: {placement}\n")
    monkeypatch.setenv("HC_TERMINAL_ID", terminal)

    out = run_statusline(captured(tmp_path), monkeypatch, capsys)

    assert bool(out) is drawn
    assert (state_root / "readings" / f"{SESSION_ID}.json").is_file()


def test_a_disabled_footer_leaves_claude_drawing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "xdg-config" / "fovea" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("ui:\n  herdr:\n    footer: false\n    claude-statusline: herdr-footer\n")
    monkeypatch.setenv("HC_TERMINAL_ID", "t1")

    assert run_statusline(captured(tmp_path), monkeypatch, capsys)


@pytest.mark.parametrize(("placement", "drawn"), [("native", True), ("herdr-footer", False)])
def test_the_herdr_footer_placement_silences_agy(
    tmp_path: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    placement: str, drawn: bool,
) -> None:
    config = tmp_path / "xdg-config" / "fovea" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(f"ui:\n  herdr:\n    agy-statusline: {placement}\n")
    monkeypatch.setenv("HC_TERMINAL_ID", "t1")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"conversation_id": "a1", "cwd": str(tmp_path)})))

    assert cli.main(["statusline", "--tool", "agy"]) == 0

    assert bool(capsys.readouterr().out) is drawn
    assert (state_root / "readings" / "agy-a1.json").is_file()


def test_agy_input_renders_and_is_saved(
    tmp_path: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    payload = {"conversation_id": "a1", "cwd": str(tmp_path), "model": {"display_name": "Gemini 4 (High)"}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))

    assert cli.main(["statusline", "--tool", "agy"]) == 0

    assert "Gemini 4 | effort high | ctx NA | $NA" in plain(capsys.readouterr().out)
    assert (state_root / "readings" / "agy-a1.json").is_file()
