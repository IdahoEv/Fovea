"""One command's settings: each file, base branch and folder read once, and nothing borrowed or hidden."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from conftest import git, make_repo
from fovea import cli
from fovea.adapters import exec as ex
from fovea.commands import runtime
from fovea.commands.settings_resolver import SettingsResolver
from fovea.contracts import AgentSessionFacts, PrStatus
from fovea.lifecycle import pr as pr_lc
from fovea.lifecycle import reviews
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record.query import HostState
from fovea.settings import layers
from fovea.settings.resolve import resolve
from fovea.ui import view

ROOT = Path(__file__).resolve().parents[1]
ENV = LifecycleEnv()
NOW = "2026-12-16T10:00:00Z"
CHECKS_REQUIRED = "merge:\n  conditions:\n    checks:\n      required: true\n"

YAML_CASES = {
    "empty": "",
    "comment": "# only a comment\n",
    "scalars": "a: 1\nb: 1.5\nc: yes\nd: null\ne:\nf: 2026-12-16\ng: 'x'\nh: 0o17\ni: 010\n",
    "nested": "\n# c\nui:\n  templates:\n    list_row: ['{a}', \"b\"]\n  herdr:\n    footer: true\nempty: {}\n",
    "anchors": "a: &x\n  k: 1\nb: *x\nc:\n  j: *x\n",
    "block": "a: |\n  one\n  two\nb: >-\n  x\n  y\n",
    "unicode": "a: héllo ☃ 🎉\nb: 2\n",
    "crlf": "a: 1\r\nb:\r\n  c: 2\r\n",
    "list": "- a\n- b\n",
    "scalar": "\n\njust text\n",
    "bad indent": "a: 1\n  b: 2\n",
    "unclosed": "a: [1, 2\nb: 3\n",
    "tab": "a:\n\tb: 1\n",
    "undefined alias": "a: 1\nb: *nope\n",
    "two documents": "a: 1\n---\nb: 2\n",
    "control character": "a: 1\nb: \x07\n",
    "unclosed quote": "a: 'x\nb: 2\n",
    "colon": "a: b: c\n",
}


@pytest.mark.parametrize("name", YAML_CASES)
def test_the_fast_loader_reads_what_the_python_loader_does(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    text = YAML_CASES[name]
    fast = layers.load_yaml_with_lines(text, "f.yaml", "R")
    monkeypatch.setattr(yaml, "CSafeLoader", yaml.SafeLoader)

    assert layers.load_yaml_with_lines(text, "f.yaml", "R") == fast


def test_every_shipped_config_reads_the_same_with_either_loader(monkeypatch: pytest.MonkeyPatch) -> None:
    texts = [p.read_text(encoding="utf-8") for p in (layers.default_config_path(), ROOT / ".fovea" / "config.yaml")
             if p.is_file()]
    fast = [layers.load_yaml_with_lines(t, "f", "D") for t in texts]
    monkeypatch.setattr(yaml, "CSafeLoader", yaml.SafeLoader)

    assert [layers.load_yaml_with_lines(t, "f", "D") for t in texts] == fast


def test_a_valid_file_is_parsed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[str] = []

    def counting(base: type) -> Callable[[str], Any]:
        return lambda text: built.append(base.__name__) or base(text)  # type: ignore[func-returns-value]

    monkeypatch.setattr(yaml, "CSafeLoader", counting(yaml.CSafeLoader))
    assert layers.load_yaml_with_lines("a: 1\n", "f", "R").values == {"a": 1}
    assert built == ["CSafeLoader"]


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Every command an adapter spawns, in order."""
    seen: list[list[str]] = []
    real = ex.run

    def spy(argv: list[str], **kwargs: Any) -> ex.CommandResult:
        seen.append(argv)
        return real(argv, **kwargs)

    monkeypatch.setattr(ex, "run", spy)
    return seen


def base_lookups(commands: list[list[str]]) -> list[list[str]]:
    return [c for c in commands if c[:2] == ["git", "show"]]


def commit_config(repo: Path, text: str) -> None:
    (repo / ".fovea").mkdir(exist_ok=True)
    (repo / ".fovea" / "config.yaml").write_text(text, encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "config")


def workstream(repo: Path, tmp_path: Path, ticket: int, *, pr: bool) -> Path:
    wt = tmp_path / f"Is{ticket}-x"
    git(repo, "worktree", "add", "-q", "-b", wt.name, str(wt))
    workstream_lc.create(
        wt, slug=f"thing {ticket}", tickets=[{"provider": "github", "id": str(ticket)}], branch=wt.name,
        origin="ticket", env=ENV,
    )
    if pr:
        pr_lc.record_pr(wt, number=ticket, state="open", env=ENV)
    return wt


