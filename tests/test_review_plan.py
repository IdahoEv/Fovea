"""Manual review commands on the declared cycle (`fovea review-plan`, ADR-0017)."""

from __future__ import annotations

from pathlib import Path

import pytest

from fovea import cli
from fovea.lifecycle import reviews as reviews_lc
from fovea.lifecycle.context import LifecycleEnv
from test_next_command import PARALLEL, Next, make_ws, reach, user_config

ENV = LifecycleEnv()


class Plan:
    def __init__(self, worktree: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.worktree = worktree
        self.capsys = capsys
        self.session = "claude-n1"

    def __call__(self, *args: str, code: int = 0) -> str:
        rc = cli.main(["review-plan", *args, "--session", self.session, "--dir", str(self.worktree)])
        captured = self.capsys.readouterr()
        assert rc == code, captured.err
        return captured.out + captured.err


@pytest.fixture
def env(state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]) -> tuple[Next, Plan]:
    make_ws(worktree)
    return Next(worktree, capsys), Plan(worktree, capsys)


def test_command_moves_position_only_when_it_matches_current_step(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    # At step 1 (plan): none of the review commands match.
    next_()
    for cmd in (
        "review-cycle",
        "review-round",
        "local-review-cycle",
        "local-review-round",
        "github-review-cycle",
        "github-review-round",
        "github-review-comments",
    ):
        out = plan(cmd)
        assert "position: unchanged" in out, cmd
        assert "Do **not** run `fovea next --done`" in out, cmd

    # Advance to step 4.r1.1 (local review loop).
    reach(next_, "1", "2", "3")
    assert "position: matches step 4.r1.1" in plan("local-review-cycle")
    assert "position: matches step 4.r1.1" in plan("local-review-round")
    assert "position: matches step 4.r1.1" in plan("review-cycle")
    assert "position: matches step 4.r1.1" in plan("review-round")
    assert "position: unchanged" in plan("github-review-cycle")
    assert "position: unchanged" in plan("github-review-round")
    assert "position: unchanged" in plan("github-review-comments")

    # Advance to step 6.r1.1 (GitHub review loop).
    next_("--done", "4.r1.1")
    next_("--done", "4.r1.2", "--clean")
    next_("--done", "5")
    assert "position: matches step 6.r1.1" in plan("github-review-cycle")
    assert "position: matches step 6.r1.1" in plan("github-review-round")
    assert "position: matches step 6.r1.1" in plan("review-cycle")
    assert "position: matches step 6.r1.1" in plan("review-round")
    assert "position: unchanged" in plan("local-review-cycle")
    assert "position: unchanged" in plan("github-review-comments")

    # Advance to step 6.r1.2 (GitHub triage): github-review-comments matches triage/repair only.
    next_("--done", "6.r1.1")
    assert "position: matches step 6.r1.2" in plan("github-review-comments")
    next_("--done", "6.r1.2")
    assert "position: matches step 6.r1.3" in plan("github-review-comments")


def test_single_source_command_does_not_match_combined_parallel_loop(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    user_config(PARALLEL)
    next_()

    assert "position: matches step 1.r1.1.1, 1.r1.1.2" in plan("review-cycle")
    assert "position: matches step 1.r1.1.1, 1.r1.1.2" in plan("review-round")
    assert "position: unchanged" in plan("local-review-cycle")
    assert "position: unchanged" in plan("github-review-cycle")


def test_manual_rounds_count_against_max_rounds_without_blocking_requested_runs(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    # Default local loop has max_rounds=3. Record 2 prior manual rounds.
    reviews_lc.transition(next_.worktree, "local", "start", round_number=2, env=ENV)

    cycle_out = plan("local-review-cycle")
    assert "up to 1 round(s) (rounds 3–3; declared max_rounds=3)" in cycle_out

    # Even after 3 rounds (at the cap), asking for a cycle or round is never blocked.
    reviews_lc.transition(next_.worktree, "local", "start", round_number=3, env=ENV)
    over_cycle = plan("local-review-cycle")
    assert "up to 1 round(s) (rounds 4–4; declared max_rounds=3)" in over_cycle
    over_round = plan("local-review-round")
    assert "(1 round)" in over_round and "round 4 of 4" in over_round


def test_single_round_is_full_review_unless_narrow_is_asked_for(env: tuple[Next, Plan]) -> None:
    _, plan = env
    full = plan("local-review-round")
    assert "(full review)" in full
    assert "obvious correctness bugs only" not in full

    narrow = plan("local-review-round", "--narrow")
    assert "obvious correctness bugs only" in narrow


@pytest.mark.parametrize(
    "cmd",
    [
        "review-cycle",
        "review-round",
        "local-review-cycle",
        "local-review-round",
        "github-review-cycle",
        "github-review-round",
        "github-review-comments",
    ],
)
@pytest.mark.parametrize(
    ("mode", "marker"),
    [
        ("quick", "Repair (**Quick mode**)"),
        ("slow", "Repair (**Slow mode**)"),
    ],
)
def test_quick_and_slow_modes_work_in_every_repairing_command(
    env: tuple[Next, Plan], cmd: str, mode: str, marker: str
) -> None:
    _, plan = env
    out = plan(cmd, "--mode", mode)
    assert f"mode: {mode}" in out
    assert marker in out


def test_quick_and_slow_modes_also_apply_when_matching_cycle_position(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    reach(next_, "1", "2", "3")

    quick = plan("local-review-round", "--mode", "quick")
    assert "position: matches step 4.r1.1" in quick
    assert "Repair (**Quick mode**)" in quick

    next_("--done", "4.r1.1")
    next_("--done", "4.r1.2")
    slow = plan("local-review-round", "--mode", "slow")
    assert "position: matches step 4.r1.3" in slow
    assert "Repair (**Slow mode**)" in slow


def test_github_commands_request_if_idle_and_comments_requests_nothing(env: tuple[Next, Plan]) -> None:
    _, plan = env
    gh_cycle = plan("github-review-cycle")
    assert "open a PR with `/open-pr` if there is none" in gh_cycle
    assert "fovea request-review --if-idle" in gh_cycle
    assert "If you pushed and another round remains, run `fovea request-review`" in gh_cycle

    gh_round = plan("github-review-round")
    assert "fovea request-review --if-idle" in gh_round
    assert "Do not run `fovea request-review`." in gh_round

    comments = plan("github-review-comments")
    assert "Open a PR with `/open-pr` if there is none." in comments
    assert "do not request a review and do not poll" in comments
    assert "github-review-poll.sh" not in comments
    assert "Do not run `fovea request-review`." in comments


def test_unattended_argument_works_on_cycles_only(env: tuple[Next, Plan]) -> None:
    _, plan = env
    for cmd in ("review-cycle", "local-review-cycle", "github-review-cycle"):
        out = plan(cmd, "--unattended")
        assert "Unattended override active" in out
        assert "record them as deferred" in out

    for cmd in ("review-round", "local-review-round", "github-review-round", "github-review-comments"):
        out = plan(cmd, "--unattended", code=1)
        assert "--unattended is only supported on /*-review-cycle" in out


def test_review_cycle_runs_all_declared_review_loops(env: tuple[Next, Plan]) -> None:
    _, plan = env
    out = plan("review-cycle")
    assert "## review-cycle: local" in out
    assert "## review-cycle: github" in out
    assert "fovea request-review --if-idle" in out
