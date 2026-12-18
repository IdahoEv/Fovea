"""`fovea worktree prune` / `wm prune`: what it removes and every reason it keeps a worktree."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from conftest import git
from fovea import cli
from fovea.adapters.worktree import git as git_adapter
from fovea.contracts import AgentSessionFacts, PrFacts
from fovea.lifecycle import landing as landing_lc
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv

MERGED = PrFacts(number=9, state="merged", merge_commit="m" * 40, base="main")


@pytest.fixture
def trees(state_root: Path, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    made: dict[str, Path] = {}
    for name in ("merged", "dirty", "unmerged", "unpushed", "locked", "busy"):
        path = tmp_path / name
        git(repo, "worktree", "add", "-q", "-b", name, str(path))
        made[name] = path
    git(repo, "branch", "orphan-merged")
    git(repo, "worktree", "lock", str(made["locked"]))
    (made["dirty"] / "notes.txt").write_text("x\n", encoding="utf-8")
    overrides = {
        "unmerged": {"pr": replace(MERGED, state="open"), "merged": "no"},
        "unpushed": {"head_matches": "ahead", "local_commits_in_base": "no"},
    }

    def collect(worktree: Path, branch: str) -> landing_lc.Facts:
        facts = landing_lc.Facts(
            branch=branch, head=git_adapter.head_sha(worktree, f"refs/heads/{branch}"), pr=MERGED, base="main",
            base_fetch="ok", merged="yes", head_matches="same",
        )
        return replace(facts, **overrides.get(branch, {}))  # type: ignore[arg-type]

    monkeypatch.setattr("fovea.commands.landing.collect", collect)
    session_lc.start(AgentSessionFacts(tool="claude", native_id="busy", cwd=str(made["busy"])), env=LifecycleEnv(), declaration={})
    monkeypatch.setattr(
        "fovea.commands.runtime.running_check",
        lambda caller="": (lambda rec: session_lc.RUNNING if rec.get("native_id") == "busy" else session_lc.NOT_RUNNING),
    )
    return made


def run(capsys: pytest.CaptureFixture[str], *args: str) -> str:
    assert cli.main(["worktree", "prune", *args]) == 0
    return capsys.readouterr().out


def test_dry_run_lists_removals_and_every_skip_reason_and_changes_nothing(
    trees: dict[str, Path], repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = run(capsys, "--dir", str(repo))

    assert "REMOVE  merged" in out and "REMOVE  orphan-merged" in out
    for branch, reason in {
        "dirty": "dirty", "unmerged": "unmerged", "unpushed": "unpushed", "locked": "locked", "busy": "active session",
    }.items():
        assert any(line.startswith(f"SKIP    {branch} ") and reason in line for line in out.splitlines()), out
    assert "main checkout" in out
    assert all(path.is_dir() for path in trees.values()) and git_adapter.branch_exists(repo, "orphan-merged")


def test_yes_removes_only_the_proven_worktrees_and_branches(
    trees: dict[str, Path], repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from fovea.record import paths

    state_dir = paths.worktree_state_dir(trees["merged"])
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "pr-draft.json").write_text("{}", encoding="utf-8")
    out = run(capsys, "--yes", "--dir", str(repo))

    assert "REMOVED merged" in out and "REMOVED orphan-merged" in out
    assert not trees["merged"].exists() and not git_adapter.branch_exists(repo, "merged")
    assert not git_adapter.branch_exists(repo, "orphan-merged")
    assert not state_dir.exists()
    for kept in ("dirty", "unmerged", "unpushed", "locked", "busy"):
        assert trees[kept].is_dir() and git_adapter.branch_exists(repo, kept)


def test_a_branch_that_moves_between_report_and_removal_is_kept(
    trees: dict[str, Path], repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from fovea.commands import prune

    real = prune._proof
    calls = {"n": 0}

    def moving(worktree: Path, branch: str, path: str) -> prune.Candidate:
        found = real(worktree, branch, path)
        calls["n"] += 1
        if branch == "merged" and calls["n"] > 1:
            return replace(found, head="0" * 40)
        return found

    monkeypatch.setattr(prune, "_proof", moving)

    assert cli.main(["worktree", "prune", "--yes", "--dir", str(repo)]) == 1

    assert "KEPT    merged" in capsys.readouterr().out
    assert trees["merged"].is_dir()


def test_wm_prune_reaches_the_same_command(trees: dict[str, Path], repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["worktree", "prune", "--dir", str(repo)]) == 0
    assert "dry run:" in capsys.readouterr().out


def test_a_worktree_that_switched_branches_after_the_report_is_kept(
    trees: dict[str, Path], repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from fovea.commands import prune

    monkeypatch.setattr(prune.git, "current_branch", lambda cwd: "something-else")

    assert cli.main(["worktree", "prune", "--yes", "--dir", str(repo)]) == 1

    assert "KEPT    merged" in capsys.readouterr().out and trees["merged"].is_dir()


def test_a_session_linked_to_the_worktrees_workstream_keeps_it_even_with_an_outside_cwd(
    trees: dict[str, Path], repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from fovea.lifecycle import workstream as workstream_lc
    from fovea.record import query

    env = LifecycleEnv()
    workstream_lc.create(trees["merged"], slug="merged", tickets=[], branch="merged", origin="ticket", env=env)
    found = query.read_workstream(trees["merged"])
    assert found is not None
    session_lc.start(
        AgentSessionFacts(tool="claude", native_id="linked", cwd=str(tmp_path / "elsewhere")),
        env=env,
        declaration={"workstream_id": found.record["id"], "purpose_source": "launcher", "role": "lead"},
    )

    monkeypatch.setattr("fovea.commands.runtime.running_check", lambda caller="": lambda rec: session_lc.RUNNING)

    out = run(capsys, "--dir", str(repo))

    assert any(line.startswith("SKIP    merged ") and "active session" in line for line in out.splitlines()), out


def test_a_session_that_starts_after_the_report_keeps_the_worktree(
    trees: dict[str, Path], repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from fovea.commands import prune

    real_plan = prune.plan

    def plan(directory: Path, **kwargs: object) -> list[prune.Candidate]:
        candidates = real_plan(directory, **kwargs)  # type: ignore[arg-type]
        session_lc.start(
            AgentSessionFacts(tool="claude", native_id="late", cwd=str(trees["merged"])),
            env=LifecycleEnv(),
            declaration={},
        )
        return candidates

    monkeypatch.setattr(prune, "plan", plan)
    monkeypatch.setattr(
        "fovea.commands.runtime.running_check",
        lambda caller="": (
            lambda rec: session_lc.RUNNING
            if rec.get("native_id") in ("busy", "late") else session_lc.NOT_RUNNING
        ),
    )

    assert cli.main(["worktree", "prune", "--yes", "--dir", str(repo)]) == 1

    assert "KEPT    merged" in capsys.readouterr().out and trees["merged"].is_dir()