@pytest.mark.parametrize("command", [["list", "--json"], ["panel"]])
def test_a_command_reads_each_repositorys_base_branch_at_most_once(
    command: list[str], state_root: Path, repo: Path, tmp_path: Path, commands: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    commit_config(repo, CHECKS_REQUIRED)
    for ticket, pr in ((1, True), (2, True), (3, False)):
        workstream(repo, tmp_path, ticket, pr=pr)
    commands.clear()

    assert cli.main([*command, "--no-refresh"]) == 0
    assert len(base_lookups(commands)) == 1
    assert sum(c[:2] == ["git", "symbolic-ref"] for c in commands) == 1


def test_without_an_open_pr_no_base_branch_is_read(
    state_root: Path, repo: Path, tmp_path: Path, commands: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    workstream(repo, tmp_path, 1, pr=False)
    commands.clear()

    assert cli.main(["list", "--no-refresh"]) == 0
    assert base_lookups(commands) == []


def test_a_branch_cannot_drop_a_condition_its_base_requires(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_config(repo, CHECKS_REQUIRED)
    wt = workstream(repo, tmp_path, 1, pr=True)
    for source, reviewer in (("local", ""), ("github", "copilot")):
        reviews.transition(wt, source, "start", env=ENV, reviewer=reviewer)
        reviews.transition(wt, source, "accept", env=ENV, reviewer=reviewer)
    (wt / ".fovea" / "config.yaml").write_text(CHECKS_REQUIRED.replace("true", "false"), encoding="utf-8")
    checks = {"value": "failing"}
    monkeypatch.setattr(
        "fovea.commands.pr_cache.fetch_status",
        lambda repo, number: PrStatus(number=number, state="open", checks=checks["value"], conflicts="clean",
                                      approval="approved"),
    )

    def listed() -> tuple[bool, list[str]]:
        capsys.readouterr()
        assert cli.main(["refresh", "--json"]) == 0
        capsys.readouterr()
        assert cli.main(["list", "--no-refresh", "--json"]) == 0
        [row] = json.loads(capsys.readouterr().out)["entries"]
        return row["ready_to_merge"], row["remaining"]

    ready, remaining = listed()
    assert not ready and "checks failing" in remaining
    checks["value"] = "passing"
    assert listed() == (True, [])


def test_a_deleted_folder_spawns_no_git_and_borrows_nothing_from_the_bare_repository(
    state_root: Path, tmp_path: Path, commands: list[list[str]]
) -> None:
    source = make_repo(tmp_path / "source")
    project = tmp_path / "project"
    git(tmp_path, "clone", "-q", "--bare", str(source), str(project / ".git"))
    (project / ".fovea").mkdir()
    (project / ".fovea" / "config.yaml").write_text("project:\n  color: red\n", encoding="utf-8")

    gone = runtime.settings_for(project / "Is9-gone")

    assert commands == []
    assert resolve("project.color", gone) != "red" and {layer.code for layer in gone.layers} == {"D"}
    assert resolve("project.color", runtime.settings_for(project)) == "red"


def test_a_folder_is_resolved_once_and_files_are_shared(
    state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[str] = []
    real = layers.load_file_layer
    monkeypatch.setattr(
        "fovea.commands.settings_resolver.load_file_layer",
        lambda path, code: read.append(code) or real(path, code),  # type: ignore[func-returns-value]
    )
    other = workstream(repo, tmp_path, 1, pr=False)
    resolver = SettingsResolver()
    (repo / "src").mkdir()

    first = resolver.settings_for(repo, include_base=False)
    assert resolver.settings_for(repo / "src", include_base=False) is first
    resolver.settings_for(other, include_base=False)
    assert read.count("D") == 1


def standalone(native: str, **extra: Any) -> dict[str, Any]:
    return {"id": f"claude-{native}", "tool": "claude", "native_id": native, "state": "open", "cwd": f"/w/{native}",
            "started_at": NOW, "updated_at": NOW, **extra}


def test_a_session_the_list_hides_resolves_no_settings() -> None:
    hidden = (standalone("ended", state="ended"), standalone("stopped"), standalone("gone"))
    running = {"claude-stopped": "not_running", "claude-gone": "running"}
    asked: list[str] = []

    rows = view.build_rows(
        HostState(hidden, ()), running, {}, NOW, dir_exists=lambda path: path != "/w/gone",
        readings={"claude-stopped": {"quota": {"5h": {"used_percentage": 99}}}},
        settings_for=lambda path: asked.append(path),  # type: ignore[func-returns-value]
    )

    assert rows == [] and asked == []


def test_a_running_session_in_a_deleted_folder_still_warns_about_its_quota(tmp_path: Path) -> None:
    ctx = layers.SettingsContext(
        (layers.load_yaml_with_lines("ui:\n  quota_warning:\n    claude: 80\n", "c", "U"),)
    )
    rows = view.build_rows(
        HostState((standalone("gone"),), ()), {"claude-gone": "running"}, {}, NOW, dir_exists=lambda _: False,
        readings={"claude-gone": {"tool": "claude", "read_at": NOW, "quota": {"5h": {"used_percentage": 96}}}},
        settings_for=lambda _: ctx,
    )

    assert [r.alerts[0].cause for r in rows] == [view.QUOTA_CAUSE]


def test_a_finished_sessions_deleted_worktree_costs_the_list_no_git(
    state_root: Path, repo: Path, tmp_path: Path, commands: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    gone = tmp_path / "gone"
    gone.mkdir()
    session_lc.start(AgentSessionFacts(tool="agy", native_id="a1", cwd=str(gone)), env=ENV)
    gone.rmdir()
    commands.clear()

    assert cli.main(["list", "--no-refresh"]) == 0
    assert [c for c in commands if c[0] == "git"] == []
