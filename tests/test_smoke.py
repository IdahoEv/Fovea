"""`scripts/smoke`: the manual smoke-run harness."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from conftest import git, make_repo

ROOT = Path(__file__).resolve().parent.parent


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("smoke", ROOT / "scripts" / "smoke.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["smoke"] = module
    spec.loader.exec_module(module)
    return module


smoke = _load()


@pytest.fixture
def cfg(tmp_path: Path) -> Any:
    return smoke.Config(root=tmp_path / "smoke", repo=tmp_path / "scratch", checkout=ROOT)


def test_config_reads_root_and_repo_from_env(tmp_path: Path) -> None:
    env = {"FOVEA_SMOKE_ROOT": str(tmp_path / "r"), "FOVEA_SMOKE_REPO": str(tmp_path / "s")}
    c = smoke.load_config(env, ROOT)
    assert (c.root, c.repo, c.checkout) == (tmp_path / "r", tmp_path / "s", ROOT)


def test_config_defaults_root_and_leaves_repo_unset() -> None:
    c = smoke.load_config({"HOME": "/h"}, ROOT)
    assert c.root == Path("/h/fovea-smoke")
    assert c.repo is None


def test_env_isolates_state_config_and_claude_under_root(cfg: Any) -> None:
    env = dict(smoke.smoke_env(cfg, {"HOME": "/h"}))
    assert env["FOVEA_STATE_DIR"] == str(cfg.root / "state")
    assert env["XDG_DATA_HOME"] == str(cfg.root / "data")
    assert env["XDG_CONFIG_HOME"] == str(cfg.root / "config")
    assert env["CLAUDE_CONFIG_DIR"] == str(cfg.root / "claude")
    assert env["CODEX_HOME"] == str(cfg.root / "codex")
    assert env["OPENCODE_TEST_HOME"] == str(cfg.root / "home")
    assert env["HERDR_APP_HOME"] == str(cfg.root / "herdr-app")
    assert env["OPENCODE_DISABLE_CLAUDE_CODE"] == "1"
    assert env["DISABLE_AUTOUPDATER"] == "1"
    assert env["FOVEA_CHECKOUT"] == str(ROOT)
    assert env["CLAUDE_CODE_PLUGIN_DIRS"] == str(ROOT)
    assert env["FOVEA_SMOKE_ROOT"] == str(cfg.root)
    assert env["FOVEA_SMOKE_REPO"] == str(cfg.repo)


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({"HOME": "/h"}, "/h/.config/gh"),
        ({"HOME": "/h", "XDG_CONFIG_HOME": "/x"}, "/x/gh"),
        ({"HOME": "/h", "XDG_CONFIG_HOME": "/x", "GH_CONFIG_DIR": "/g"}, "/g"),
    ],
)
def test_env_keeps_the_real_gh_config_dir(cfg: Any, environ: dict[str, str], expected: str) -> None:
    assert dict(smoke.smoke_env(cfg, environ))["GH_CONFIG_DIR"] == expected


def test_export_lines_eval_in_a_shell(cfg: Any, tmp_path: Path) -> None:
    weird = smoke.Config(root=tmp_path / "a b'c", repo=cfg.repo, checkout=ROOT)
    text = smoke.env_script(weird, {"HOME": "/h"})
    script = f'PATH=/usr/bin:/bin\n{text}\nprintf "%s\\n%s" "$FOVEA_STATE_DIR" "$PATH"'
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout
    state, path = out.split("\n")
    assert state == str(weird.root / "state")
    assert path == f"{weird.root / 'bin'}:{ROOT / '.venv' / 'bin'}:/usr/bin:/bin"


def test_env_script_disables_the_claude_autoupdater(cfg: Any) -> None:
    assert "export DISABLE_AUTOUPDATER=1" in smoke.env_script(cfg, {"HOME": "/h"})


@pytest.mark.parametrize("root", ["/", "~"])
def test_guard_refuses_root_or_home(tmp_path: Path, root: str) -> None:
    c = smoke.Config(root=Path(root).expanduser(), repo=None, checkout=ROOT)
    with pytest.raises(smoke.SmokeError):
        smoke.wipe_targets(c)


def test_guard_refuses_a_root_containing_the_checkout() -> None:
    c = smoke.Config(root=ROOT.parent, repo=None, checkout=ROOT)
    with pytest.raises(smoke.SmokeError):
        smoke.wipe_targets(c)


def test_wipe_targets_all_sit_inside_root(cfg: Any) -> None:
    targets = smoke.wipe_targets(cfg)
    assert targets
    assert all(t.is_relative_to(cfg.root) and t != cfg.root for t in targets)


def test_wipe_state_clears_only_targets_and_seeds_claude(cfg: Any, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("keep", encoding="utf-8")
    keep = cfg.root / "watch.log"
    for d in smoke.wipe_targets(cfg):
        (d / "nested").mkdir(parents=True)
        (d / "nested" / "f").write_text("x", encoding="utf-8")
    keep.write_text("log", encoding="utf-8")
    smoke.wipe_state(cfg)
    assert outside.read_text(encoding="utf-8") == "keep"
    assert keep.read_text(encoding="utf-8") == "log"
    assert not any((d / "nested").exists() for d in smoke.wipe_targets(cfg))
    state = json.loads((cfg.root / "claude" / ".claude.json").read_text(encoding="utf-8"))
    assert state["hasCompletedOnboarding"] is True
    assert state["projects"][str(cfg.repo.parent)]["hasTrustDialogAccepted"] is True


def test_clean_scratch_removes_worktrees_and_branches(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "scratch")
    git(repo, "worktree", "add", "-q", "-b", "Is1-a", str(tmp_path / "Is1-a"))
    git(repo, "branch", "Is2-b")
    git(repo, "switch", "-q", "-c", "Is3-c")
    removed = smoke.clean_scratch(repo)
    assert not (tmp_path / "Is1-a").exists()
    assert git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1
    assert git(repo, "branch", "--format=%(refname:short)").split() == ["main"]
    assert removed == [
        f"worktree {(tmp_path / 'Is1-a').resolve()}",
        "branch Is1-a",
        "branch Is2-b",
        "branch Is3-c",
    ]


@pytest.mark.parametrize("from_root", [True, False])
def test_clean_scratch_supports_a_bare_layout_from_root_or_main(
    tmp_path: Path, from_root: bool
) -> None:
    project, main = _bare_layout(tmp_path)
    git(main, "worktree", "add", "-q", "-b", "Is1-a", str(project / "Is1-a"))
    git(main, "branch", "Is2-b")
    removed = smoke.clean_scratch(project if from_root else main)
    assert main.exists()
    assert not (project / "Is1-a").exists()
    assert (
        git(main, "worktree", "list", "--porcelain").count("worktree ") == 2
    )  # the bare entry and main
    assert git(main, "branch", "--format=%(refname:short)").split() == ["main"]
    assert removed == [f"worktree {(project / 'Is1-a').resolve()}", "branch Is1-a", "branch Is2-b"]


@pytest.mark.parametrize("from_root", [True, False])
def test_clean_scratch_supports_a_non_main_default_in_a_bare_layout(
    tmp_path: Path, from_root: bool
) -> None:
    project, main = _bare_layout(tmp_path, default="trunk")
    assert smoke.clean_scratch(project if from_root else main) == []
    assert git(main, "branch", "--show-current") == "trunk"
    assert git(main, "branch", "--format=%(refname:short)").split() == ["trunk"]


def test_clean_scratch_refuses_a_bare_repo_with_no_default_checkout(tmp_path: Path) -> None:
    project, main = _bare_layout(tmp_path)
    git(project / ".git", "worktree", "remove", "--force", str(main))
    git(project / ".git", "worktree", "add", "-q", "-b", "Is1-a", str(project / "Is1-a"))
    with pytest.raises(smoke.SmokeError, match="no main checkout"):
        smoke.clean_scratch(project)
    assert (project / "Is1-a").exists()
    assert "Is1-a" in git(project / ".git", "branch", "--format=%(refname:short)")


def test_reset_refuses_a_non_default_bare_worktree_before_wiping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, main = _bare_layout(tmp_path)
    git(main, "worktree", "add", "-q", "-b", "Is1-a", str(project / "Is1-a"))
    c = smoke.Config(
        root=tmp_path / "smoke", repo=project / "Is1-a", checkout=_fake_checkout(tmp_path)
    )
    with pytest.raises(smoke.SmokeError, match="FOVEA_SMOKE_REPO"):
        smoke.reset(c)
    assert not c.root.exists()
    assert (project / "Is1-a").exists() and main.exists()


def test_reset_refuses_a_default_checkout_outside_the_bare_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, main = _bare_layout(tmp_path)
    git(project / ".git", "worktree", "remove", "--force", str(main))
    outside = tmp_path / "outside" / "main"
    outside.parent.mkdir()
    git(project / ".git", "worktree", "add", "-q", str(outside), "main")
    monkeypatch.setenv("SMOKE_RECORD", str(tmp_path / "record"))
    calls: list[list[str]] = []

    def daemon(argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        calls.append(argv)
        return _no_daemon(argv, env)

    monkeypatch.setattr(smoke, "_daemon_cli", daemon)
    c = smoke.Config(root=tmp_path / "smoke", repo=project, checkout=_fake_checkout(tmp_path))
    sentinel = c.root / "state" / "keep"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text("x", encoding="utf-8")
    with pytest.raises(smoke.SmokeError, match="checkout must be at"):
        smoke.reset(c)
    assert sentinel.exists()
    assert outside.exists()
    assert calls == []


@pytest.mark.parametrize("from_root", [True, False])
def test_reset_cleans_a_bare_layout_and_trusts_its_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, from_root: bool
) -> None:
    project, main = _bare_layout(tmp_path)
    git(main, "worktree", "add", "-q", "-b", "Is1-a", str(project / "Is1-a"))
    monkeypatch.setenv("SMOKE_RECORD", str(tmp_path / "record"))
    monkeypatch.setattr(smoke, "_daemon_cli", _no_daemon)
    c = smoke.Config(
        root=tmp_path / "smoke",
        repo=project if from_root else main,
        checkout=_fake_checkout(tmp_path),
    )
    smoke.reset(c)
    assert main.exists() and not (project / "Is1-a").exists()
    assert git(main, "branch", "--format=%(refname:short)").split() == ["main"]
    state = json.loads((c.root / "claude" / ".claude.json").read_text(encoding="utf-8"))
    assert state["projects"][str(main.parent)]["hasTrustDialogAccepted"] is True


@pytest.mark.parametrize("from_root", [True, False])
def test_inherited_instructions_cover_the_bare_layout_root(tmp_path: Path, from_root: bool) -> None:
    project, main = _bare_layout(tmp_path)
    (project / "CLAUDE.md").write_text("x", encoding="utf-8")
    (main / "CLAUDE.md").write_text("the checkout's own", encoding="utf-8")
    assert smoke.inherited_instructions(project if from_root else main) == [project / "CLAUDE.md"]


def test_reset_refuses_a_bare_layout_root_with_instructions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, main = _bare_layout(tmp_path)
    (project / "CLAUDE.md").write_text("x", encoding="utf-8")
    c = smoke.Config(root=tmp_path / "smoke", repo=main, checkout=_fake_checkout(tmp_path))
    with pytest.raises(smoke.SmokeError, match="CLAUDE.md"):
        smoke.reset(c)
    assert not c.root.exists()
    assert main.exists()


def test_seed_and_check_run_in_the_bare_layouts_default_checkout(tmp_path: Path) -> None:
    project, main = _bare_layout(tmp_path)
    c = smoke.Config(root=tmp_path / "smoke", repo=project, checkout=ROOT)
    created: list[Path] = []
    smoke.seed(
        c,
        1,
        run=lambda argv, cwd, body: created.append(cwd) or "url",
        templates=[("T", "B")],
        stamp="1",
        emit=lambda url: None,
    )
    assert created == [main]

    def probe(argv: list[str], cwd: Path, env: dict[str, str]) -> tuple[int, str]:
        assert cwd == main
        return 0, "NO"

    assert smoke.check(c, "line", run=probe, environ={"HOME": "/h"}) == {
        "claude": False,
        "opencode": False,
    }


def _bare_layout(tmp_path: Path, default: str = "main") -> tuple[Path, Path]:
    """`<project>/.git` bare, with the default-branch checkout at `<project>/<default>`."""
    source = make_repo(tmp_path / "source")
    if default != "main":
        git(source, "branch", "-M", default)
    project = tmp_path / "project"
    git(tmp_path, "clone", "-q", "--bare", str(source), str(project / ".git"))
    git(project / ".git", "worktree", "add", "-q", str(project / default), default)
    return project, project / default


def _fake_checkout(tmp_path: Path) -> Path:
    checkout = tmp_path / "checkout"
    fovea = checkout / ".venv" / "bin" / "fovea"
    fovea.parent.mkdir(parents=True)
    fovea.write_text(
        '#!/usr/bin/env bash\nprintf "%s\\n" "$@" "$XDG_CONFIG_HOME" "$OPENCODE_CONFIG_DIR" > "$SMOKE_RECORD"\n',
        encoding="utf-8",
    )
    fovea.chmod(0o755)
    return checkout


def _no_daemon(argv: list[str], env: dict[str, str]) -> tuple[int, str]:
    return (1, "not running") if argv[2] == "status" else (0, "no daemon running")


def test_reset_installs_into_the_smoke_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "record"
    monkeypatch.setenv("SMOKE_RECORD", str(record))
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "real-opencode"))
    c = smoke.Config(
        root=tmp_path / "smoke",
        repo=make_repo(tmp_path / "scratch"),
        checkout=_fake_checkout(tmp_path),
    )
    monkeypatch.setattr(smoke, "_daemon_cli", _no_daemon)
    smoke.reset(c)
    lines = record.read_text(encoding="utf-8").splitlines()
    assert lines == [
        "install",
        "--yes",
        "--bin-dir",
        str(c.root / "bin"),
        "--agy-dir",
        str(c.root / smoke.AGY_CONFIG),
        "--agy-cli-dir",
        str(c.root / smoke.AGY_CLI),
        "--repo",
        str(c.repo.resolve()),
        str(c.root / "config"),
        str(c.root / "config" / "opencode"),
    ]


def test_env_overrides_an_inherited_opencode_config_dir(cfg: Any) -> None:
    env = dict(smoke.smoke_env(cfg, {"HOME": "/h", "OPENCODE_CONFIG_DIR": "/real"}))
    assert env["OPENCODE_CONFIG_DIR"] == str(cfg.root / "config" / "opencode")


@pytest.mark.parametrize("as_worktree", [False, True])
def test_reset_refuses_the_checkouts_own_repo(tmp_path: Path, as_worktree: bool) -> None:
    repo = make_repo(tmp_path / "fovea")
    checkout = repo
    if as_worktree:
        checkout = tmp_path / "wt"
        git(repo, "worktree", "add", "-q", "-b", "Is9-x", str(checkout))
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=checkout)
    with pytest.raises(smoke.SmokeError, match="checkout"):
        smoke.reset(c)
    assert not c.root.exists()
    assert checkout.exists()


def test_reset_refuses_a_checkout_nested_in_a_scratch_worktree(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "scratch")
    wt = tmp_path / "Is1-a"
    git(repo, "worktree", "add", "-q", "-b", "Is1-a", str(wt))
    checkout = wt / "fovea"
    checkout.mkdir()
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=checkout)
    with pytest.raises(smoke.SmokeError, match="checkout"):
        smoke.reset(c)
    assert checkout.exists()


@pytest.mark.parametrize("sub", ["state", "bin"])
def test_reset_refuses_a_repo_inside_a_wipe_target(tmp_path: Path, sub: str) -> None:
    root = tmp_path / "smoke"
    repo = make_repo(root / sub / "scratch")
    c = smoke.Config(root=root, repo=repo, checkout=_fake_checkout(tmp_path))
    with pytest.raises(smoke.SmokeError, match="wipe"):
        smoke.reset(c)
    assert (repo / ".git").exists()


DAEMON_RUNNING = (
    "pid:     77133\n"
    "version: 2.1.346\n"
    "uptime:  3s\n"
    "origin:  foreground\n"
    "config:  {config}\n"
    "\nbg sessions:\n"
    "  control.sock: reachable\n"
    "  bg workers:   2 running (control.sock), 2 in roster.json\n"
)


def _reset_cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("SMOKE_RECORD", str(tmp_path / "record"))
    return smoke.Config(
        root=tmp_path / "smoke",
        repo=make_repo(tmp_path / "scratch"),
        checkout=_fake_checkout(tmp_path),
    )


def _running_daemon(
    config: Path, calls: list[Any], stop: tuple[int, str] = (0, "stopped\n")
) -> Any:
    def run(argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        calls.append((argv, env))
        return (0, DAEMON_RUNNING.format(config=config)) if argv[2] == "status" else stop

    return run


def test_reset_stops_only_the_smoke_profile_daemon_before_wiping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    c = _reset_cfg(tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "real-claude"))
    sentinel = c.root / "state" / "keep"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text("x", encoding="utf-8")
    calls: list[Any] = []

    def run(argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        calls.append((argv, env))
        if argv[2] == "status":
            return 0, DAEMON_RUNNING.format(config=c.root / "claude" / "daemon.json")
        assert sentinel.exists()
        return 0, "stopped\n"

    monkeypatch.setattr(smoke, "_daemon_cli", run)
    smoke.reset(c)
    assert [argv for argv, _ in calls] == [
        ["claude", "daemon", "status"],
        ["claude", "daemon", "stop", "--any"],
    ]
    for _, env in calls:
        assert env["CLAUDE_CONFIG_DIR"] == str(c.root / "claude")
    assert (
        "stopped smoke Claude daemon PID 77133 (2 background sessions)" in capsys.readouterr().out
    )
    assert not sentinel.exists()


def test_reset_reports_when_no_daemon_is_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    c = _reset_cfg(tmp_path, monkeypatch)
    monkeypatch.setattr(smoke, "_daemon_cli", _no_daemon)
    smoke.reset(c)
    assert "no smoke Claude daemon running" in capsys.readouterr().out


def test_reset_tolerates_a_missing_claude_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    c = _reset_cfg(tmp_path, monkeypatch)

    def missing(argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        raise FileNotFoundError("claude")

    monkeypatch.setattr(smoke, "_daemon_cli", missing)
    smoke.reset(c)
    assert "no smoke daemon to stop" in capsys.readouterr().out


def test_reset_aborts_before_deleting_when_the_daemon_stop_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = _reset_cfg(tmp_path, monkeypatch)
    sentinel = c.root / "state" / "keep"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text("x", encoding="utf-8")
    git(c.repo, "worktree", "add", "-q", "-b", "Is1-a", str(tmp_path / "Is1-a"))
    monkeypatch.setattr(
        smoke,
        "_daemon_cli",
        _running_daemon(c.root / "claude" / "daemon.json", [], stop=(1, "daemon busy")),
    )
    with pytest.raises(smoke.SmokeError, match="daemon stop"):
        smoke.reset(c)
    assert sentinel.exists()
    assert (tmp_path / "Is1-a").exists()
    assert "Is1-a" in git(c.repo, "branch", "--format=%(refname:short)")


def test_daemon_state_reads_pid_sessions_and_config() -> None:
    state = smoke.daemon_state(
        {}, run=lambda argv, env: (0, DAEMON_RUNNING.format(config="/cfg root/daemon.json"))
    )
    assert state == smoke.DaemonState(pid=77133, sessions=2, config=Path("/cfg root/daemon.json"))
    assert smoke.daemon_state({}, run=lambda argv, env: (1, "not running")) is None


def test_check_fails_when_a_pre_reset_daemon_is_still_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    c = smoke.Config(root=tmp_path / "smoke", repo=make_repo(tmp_path / "scratch"), checkout=ROOT)
    monkeypatch.setattr(
        smoke, "_daemon_cli", _running_daemon(c.root / "claude" / "daemon.json", [])
    )
    monkeypatch.setattr(smoke, "check", lambda *a, **k: pytest.fail("probed"))
    assert smoke.run_check(c) == 1
    out = capsys.readouterr().out
    assert "77133" in out and "scripts/smoke reset" in out


def test_check_ignores_a_daemon_started_after_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    c = smoke.Config(
        root=tmp_path / "smoke root", repo=make_repo(tmp_path / "scratch"), checkout=ROOT
    )
    config = c.root / "claude" / "daemon.json"
    config.parent.mkdir(parents=True)
    config.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(smoke, "_daemon_cli", _running_daemon(config, []))
    monkeypatch.setattr(smoke, "check", lambda *a, **k: pytest.fail("probed"))
    assert smoke.run_check(c) == 0


def test_check_ignores_a_missing_claude_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    c = smoke.Config(root=tmp_path / "smoke", repo=make_repo(tmp_path / "scratch"), checkout=ROOT)

    def missing(argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        raise FileNotFoundError("claude")

    monkeypatch.setattr(smoke, "_daemon_cli", missing)
    assert smoke.run_check(c) == 0


def test_seed_reports_issues_created_before_a_failure(cfg: Any) -> None:
    make_repo(cfg.repo)
    created: list[str] = []

    def run(argv: list[str], cwd: Path, body: str) -> str:
        if len(created) == 1:
            raise smoke.SmokeError("gh issue create failed")
        return "https://github.com/o/r/issues/1"

    with pytest.raises(smoke.SmokeError):
        smoke.seed(cfg, 3, run=run, templates=[("T", "B")], stamp="1", emit=created.append)
    assert created == ["https://github.com/o/r/issues/1"]


def test_scan_skips_a_file_that_vanishes_mid_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "keep").write_text("1", encoding="utf-8")
    (tmp_path / "gone.tmp").write_text("1", encoding="utf-8")
    real_stat = Path.stat

    def stat(self: Path, **kw: Any) -> Any:
        if self.name == "gone.tmp":
            raise FileNotFoundError(self)
        return real_stat(self, **kw)

    monkeypatch.setattr(Path, "stat", stat)
    assert list(smoke.scan(tmp_path)) == ["keep"]


def test_issue_specs_cycle_templates_with_unique_titles() -> None:
    templates = [("Add a", "body a"), ("Add b", "body b")]
    specs = smoke.issue_specs(3, templates, stamp="1200")
    assert [s[1] for s in specs] == ["body a", "body b", "body a"]
    assert [s[0] for s in specs] == [
        "Add a [smoke 1200.1]",
        "Add b [smoke 1200.2]",
        "Add a [smoke 1200.3]",
    ]


@pytest.mark.parametrize("n", [0, -1])
def test_issue_specs_refuse_a_non_positive_count(n: int) -> None:
    with pytest.raises(smoke.SmokeError, match="positive"):
        smoke.issue_specs(n, [("T", "B")], stamp="1")


def test_bundled_templates_ask_for_a_module_and_tests() -> None:
    templates = smoke.load_templates()
    assert len(templates) == 16
    for title, body in templates:
        assert title and not title.startswith("#")
        assert ".py" in body and "pytest" in body
        assert "## Acceptance criteria" in body


def test_bundled_templates_are_distinct_scenarios() -> None:
    templates = smoke.load_templates()
    assert len({title for title, _ in templates}) == 16
    assert len({module for _, body in templates for module in _modules(body)}) == 16
    assert len({test for _, body in templates for test in _tests(body)}) == 16


def test_bundled_templates_scope_module_and_test_paths_to_the_run() -> None:
    for _, body in smoke.load_templates():
        modules, tests = _modules(body), _tests(body)
        assert len(modules) == 1 and modules[0].endswith("_{run}.py")
        assert len(tests) == 1 and tests[0].endswith("_{run}.py")
        assert "{run}" in body


def test_issue_specs_substitute_the_run_stamp_into_paths() -> None:
    specs = smoke.issue_specs(
        1, [("T", "`smoke/slug_{run}.py` and `tests/test_slug_{run}.py`")], stamp="143000"
    )
    assert specs[0][1] == "`smoke/slug_143000_1.py` and `tests/test_slug_143000_1.py`"


def _paths(body: str) -> list[str]:
    return re.findall(r"`((?:smoke|tests)/[^`]+\.py)`", body)


def _modules(body: str) -> list[str]:
    return re.findall(r"`(smoke/[^`]+\.py)`", body)


def _tests(body: str) -> list[str]:
    return re.findall(r"`(tests/[^`]+\.py)`", body)


def test_issue_specs_give_every_ticket_distinct_paths() -> None:
    specs = smoke.issue_specs(5, smoke.load_templates(), stamp="143000")
    paths = [path for _, body in specs for path in _paths(body)]
    assert len(paths) == len(set(paths))


def test_seed_uses_a_unique_stamp_for_each_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(smoke.time, "strftime", lambda fmt: "143000")
    repo = make_repo(tmp_path / "scratch")
    bodies: list[str] = []
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    for _ in range(2):
        smoke.seed(
            c, 1, run=lambda argv, cwd, body: bodies.append(body) or "url", emit=lambda url: None
        )
    first, second = (_paths(body) for body in bodies)
    assert first and set(first).isdisjoint(second)


def test_a_fresh_ticket_needs_code_earlier_runs_merges_cannot_supply(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "scratch")
    earlier = smoke.issue_specs(1, smoke.load_templates(), stamp="111111")[0][1]
    for rel in _paths(earlier):
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# earlier run\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "earlier run merged")
    merged_head = git(repo, "rev-parse", "HEAD")

    bodies: list[str] = []
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    smoke.seed(
        c,
        1,
        run=lambda argv, cwd, body: bodies.append(body) or "url",
        stamp="222222",
        emit=lambda url: None,
    )
    fresh = _paths(bodies[0])
    assert fresh and fresh != _paths(earlier)
    assert all((repo / rel).exists() for rel in _paths(earlier))
    assert not any((repo / rel).exists() for rel in fresh)
    assert git(repo, "rev-parse", "HEAD") == merged_head


def test_seed_creates_issues_with_gh_in_the_scratch_repo(cfg: Any) -> None:
    make_repo(cfg.repo)
    calls: list[tuple[list[str], Path, str]] = []

    def run(argv: list[str], cwd: Path, body: str) -> str:
        calls.append((argv, cwd, body))
        return f"https://github.com/o/r/issues/{len(calls)}"

    urls: list[str] = []
    smoke.seed(cfg, 2, run=run, templates=[("T", "B")], stamp="1", emit=urls.append)
    assert urls == ["https://github.com/o/r/issues/1", "https://github.com/o/r/issues/2"]
    argv, cwd, body = calls[0]
    assert argv[:3] == ["gh", "issue", "create"] and "T [smoke 1.1]" in argv
    assert (cwd, body) == (cfg.repo, "B")


def _seed_calls(cfg: Any, n: int, stamp: str, **kwargs: Any) -> tuple[list[str], list[str]]:
    calls: list[tuple[list[str], Path, str]] = []
    urls: list[str] = []
    smoke.seed(
        cfg,
        n,
        run=lambda argv, cwd, body: (
            calls.append((argv, cwd, body)) or f"https://github.com/o/r/issues/{len(calls)}"
        ),
        stamp=stamp,
        emit=urls.append,
        **kwargs,
    )
    titles = [argv[argv.index("--title") + 1] for argv, _, _ in calls]
    return titles, [body for _, _, body in calls]


def test_seed_full_pool_opens_distinct_titles_modules_and_pytest_files(cfg: Any) -> None:
    make_repo(cfg.repo)
    titles, bodies = _seed_calls(cfg, 16, "143000")
    modules = [_modules(body)[0] for body in bodies]
    tests = [_tests(body)[0] for body in bodies]
    assert len(titles) == len(set(titles)) == 16
    assert len(modules) == len(set(modules)) == 16
    assert len(tests) == len(set(tests)) == 16
    assert all("_{run}" not in path for path in modules + tests)
    assert all("143000_" in path for path in modules + tests)


def test_seed_fewer_than_the_pool_opens_only_that_many(cfg: Any) -> None:
    make_repo(cfg.repo)
    titles, bodies = _seed_calls(cfg, 3, "143000")
    assert len(titles) == len(bodies) == 3
    assert len(set(_modules(body)[0] for body in bodies)) == 3


def test_seed_more_than_the_pool_cycles_templates_with_unique_titles_and_paths(cfg: Any) -> None:
    make_repo(cfg.repo)
    titles, bodies = _seed_calls(cfg, 20, "143000")
    modules = [_modules(body)[0] for body in bodies]
    tests = [_tests(body)[0] for body in bodies]
    assert len(titles) == len(set(titles)) == 20
    assert len(modules) == len(set(modules)) == 20
    assert len(tests) == len(set(tests)) == 20
    assert all("143000_" in path for path in modules + tests)

    def template(path: str) -> str:
        return re.sub(r"_\d+_\d+\.py$", "", path)

    assert template(modules[16]) == template(modules[0])
    assert template(tests[16]) == template(tests[0])


def test_seed_advances_a_rotation_cursor_across_runs(cfg: Any) -> None:
    make_repo(cfg.repo)
    templates = [("A", "body a"), ("B", "body b"), ("C", "body c")]
    seen = []
    for n, stamp in [(1, "1"), (1, "2"), (2, "3"), (1, "4")]:
        titles, _ = _seed_calls(cfg, n, stamp, templates=templates)
        seen.append([title.split(" [smoke")[0] for title in titles])
    assert seen == [["A"], ["B"], ["C", "A"], ["B"]]


def test_seed_advances_the_cursor_only_past_issues_it_created(cfg: Any) -> None:
    make_repo(cfg.repo)
    templates = [("A", "body a"), ("B", "body b")]
    attempts = 0

    def run(argv: list[str], cwd: Path, body: str) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            raise smoke.SmokeError("gh issue create failed")
        return "url"

    with pytest.raises(smoke.SmokeError):
        smoke.seed(cfg, 2, run=run, templates=templates, stamp="1", emit=lambda _: None)
    titles, _ = _seed_calls(cfg, 1, "2", templates=templates)
    assert titles == ["B [smoke 2.1]"]


def test_seed_advances_the_cursor_before_emitting_each_url(cfg: Any) -> None:
    make_repo(cfg.repo)
    templates = [("A", "a"), ("B", "b")]

    def broken_emit(url: str) -> None:
        raise BrokenPipeError("closed")

    with pytest.raises(BrokenPipeError):
        smoke.seed(
            cfg,
            1,
            run=lambda argv, cwd, body: "url",
            templates=templates,
            stamp="1",
            emit=broken_emit,
        )
    titles, _ = _seed_calls(cfg, 1, "2", templates=templates)
    assert titles == ["B [smoke 2.1]"]


def test_concurrent_seeds_serialize_cursor_updates(cfg: Any) -> None:
    make_repo(cfg.repo)
    templates = [("A", "a"), ("B", "b"), ("C", "c"), ("D", "d")]
    second_entered = threading.Event()
    guard = threading.Lock()
    calls = 0
    titles: list[str] = []

    def run(argv: list[str], cwd: Path, body: str) -> str:
        nonlocal calls
        with guard:
            calls += 1
            call_number = calls
            titles.append(argv[argv.index("--title") + 1].split(" [smoke")[0])
        if call_number == 1:
            second_entered.wait(timeout=0.2)
        else:
            second_entered.set()
        return "url"

    def seed_batch(stamp: str) -> None:
        smoke.seed(cfg, 2, run=run, templates=templates, stamp=stamp, emit=lambda _: None)

    threads = [threading.Thread(target=seed_batch, args=(stamp,)) for stamp in ("1", "2")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(titles) == ["A", "B", "C", "D"]


def test_reset_clears_the_seed_rotation_cursor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = _reset_cfg(tmp_path, monkeypatch)
    monkeypatch.setattr(smoke, "_daemon_cli", _no_daemon)
    smoke.seed(c, 1, run=lambda argv, cwd, body: "url", templates=[("A", "a")], stamp="1")
    assert (c.root / smoke.SEED_CURSOR).exists()
    smoke.reset(c)
    assert not (c.root / smoke.SEED_CURSOR).exists()


def test_seed_lock_sits_outside_wipe_targets(cfg: Any) -> None:
    lock = cfg.root / smoke.SEED_LOCK
    assert not any(lock.is_relative_to(target) for target in smoke.wipe_targets(cfg))


def test_reset_waits_for_a_seed_before_wiping_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = _reset_cfg(tmp_path, monkeypatch)
    monkeypatch.setattr(smoke, "_daemon_cli", _no_daemon)
    cursor = c.root / smoke.SEED_CURSOR
    cursor.parent.mkdir(parents=True)
    cursor.write_text("3\n", encoding="utf-8")
    errors: list[BaseException] = []
    done = threading.Event()

    def do_reset() -> None:
        try:
            smoke.reset(c)
        except BaseException as exc:
            errors.append(exc)
        finally:
            done.set()

    with smoke._seed_lock(c):
        thread = threading.Thread(target=do_reset)
        thread.start()
        assert not done.wait(timeout=0.3)
        cursor.write_text("4\n", encoding="utf-8")
    thread.join()
    assert not errors
    assert not cursor.exists()


def _clone_with_remote(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    repo = tmp_path / "scratch"
    git(tmp_path, "clone", "-q", str(remote), str(repo))
    git(repo, "checkout", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "T")
    git(repo, "config", "commit.gpgsign", "false")
    (repo / "README.md").write_text("x\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "init")
    git(repo, "push", "-q", "-u", "origin", "main")
    return remote, repo


@pytest.mark.parametrize("present", [("smoke", "tests"), ("smoke",), ("tests",)])
def test_rollback_deletes_directories_commits_and_pushes_one_or_both(
    tmp_path: Path, present: tuple[str, ...]
) -> None:
    remote, repo = _clone_with_remote(tmp_path)
    for name in present:
        (repo / name).mkdir()
        (repo / name / "seed.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "seeded")
    git(repo, "push", "-q", "origin", "main")
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    messages: list[str] = []
    smoke.rollback(c, emit=messages.append)
    assert not (repo / "smoke").exists() and not (repo / "tests").exists()
    assert git(repo, "status", "--porcelain") == ""
    assert "Remove seeded smoke scenarios" in git(repo, "log", "-1", "--pretty=%s")
    tree = git(remote, "ls-tree", "-r", "--name-only", "main").splitlines()
    assert tree == ["README.md"]
    assert messages and "rolled back" in messages[0]


def test_rollback_with_neither_directory_is_a_clear_noop(tmp_path: Path) -> None:
    remote, repo = _clone_with_remote(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    messages: list[str] = []
    smoke.rollback(c, emit=messages.append)
    assert git(repo, "rev-parse", "HEAD") == head
    assert len(git(remote, "log", "--oneline", "main").splitlines()) == 1
    assert len(messages) == 1
    assert "nothing to roll back" in messages[0]
    assert "smoke/" in messages[0] and "tests/" in messages[0]


def test_rollback_noop_leaves_a_non_default_branch_checked_out(tmp_path: Path) -> None:
    _, repo = _clone_with_remote(tmp_path)
    git(repo, "checkout", "-q", "-b", "feature")
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    messages: list[str] = []
    smoke.rollback(c, emit=messages.append)
    assert git(repo, "branch", "--show-current") == "feature"
    assert len(messages) == 1 and "nothing to roll back" in messages[0]


def test_rollback_noop_ignores_untracked_dirs_on_a_non_default_branch(
    tmp_path: Path,
) -> None:
    _, repo = _clone_with_remote(tmp_path)
    git(repo, "checkout", "-q", "-b", "feature")
    (repo / "smoke").mkdir()
    (repo / "smoke" / "seed.py").write_text("x = 1\n", encoding="utf-8")
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    messages: list[str] = []
    smoke.rollback(c, emit=messages.append)
    assert git(repo, "branch", "--show-current") == "feature"
    assert (repo / "smoke" / "seed.py").read_text(encoding="utf-8") == "x = 1\n"
    assert len(messages) == 1 and "nothing to roll back" in messages[0]


def test_rollback_noop_leaves_a_detached_head_detached(tmp_path: Path) -> None:
    _, repo = _clone_with_remote(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "--detach", head)
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    smoke.rollback(c, emit=lambda _: None)
    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"


def test_rollback_removes_default_branch_dirs_while_on_a_feature_branch(
    tmp_path: Path,
) -> None:
    remote, repo = _clone_with_remote(tmp_path)
    (repo / "smoke").mkdir()
    (repo / "smoke" / "seed.py").write_text("x\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "seeded")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "-b", "feature", "HEAD~1")
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    smoke.rollback(c, emit=lambda _: None)
    assert not (repo / "smoke").exists()
    assert git(remote, "ls-tree", "-r", "--name-only", "main") == "README.md"


@pytest.mark.parametrize("removal", ["rmtree", "git-rm"])
def test_rollback_removes_tracked_dirs_deleted_locally(tmp_path: Path, removal: str) -> None:
    remote, repo = _clone_with_remote(tmp_path)
    for name in ("smoke", "tests"):
        (repo / name).mkdir()
        (repo / name / "seed.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "seeded")
    git(repo, "push", "-q", "origin", "main")
    if removal == "rmtree":
        shutil.rmtree(repo / "tests")
    else:
        git(repo, "rm", "-q", "-r", "tests")
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    smoke.rollback(c, emit=lambda _: None)
    assert not (repo / "smoke").exists() and not (repo / "tests").exists()
    assert git(repo, "status", "--porcelain") == ""
    assert git(remote, "ls-tree", "-r", "--name-only", "main") == "README.md"


def test_rollback_restores_already_moved_dirs_when_a_later_move_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, repo = _clone_with_remote(tmp_path)
    for name in ("smoke", "tests"):
        (repo / name).mkdir()
        (repo / name / "seed.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "seeded")
    git(repo, "push", "-q", "origin", "main")
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    real_move = smoke.shutil.move
    calls = 0

    def flaky_move(src: Any, dst: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("disk full")
        return real_move(src, dst)

    monkeypatch.setattr(smoke.shutil, "move", flaky_move)
    with pytest.raises(OSError, match="disk full"):
        smoke.rollback(c, emit=lambda _: None)
    assert (repo / "smoke" / "seed.py").read_text(encoding="utf-8") == "x = 1\n"
    assert (repo / "tests" / "seed.py").read_text(encoding="utf-8") == "x = 1\n"
    assert git(repo, "status", "--porcelain") == ""
    assert git(remote, "ls-tree", "-r", "--name-only", "main").splitlines() == [
        "README.md",
        "smoke/seed.py",
        "tests/seed.py",
    ]


def test_rollback_failure_restores_the_original_branch(tmp_path: Path) -> None:
    remote, repo = _clone_with_remote(tmp_path)
    (repo / "smoke").mkdir()
    (repo / "smoke" / "seed.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "seeded")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "-b", "feature")
    _advance_remote(tmp_path, remote)
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    with pytest.raises(smoke.SmokeError, match="push"):
        smoke.rollback(c, emit=lambda _: None)
    assert git(repo, "branch", "--show-current") == "feature"
    assert (repo / "smoke" / "seed.py").read_text(encoding="utf-8") == "x = 1\n"
    assert git(repo, "status", "--porcelain") == ""


def test_rollback_failure_restores_a_detached_head(tmp_path: Path) -> None:
    remote, repo = _clone_with_remote(tmp_path)
    (repo / "smoke").mkdir()
    (repo / "smoke" / "seed.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "seeded")
    git(repo, "push", "-q", "origin", "main")
    detached = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "--detach", detached)
    _advance_remote(tmp_path, remote)
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    with pytest.raises(smoke.SmokeError, match="push"):
        smoke.rollback(c, emit=lambda _: None)
    assert git(repo, "rev-parse", "HEAD") == detached
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"
    assert (repo / "smoke" / "seed.py").read_text(encoding="utf-8") == "x = 1\n"
    assert git(repo, "status", "--porcelain") == ""


def _advance_remote(tmp_path: Path, remote: Path) -> None:
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(remote), str(other))
    git(other, "config", "user.email", "t@example.com")
    git(other, "config", "user.name", "T")
    git(other, "config", "commit.gpgsign", "false")
    (other / "remote.txt").write_text("y\n", encoding="utf-8")
    git(other, "add", ".")
    git(other, "commit", "-q", "-m", "remote change")
    git(other, "push", "-q", "origin", "main")


def test_rollback_does_not_force_push(tmp_path: Path) -> None:
    remote, repo = _clone_with_remote(tmp_path)
    (repo / "smoke").mkdir()
    (repo / "smoke" / "seed.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "seeded")
    git(repo, "push", "-q", "origin", "main")
    seeded = git(repo, "rev-parse", "HEAD")
    _advance_remote(tmp_path, remote)
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    with pytest.raises(smoke.SmokeError, match="push"):
        smoke.rollback(c, emit=lambda _: None)
    assert "smoke/seed.py" in git(remote, "ls-tree", "-r", "--name-only", "main")
    assert git(repo, "rev-parse", "HEAD") == seeded
    assert git(repo, "status", "--porcelain") == ""
    assert (repo / "smoke" / "seed.py").exists()


def test_rollback_retries_after_a_rejected_push_once_the_remote_is_merged(tmp_path: Path) -> None:
    remote, repo = _clone_with_remote(tmp_path)
    (repo / "smoke").mkdir()
    (repo / "smoke" / "seed.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "seeded")
    git(repo, "push", "-q", "origin", "main")
    _advance_remote(tmp_path, remote)
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    with pytest.raises(smoke.SmokeError, match="push"):
        smoke.rollback(c, emit=lambda _: None)
    git(repo, "pull", "-q", "--ff-only")
    smoke.rollback(c, emit=lambda _: None)
    assert git(remote, "ls-tree", "-r", "--name-only", "main").splitlines() == [
        "README.md",
        "remote.txt",
    ]
    assert not (repo / "smoke").exists()
    assert git(repo, "status", "--porcelain") == ""


def test_rollback_handles_one_tracked_directory_alongside_an_untracked_one(
    tmp_path: Path,
) -> None:
    remote, repo = _clone_with_remote(tmp_path)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_seed.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "seeded")
    git(repo, "push", "-q", "origin", "main")
    (repo / "smoke").mkdir()
    (repo / "smoke" / "u.py").write_text("y\n", encoding="utf-8")
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    smoke.rollback(c, emit=lambda _: None)
    assert not (repo / "smoke").exists() and not (repo / "tests").exists()
    assert git(repo, "status", "--porcelain") == ""
    assert git(remote, "ls-tree", "-r", "--name-only", "main") == "README.md"


def test_rollback_restores_untracked_files_when_a_push_is_rejected(tmp_path: Path) -> None:
    remote, repo = _clone_with_remote(tmp_path)
    (repo / "smoke").mkdir()
    (repo / "smoke" / "seed.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "seeded")
    git(repo, "push", "-q", "origin", "main")
    (repo / "smoke" / "extra.txt").write_text("untracked\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "u.py").write_text("untracked\n", encoding="utf-8")
    (repo / "other.txt").write_text("staged\n", encoding="utf-8")
    git(repo, "add", "other.txt")
    before = git(repo, "status", "--porcelain")
    cached = git(repo, "diff", "--cached")
    _advance_remote(tmp_path, remote)
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    with pytest.raises(smoke.SmokeError, match="push"):
        smoke.rollback(c, emit=lambda _: None)
    assert (repo / "smoke" / "seed.py").exists()
    assert (repo / "smoke" / "extra.txt").read_text(encoding="utf-8") == "untracked\n"
    assert (repo / "tests" / "u.py").exists()
    assert git(repo, "status", "--porcelain") == before
    assert git(repo, "diff", "--cached") == cached


def test_rollback_restores_files_when_the_commit_fails(tmp_path: Path) -> None:
    remote, repo = _clone_with_remote(tmp_path)
    (repo / "smoke").mkdir()
    (repo / "smoke" / "seed.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "seeded")
    git(repo, "push", "-q", "origin", "main")
    (repo / "smoke" / "seed.py").write_text("edited\n", encoding="utf-8")
    (repo / "smoke" / "new.py").write_text("new\n", encoding="utf-8")
    (repo / "other.txt").write_text("staged\n", encoding="utf-8")
    git(repo, "add", "smoke", "other.txt")
    before = git(repo, "status", "--porcelain")
    cached = git(repo, "diff", "--cached")
    head = git(repo, "rev-parse", "HEAD")
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    with pytest.raises(smoke.SmokeError, match="commit"):
        smoke.rollback(c, emit=lambda _: None)
    assert (repo / "smoke" / "seed.py").read_text(encoding="utf-8") == "edited\n"
    assert (repo / "smoke" / "new.py").exists()
    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "status", "--porcelain") == before
    assert git(repo, "diff", "--cached") == cached


def test_rollback_restores_files_when_the_index_is_locked(tmp_path: Path) -> None:
    remote, repo = _clone_with_remote(tmp_path)
    (repo / "smoke").mkdir()
    (repo / "smoke" / "seed.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "seeded")
    git(repo, "push", "-q", "origin", "main")
    (repo / "smoke" / "extra.txt").write_text("untracked\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "u.py").write_text("untracked\n", encoding="utf-8")
    head = git(repo, "rev-parse", "HEAD")
    lock = repo / ".git" / "index.lock"
    lock.write_text("", encoding="utf-8")
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    with pytest.raises(smoke.SmokeError, match="index.lock"):
        smoke.rollback(c, emit=lambda _: None)
    assert (repo / "smoke" / "seed.py").exists()
    assert (repo / "smoke" / "extra.txt").exists()
    assert (repo / "tests" / "u.py").exists()
    assert git(repo, "rev-parse", "HEAD") == head
    lock.unlink()
    assert git(repo, "status", "--porcelain") == "?? smoke/extra.txt\n?? tests/"


def test_restore_index_respects_an_existing_lock(tmp_path: Path) -> None:
    backup = tmp_path / "backup"
    backup.write_bytes(b"saved")
    index = tmp_path / "index"
    index.write_bytes(b"live")
    lock = tmp_path / "index.lock"
    lock.write_text("other process", encoding="utf-8")
    smoke._restore_index(backup, index)
    assert index.read_bytes() == b"live"
    assert lock.read_text(encoding="utf-8") == "other process"
    lock.unlink()
    smoke._restore_index(backup, index)
    assert index.read_bytes() == b"saved"
    assert not lock.exists()


def test_rollback_commits_only_the_smoke_directories(tmp_path: Path) -> None:
    remote, repo = _clone_with_remote(tmp_path)
    (repo / "smoke").mkdir()
    (repo / "smoke" / "seed.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "seeded")
    git(repo, "push", "-q", "origin", "main")
    (repo / "other.txt").write_text("keep me\n", encoding="utf-8")
    git(repo, "add", "other.txt")
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    smoke.rollback(c, emit=lambda _: None)
    assert git(remote, "ls-tree", "-r", "--name-only", "main") == "README.md"
    assert "other.txt" in git(repo, "status", "--porcelain")
    assert "other.txt" not in git(repo, "show", "--name-only", "--pretty=", "HEAD").splitlines()


def test_rollback_refuses_the_checkouts_own_repo(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "fovea")
    (repo / "smoke").mkdir()
    (repo / "smoke" / "seed.py").write_text("x\n", encoding="utf-8")
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=repo)
    with pytest.raises(smoke.SmokeError, match="checkout"):
        smoke.rollback(c, emit=lambda _: None)
    assert (repo / "smoke" / "seed.py").exists()


def test_rollback_refuses_a_repo_inside_a_wipe_target(tmp_path: Path) -> None:
    root = tmp_path / "smoke"
    repo = make_repo(root / "bin" / "scratch")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_seed.py").write_text("x\n", encoding="utf-8")
    c = smoke.Config(root=root, repo=repo, checkout=ROOT)
    with pytest.raises(smoke.SmokeError, match="wipe"):
        smoke.rollback(c, emit=lambda _: None)
    assert (repo / "tests" / "test_seed.py").exists()


def test_rollback_refuses_a_repo_with_inherited_instructions(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").write_text("x\n", encoding="utf-8")
    repo = make_repo(tmp_path / "scratch")
    (repo / "smoke").mkdir()
    (repo / "smoke" / "seed.py").write_text("x\n", encoding="utf-8")
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    with pytest.raises(smoke.SmokeError, match="CLAUDE.md"):
        smoke.rollback(c, emit=lambda _: None)
    assert (repo / "smoke" / "seed.py").exists()


@pytest.mark.parametrize("from_root", [True, False])
def test_rollback_uses_the_bare_layouts_default_checkout_and_pushes(
    tmp_path: Path, from_root: bool
) -> None:
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-q", "-b", "main")
    git(source, "config", "user.email", "t@example.com")
    git(source, "config", "user.name", "T")
    git(source, "config", "commit.gpgsign", "false")
    (source / "README.md").write_text("x\n", encoding="utf-8")
    git(source, "add", ".")
    git(source, "commit", "-q", "-m", "init")
    git(source, "remote", "add", "origin", str(remote))
    git(source, "push", "-q", "-u", "origin", "main")
    project = tmp_path / "project"
    git(tmp_path, "clone", "-q", "--bare", str(remote), str(project / ".git"))
    git(project / ".git", "worktree", "add", "-q", str(project / "main"), "main")
    git(project / ".git", "config", "user.email", "t@example.com")
    git(project / ".git", "config", "user.name", "T")
    git(project / ".git", "config", "commit.gpgsign", "false")
    main = project / "main"
    (main / "smoke").mkdir()
    (main / "smoke" / "seed.py").write_text("x\n", encoding="utf-8")
    (main / "tests").mkdir()
    (main / "tests" / "test_seed.py").write_text("x\n", encoding="utf-8")
    git(main, "add", ".")
    git(main, "commit", "-q", "-m", "seeded")
    git(main, "push", "-q", "origin", "main")
    c = smoke.Config(root=tmp_path / "smoke", repo=project if from_root else main, checkout=ROOT)
    smoke.rollback(c, emit=lambda _: None)
    assert not (main / "smoke").exists() and not (main / "tests").exists()
    assert git(remote, "ls-tree", "-r", "--name-only", "main") == "README.md"


def test_changed_files_reports_new_modified_and_removed(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "sub" / "b"
    a.write_text("1", encoding="utf-8")
    before = smoke.scan(tmp_path)
    b.parent.mkdir()
    b.write_text("1", encoding="utf-8")
    a.unlink()
    assert smoke.changed_files(before, smoke.scan(tmp_path)) == ["a", "sub/b"]


def test_scan_ignores_the_disposable_cache_that_fovea_list_writes(tmp_path: Path) -> None:
    (tmp_path / "cache" / "prs").mkdir(parents=True)
    (tmp_path / "cache" / "prs" / "acme__widget__11.json").write_text("{}")
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "claude-x.json").write_text("{}")
    assert list(smoke.scan(tmp_path)) == ["sessions/claude-x.json"]


def test_scan_of_a_missing_dir_is_empty(tmp_path: Path) -> None:
    assert smoke.scan(tmp_path / "nope") == {}


def test_watch_tick_appends_labeled_list_output_and_echoes_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = tmp_path / "watch.log"
    smoke.append_entry(log, "2026-12-10T12:00:00", ["sessions/x.json"], "LIST OUTPUT\n")
    smoke.append_entry(log, "2026-12-10T12:00:01", ["open/y.json", "z"], "MORE\n")
    expected = (
        "=== 2026-12-10T12:00:00 sessions/x.json\nLIST OUTPUT\n\n"
        "=== 2026-12-10T12:00:01 open/y.json z\nMORE\n\n"
    )
    assert log.read_text(encoding="utf-8") == expected
    assert capsys.readouterr().out == expected


@pytest.mark.parametrize("name", ["CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md"])
def test_inherited_instructions_finds_files_above_the_scratch_repo(
    tmp_path: Path, name: str
) -> None:
    (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / name).write_text("x", encoding="utf-8")
    repo = make_repo(tmp_path / "src" / "scratch")
    (repo / "CLAUDE.md").write_text("project's own", encoding="utf-8")
    assert smoke.inherited_instructions(repo) == [(tmp_path / name).resolve()]


def test_reset_refuses_a_repo_that_inherits_instructions(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").write_text("x", encoding="utf-8")
    c = smoke.Config(root=tmp_path / "smoke", repo=make_repo(tmp_path / "scratch"), checkout=ROOT)
    with pytest.raises(smoke.SmokeError, match="CLAUDE.md"):
        smoke.reset(c)
    assert not c.root.exists()


def test_canary_is_the_longest_line_capped(tmp_path: Path) -> None:
    md = tmp_path / "CLAUDE.md"
    md.write_text("# Head\n\nshort\n  a much longer distinctive line  \n", encoding="utf-8")
    assert smoke.canary(md) == "a much longer distinctive line"
    md.write_text("x" * 300, encoding="utf-8")
    assert smoke.canary(md) == "x" * smoke.CANARY_MAX


def test_canary_of_a_missing_file_is_none(tmp_path: Path) -> None:
    assert smoke.canary(tmp_path / "nope.md") is None


def write_owner_skill(path: Path, extra: str = "") -> None:
    name = path.parent.name if path.name == "SKILL.md" else path.stem
    path.parent.mkdir(parents=True, exist_ok=True)
    text = f"---\nname: {name}\ndescription: An owner skill\n{extra}---\n"
    path.write_text(text, encoding="utf-8")


def owner_skill_id(home: Path, exclude: Any = ()) -> str | None:
    skill = smoke.agents_skill(home, exclude=exclude)
    return None if skill is None else skill.id


def test_agents_skill_names_a_skill_in_the_owners_directory(tmp_path: Path) -> None:
    write_owner_skill(tmp_path / ".agents" / "skills" / "owner-skill" / "SKILL.md")
    assert owner_skill_id(tmp_path) == "owner-skill"


def test_agents_skill_accepts_a_top_level_markdown_skill(tmp_path: Path) -> None:
    skills = tmp_path / ".agents" / "skills"
    skills.mkdir(parents=True)
    write_owner_skill(skills / "owner-skill.md")
    assert owner_skill_id(tmp_path) == "owner-skill"


def test_agents_skill_finds_a_nested_skill(tmp_path: Path) -> None:
    write_owner_skill(tmp_path / ".agents" / "skills" / "teams" / "release" / "SKILL.md")
    skill = smoke.agents_skill(tmp_path)
    assert skill is not None
    assert (skill.id, skill.name, skill.path) == ("release", "release", "teams/release")


def test_agents_skill_skips_unadvertised_skills(tmp_path: Path) -> None:
    skills = tmp_path / ".agents" / "skills"
    (skills / "alpha").mkdir(parents=True)
    (skills / "alpha" / "SKILL.md").write_text("---\nname: alpha\n---\n", encoding="utf-8")
    write_owner_skill(skills / "beta" / "SKILL.md")
    write_owner_skill(skills / "zeta" / "SKILL.md")
    assert owner_skill_id(tmp_path) == "beta"


def test_agents_skill_accepts_an_empty_description(tmp_path: Path) -> None:
    skills = tmp_path / ".agents" / "skills"
    (skills / "alpha").mkdir(parents=True)
    (skills / "alpha" / "SKILL.md").write_text(
        '---\nname: alpha\ndescription: ""\n---\n', encoding="utf-8"
    )
    assert owner_skill_id(tmp_path) == "alpha"


@pytest.mark.parametrize("description", ["Use when: reviewing PRs", "[Tag] reviewing PRs"])
def test_agents_skill_parses_frontmatter_opencode_sanitizes(
    tmp_path: Path, description: str
) -> None:
    path = tmp_path / ".agents" / "skills" / "alpha" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(f"---\nname: alpha\ndescription: {description}\n---\n", encoding="utf-8")
    assert owner_skill_id(tmp_path) == "alpha"


def test_agents_skill_sanitize_preserves_valid_flow_collections(tmp_path: Path) -> None:
    skills = tmp_path / ".agents" / "skills"
    write_owner_skill(
        skills / "owner-skill" / "SKILL.md",
        "metadata: {opencode/autoinvoke: false}\n",
    )
    path = skills / "owner-skill" / "SKILL.md"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "description: An owner skill", "description: Use when: reviewing PRs"
        ),
        encoding="utf-8",
    )
    assert owner_skill_id(tmp_path) is None


def test_agents_skill_rejects_a_null_frontmatter_name(tmp_path: Path) -> None:
    path = tmp_path / ".agents" / "skills" / "alpha" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("---\nname:\ndescription: An owner skill\n---\n", encoding="utf-8")
    assert owner_skill_id(tmp_path) is None


@pytest.mark.parametrize(
    ("extra", "advertised"),
    [
        ("metadata:\n  opencode/autoinvoke: false\n", False),
        ('metadata:\n  opencode/autoinvoke: "false"\n', False),
        ("metadata:\n  opencode/autoinvoke: 0\n", False),
        ("metadata:\n  opencode/autoinvoke: true\n", True),
        ("metadata:\n  opencode/autoinvoke: 1\n", True),
        ("disable-model-invocation: true\n", False),
        ('disable-model-invocation: "true"\n', False),
        ("disable-model-invocation: yes\n", False),
        ("disable-model-invocation: 0\n", True),
        ('disable-model-invocation: "no"\n', True),
        ("opencode/autoinvoke: false\n", True),
        ("metadata:\n  opencode/autoinvoke: true\ndisable-model-invocation: true\n", True),
    ],
)
def test_agents_skill_matches_opencode_model_visibility(
    tmp_path: Path, extra: str, advertised: bool
) -> None:
    skills = tmp_path / ".agents" / "skills"
    write_owner_skill(skills / "owner-skill" / "SKILL.md", extra)
    assert (owner_skill_id(tmp_path) == "owner-skill") is advertised
    assert (owner_skill_id(tmp_path) is None) is not advertised


def test_agents_skill_skips_open_code_ignored_directories(tmp_path: Path) -> None:
    skills = tmp_path / ".agents" / "skills"
    write_owner_skill(skills / "__pycache__" / "cache" / "SKILL.md")
    write_owner_skill(skills / "venv" / "virtual" / "SKILL.md")
    write_owner_skill(skills / "real" / "SKILL.md")
    assert owner_skill_id(tmp_path) == "real"


def test_agents_skill_reports_frontmatter_name_and_path(tmp_path: Path) -> None:
    path = tmp_path / ".agents" / "skills" / "my-dir" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("---\nname: owner-skill\ndescription: An owner skill\n---\n", encoding="utf-8")
    skill = smoke.agents_skill(tmp_path)
    assert skill is not None
    assert (skill.id, skill.name, skill.path) == ("my-dir", "owner-skill", "my-dir")


def test_agents_skill_skips_excluded_ids_and_names(tmp_path: Path) -> None:
    skills = tmp_path / ".agents" / "skills"
    write_owner_skill(skills / "alpha" / "SKILL.md")
    path = skills / "my-dir" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("---\nname: reserved\ndescription: An owner skill\n---\n", encoding="utf-8")
    write_owner_skill(skills / "zeta" / "SKILL.md")
    assert owner_skill_id(tmp_path, exclude={"alpha", "reserved"}) == "zeta"


def test_agents_skill_is_none_without_a_skill(tmp_path: Path) -> None:
    assert smoke.agents_skill(tmp_path) is None
    skills = tmp_path / ".agents" / "skills" / "not-a-skill"
    skills.mkdir(parents=True)
    assert smoke.agents_skill(tmp_path) is None


@pytest.mark.parametrize(
    ("output", "leak"),
    [
        ("YES", True),
        ("Thinking...\nyes.", True),
        ("NO\n\x1b[0m\n> build · model", False),
        ("KNOWN", None),
        ("", None),
    ],
)
def test_verdict_reads_the_last_line(output: str, leak: bool | None) -> None:
    assert smoke.verdict(output) is leak


def test_check_probes_each_agent_in_the_scratch_repo(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "scratch")
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    calls: list[tuple[list[str], Path, dict[str, str]]] = []
    answers = {"claude": "NO", "opencode": "YES"}

    def run(argv: list[str], cwd: Path, env: dict[str, str]) -> tuple[int, str]:
        calls.append((argv, cwd, env))
        return 0, answers[argv[0]]

    environ = {
        "HOME": "/h",
        "PATH": "/bin",
        "CLAUDECODE": "1",
        "CLAUDE_CODE_SESSION_ID": "s",
        "OPENCODE": "1",
    }
    results = smoke.check(c, "distinctive line", run=run, environ=environ)
    assert results == {"claude": False, "opencode": True}
    assert [a[0] for a, _, _ in calls] == ["claude", "opencode"]
    for argv, cwd, env in calls:
        assert cwd == repo
        assert "distinctive line" in " ".join(argv)
        if argv[0] == "opencode":
            assert "--standalone" in argv
        assert env["PWD"] == str(repo)
        assert env["CLAUDE_CONFIG_DIR"] == str(c.root / "claude")
        assert (
            not {"CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "OPENCODE", "CLAUDE_CODE_PLUGIN_DIRS"}
            & env.keys()
        )


def test_check_skill_probes_each_agent_for_the_skill(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "scratch")
    c = smoke.Config(root=tmp_path / "smoke", repo=repo, checkout=ROOT)
    calls: list[tuple[list[str], dict[str, str]]] = []
    answers = {"claude": "YES", "opencode": "NO"}

    def run(argv: list[str], cwd: Path, env: dict[str, str]) -> tuple[int, str]:
        calls.append((argv, env))
        return 0, answers[argv[0]]

    results = smoke.check_skill(c, "owner-skill", run=run, environ={"HOME": "/h", "OPENCODE": "1"})
    assert results == {"claude": True, "opencode": False}
    for argv, env in calls:
        assert "owner-skill" in " ".join(argv)
        assert env["OPENCODE_TEST_HOME"] == str(c.root / "home")
        assert "OPENCODE" not in env


def test_check_skill_probes_id_and_frontmatter_name(tmp_path: Path) -> None:
    c = smoke.Config(root=tmp_path / "smoke", repo=make_repo(tmp_path / "scratch"), checkout=ROOT)
    calls: list[list[str]] = []

    def run(argv: list[str], cwd: Path, env: dict[str, str]) -> tuple[int, str]:
        calls.append(argv)
        return 0, "NO"

    skill = smoke.OwnerSkill(id="my-dir", name="owner-skill", path="my-dir")
    smoke.check_skill(c, skill, run=run, environ={"HOME": "/h"})
    for argv in calls:
        question = " ".join(argv)
        assert "my-dir" in question
        assert "owner-skill" in question


def test_check_counts_a_failed_agent_as_unknown(tmp_path: Path) -> None:
    c = smoke.Config(root=tmp_path / "smoke", repo=make_repo(tmp_path / "scratch"), checkout=ROOT)
    results = smoke.check(
        c, "line", run=lambda argv, cwd, env: (1, "Not logged in"), environ={"HOME": "/h"}
    )
    assert results == {"claude": None, "opencode": None}


def test_probe_reports_a_timeout_as_a_failed_run(tmp_path: Path) -> None:
    argv = [sys.executable, "-c", "import time; time.sleep(60)"]
    assert smoke._probe(argv, tmp_path, {}, timeout=1) == (1, "")


def test_probe_timeout_kills_the_probe_process_group(tmp_path: Path) -> None:
    pid_file = tmp_path / "grandchild.pid"
    code = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(60)\n"
    )
    try:
        assert smoke._probe([sys.executable, "-c", code], tmp_path, {}, timeout=2) == (1, "")
        grandchild = int(pid_file.read_text(encoding="utf-8"))
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            pytest.fail(f"grandchild {grandchild} survived the probe timeout")
    finally:
        if pid_file.exists():
            try:
                os.kill(int(pid_file.read_text(encoding="utf-8")), signal.SIGKILL)
            except (ProcessLookupError, ValueError):
                pass


def test_probe_timeout_returns_when_a_daemonized_descendant_holds_stdout(
    tmp_path: Path,
) -> None:
    pid_file = tmp_path / "daemon.pid"
    leader_file = tmp_path / "leader.pid"
    code = (
        "import os, subprocess, sys, time\n"
        "child = subprocess.Popen("
        "[sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        f"open({str(leader_file)!r}, 'w').write(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )
    try:
        started = time.monotonic()
        result = smoke._probe([sys.executable, "-c", code], tmp_path, {}, timeout=1)
        elapsed = time.monotonic() - started
        assert result == (1, "")
        assert elapsed < 20
        leader = int(leader_file.read_text(encoding="utf-8"))
        with pytest.raises(ProcessLookupError):
            os.kill(leader, 0)
    finally:
        if pid_file.exists():
            try:
                os.kill(int(pid_file.read_text(encoding="utf-8")), signal.SIGKILL)
            except (ProcessLookupError, ValueError):
                pass


@pytest.mark.parametrize(
    ("results", "code"),
    [
        ({"claude": False, "opencode": False}, 0),
        ({"claude": False, "opencode": True}, 1),
        ({"claude": None, "opencode": False}, 1),
    ],
)
def test_run_check_passes_only_when_every_agent_is_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, results: dict[str, bool | None], code: int
) -> None:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "CLAUDE.md").write_text("a distinctive line\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(smoke, "_daemon_cli", _no_daemon)
    probed: list[str] = []

    def check(cfg: Any, line: str) -> dict[str, bool | None]:
        probed.append(line)
        return results

    monkeypatch.setattr(smoke, "check", check)
    c = smoke.Config(root=tmp_path / "smoke", repo=make_repo(tmp_path / "scratch"), checkout=ROOT)
    assert smoke.run_check(c) == code
    assert probed == ["a distinctive line"]


def test_run_check_without_a_user_claude_md_or_agents_skill_probes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(smoke, "_daemon_cli", _no_daemon)
    monkeypatch.setattr(smoke, "check", lambda cfg, line: pytest.fail("probed"))
    monkeypatch.setattr(smoke, "check_skill", lambda cfg, skill: pytest.fail("probed"))
    c = smoke.Config(root=tmp_path / "smoke", repo=make_repo(tmp_path / "scratch"), checkout=ROOT)
    assert smoke.run_check(c) == 0


def test_run_check_probes_an_agents_skill_alongside_the_claude_md(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "CLAUDE.md").write_text("a distinctive line\n", encoding="utf-8")
    write_owner_skill(home / ".agents" / "skills" / "owner-skill" / "SKILL.md")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(smoke, "_daemon_cli", _no_daemon)
    monkeypatch.setattr(smoke, "check", lambda cfg, line: {"claude": False, "opencode": False})
    monkeypatch.setattr(smoke, "check_skill", lambda cfg, name: {"claude": False, "opencode": True})
    c = smoke.Config(root=tmp_path / "smoke", repo=make_repo(tmp_path / "scratch"), checkout=ROOT)
    assert smoke.run_check(c) == 1
    out = capsys.readouterr().out
    assert "claude: clean" in out
    assert "opencode: clean" in out
    assert "claude (~/.agents/skills/owner-skill): clean" in out
    assert "opencode (~/.agents/skills/owner-skill): LOADS ~/.agents/skills/owner-skill" in out


def test_run_check_probes_an_agents_skill_without_a_claude_md(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    write_owner_skill(home / ".agents" / "skills" / "owner-skill" / "SKILL.md")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(smoke, "_daemon_cli", _no_daemon)
    probed: list[str] = []
    monkeypatch.setattr(smoke, "check", lambda cfg, line: pytest.fail("probed"))
    monkeypatch.setattr(
        smoke,
        "check_skill",
        lambda cfg, skill: probed.append(skill.id) or {"claude": False, "opencode": False},
    )
    c = smoke.Config(root=tmp_path / "smoke", repo=make_repo(tmp_path / "scratch"), checkout=ROOT)
    assert smoke.run_check(c) == 0
    assert probed == ["owner-skill"]


def test_run_check_prints_a_nested_skill_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    write_owner_skill(home / ".agents" / "skills" / "teams" / "release" / "SKILL.md")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(smoke, "_daemon_cli", _no_daemon)
    monkeypatch.setattr(
        smoke, "check_skill", lambda cfg, skill: {"claude": False, "opencode": True}
    )
    c = smoke.Config(root=tmp_path / "smoke", repo=make_repo(tmp_path / "scratch"), checkout=ROOT)
    assert smoke.run_check(c) == 1
    out = capsys.readouterr().out
    assert "opencode (~/.agents/skills/teams/release): LOADS ~/.agents/skills/teams/release" in out


def test_run_check_skips_owner_skills_fovea_also_installs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    write_owner_skill(home / ".agents" / "skills" / "github-review-procedure" / "SKILL.md")
    write_owner_skill(home / ".agents" / "skills" / "owner-skill" / "SKILL.md")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(smoke, "_daemon_cli", _no_daemon)
    probed: list[str] = []
    monkeypatch.setattr(
        smoke,
        "check_skill",
        lambda cfg, skill: probed.append(skill.id) or {"claude": False, "opencode": False},
    )
    c = smoke.Config(root=tmp_path / "smoke", repo=make_repo(tmp_path / "scratch"), checkout=ROOT)
    assert smoke.run_check(c) == 0
    assert probed == ["owner-skill"]
