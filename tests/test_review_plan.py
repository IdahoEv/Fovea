"""Manual review commands on the declared cycle (`fovea review-plan` + `fovea next`, ADR-0017)."""

from __future__ import annotations

from pathlib import Path

import pytest

from fovea import cli
from fovea.lifecycle import reviews as reviews_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.lifecycle.cycle import commands as cycle_cmds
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

    reach(next_, "1", "2", "3")
    assert "position: matches step 4.r1.1" in plan("local-review-cycle")
    assert "position: matches step 4.r1.1" in plan("local-review-round")
    assert "position: matches step 4.r1.1" in plan("review-cycle")
    assert "position: matches step 4.r1.1" in plan("review-round")
    assert "position: unchanged" in plan("github-review-cycle")
    assert "position: unchanged" in plan("github-review-round")
    assert "position: unchanged" in plan("github-review-comments")

    next_("--done", "4.r1.1")
    next_("--done", "4.r1.2", "--clean")
    next_("--done", "5")
    assert "position: matches step 6.r1.1" in plan("github-review-cycle")
    assert "position: matches step 6.r1.1" in plan("github-review-round")
    assert "position: matches step 6.r1.1" in plan("review-cycle")
    assert "position: matches step 6.r1.1" in plan("review-round")
    assert "position: unchanged" in plan("local-review-cycle")
    assert "position: unchanged" in plan("github-review-comments")

    next_("--done", "6.r1.1")
    comments_at_triage = plan("github-review-comments")
    assert "position: matches step 6.r1.2" in comments_at_triage
    assert "Fetch unresolved PR review comments" in comments_at_triage
    repair_after_triage = next_("--done", "6.r1.2")
    assert "Do not run `fovea request-review`." in repair_after_triage

    comments_at_repair = plan("github-review-comments")
    assert "position: matches step 6.r1.3" in comments_at_repair
    assert "Fetch unresolved PR review comments" in comments_at_repair
    assert "Triage collected comments before repairing" in comments_at_repair
    assert "Do not run `fovea request-review`." in comments_at_repair


def test_single_source_command_does_not_match_combined_parallel_loop(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    user_config(PARALLEL)
    next_()

    assert "position: matches step 1.r1.1.1, 1.r1.1.2" in plan("review-cycle")
    assert "position: matches step 1.r1.1.1, 1.r1.1.2" in plan("review-round")
    assert "position: unchanged" in plan("local-review-cycle")
    assert "position: unchanged" in plan("github-review-cycle")


def test_standalone_parallel_together_never_mentions_done(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    user_config(
        "cycles:\n  default:\n    - build\n    - loop:\n        max_rounds: 2\n        steps:\n"
        "          - parallel:\n              - review: local\n              - review: github\n"
        "          - triage\n          - repair: {auto: all, else: ask}\n"
    )
    next_()

    out = plan("review-cycle")
    assert "position: unchanged" in out
    assert "Run these 2 steps together." in out
    assert "complete each with its own `--done`" not in out


def test_manual_rounds_count_against_max_rounds_and_share_loop_ledger(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    next_()

    # Standalone local and GitHub rounds anchor to their declared loop ids (4 and 6) so they never collide.
    local_out = plan("local-review-round")
    github_out = plan("github-review-round")
    assert "/review-4/" in local_out
    assert "/review-6/" in github_out

    # Record 1 standalone manual local round during build, then advance into loop 4 (max_rounds=3).
    reviews_lc.transition(next_.worktree, "local", "start", round_number=1, env=ENV)
    entered = reach(next_, "1", "2", "3")
    assert "## step 4.r2.1: review" in entered
    assert "round 2 of 3" in entered
    assert "/review-4/" in entered

    # Exit loop 4 to step 5 (open-pr); even at the 3-round cap, asking for a manual cycle or round is never blocked.
    next_("--done", "4.r2.1")
    next_("--done", "4.r2.2", "--clean")
    reviews_lc.transition(next_.worktree, "local", "start", round_number=3, env=ENV)
    assert "up to 1 round(s) (rounds 4–4; declared max_rounds=3)" in plan("local-review-cycle")
    over_round = plan("local-review-round")
    assert "(1 round)" in over_round and "round 4 of 4" in over_round


def test_matching_run_persists_mode_base_narrow_rounds_and_unattended_across_next_done(
    env: tuple[Next, Plan]
) -> None:
    next_, plan = env
    user_config(
        "cycles:\n  default:\n    - loop:\n        max_rounds: 3\n        steps:\n"
        "          - review: local\n          - triage\n          - repair: {auto: major, else: ask}\n"
        "          - stop\n    - open-pr\n"
    )
    next_()

    # Matching local-review-cycle with --mode quick --base origin/release --narrow --rounds 2 --unattended.
    first = plan(
        "local-review-cycle",
        "--mode",
        "quick",
        "--base",
        "origin/release",
        "--narrow",
        "--rounds",
        "2",
        "--unattended",
    )
    assert "position: matches step 1.r1.1" in first
    assert "round 1 of 2" in first
    assert "BASE `origin/release`" in first
    assert "obvious correctness bugs only" in first

    # `fovea next --done` preserves base and unattended on triage, and Quick mode on repair.
    triage = next_("--done", "1.r1.1")
    assert "BASE: origin/release" in triage
    assert "defer any significant findings" in triage

    repair = next_("--done", "1.r1.2")
    assert "Repair (**Quick mode**)" in repair

    # Completing repair skips the in-loop `stop` step (because --unattended) and starts round 2 of 2!
    r2 = next_("--done", "1.r1.3")
    assert "## step 1.r2.1: review" in r2
    assert "round 2 of 2" in r2
    assert "BASE `origin/release`" in r2

    # Completing round 2 with --significant does NOT schedule stop-findings (because --unattended),
    # stops the manual run at round 2, and clears `run` so plain `fovea next` resumes normally.
    next_("--done", "1.r2.1")
    next_("--done", "1.r2.2")
    done_r2 = next_("--done", "1.r2.3", "--significant")
    assert "review run complete — stop here" in done_r2
    assert "run" not in next_.record()["cycle"]


def test_matching_single_round_suppresses_request_review_and_stops_after_round(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    reach(next_, "1", "2", "3", "4.r1.1")
    next_("--done", "4.r1.2", "--clean")
    next_("--done", "5")

    r1 = plan("github-review-round")
    assert "position: matches step 6.r1.1" in r1
    assert "fovea request-review --if-idle" in r1

    next_("--done", "6.r1.1")
    repair = next_("--done", "6.r1.2")
    assert "Do not run `fovea request-review`." in repair

    finished = next_("--done", "6.r1.3")
    assert "review run complete — stop here (next cycle step: 6.r2.1: review)" in finished

    # Round 2 still checks `fovea request-review --if-idle` because round 1 did not request a follow-up!
    r2 = next_()
    assert "## step 6.r2.1: review" in r2
    assert "fovea request-review --if-idle" in r2


def test_matching_review_round_on_multi_loop_cycle_includes_remaining_loops(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    reach(next_, "1", "2", "3")

    out = plan("review-round")
    assert "position: matches step 4.r1.1" in out
    assert "## review-round: github (1 round)" in out
    assert "without calling `fovea next --done`" in out


def test_matching_rounds_override_exceeding_declared_max_runs_extra_rounds(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    reach(next_, "1", "2", "3")

    out = plan("local-review-cycle", "--rounds", "5")
    assert "round 1 of 5" in out
    assert next_.record()["cycle"]["run"]["max_round"] == 5


def test_github_commands_request_if_idle_even_on_round_two_and_comments_never_requests(
    env: tuple[Next, Plan]
) -> None:
    next_, plan = env
    reviews_lc.transition(next_.worktree, "github", "start", round_number=1, env=ENV)

    gh_round = plan("github-review-round")
    assert "round 2 of 2" in gh_round
    assert "fovea request-review --if-idle" in gh_round
    assert "Do not run `fovea request-review`." in gh_round

    gh_cycle = plan("github-review-cycle")
    assert "open a PR with `/open-pr` if there is none" in gh_cycle
    assert "fovea request-review --if-idle" in gh_cycle
    assert "If you pushed and another round remains, run `fovea request-review`" in gh_cycle

    comments = plan("github-review-comments")
    assert "Open a PR with `/open-pr` if there is none." in comments
    assert "do not request a review and do not poll" in comments
    assert "github-review-poll.sh" not in comments
    assert "Do not run `fovea request-review`." in comments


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


def test_unattended_argument_works_on_cycles_only(env: tuple[Next, Plan]) -> None:
    _, plan = env
    for cmd in ("review-cycle", "local-review-cycle", "github-review-cycle"):
        out = plan(cmd, "--unattended")
        assert "Unattended override active" in out
        assert "record them as deferred" in out

    for cmd in ("review-round", "local-review-round", "github-review-round", "github-review-comments"):
        out = plan(cmd, "--unattended", code=1)
        assert "--unattended is only supported on /*-review-cycle" in out


def test_extract_loops_filters_by_scope_before_per_ticket_and_flushes_bare_reviews() -> None:
    source_of = lambda name: name  # noqa: E731
    cycle = [
        {
            "per_ticket": [
                "build",
                {
                    "loop": {
                        "max_rounds": 2,
                        "steps": [
                            {"review": "local"},
                            "triage",
                            {"repair": {"auto": "major", "else": "defer"}},
                        ],
                    }
                },
            ]
        },
        "open-pr",
        {
            "loop": {
                "max_rounds": 3,
                "steps": [
                    {"review": "github"},
                    "triage",
                    {"repair": {"auto": "all", "else": "ask"}},
                ],
            }
        },
    ]

    local_loops = cycle_cmds.extract_loops(cycle, source_of, "local")
    assert len(local_loops) == 1
    assert local_loops[0].max_rounds == 2
    assert local_loops[0].repair == {"auto": "major", "else": "defer"}

    all_loops = cycle_cmds.extract_loops(cycle, source_of, "all")
    assert [loop.reviews for loop in all_loops] == [("local",), ("github",)]

    bare_then_loop = [
        {"review": "local"},
        "triage",
        {
            "loop": {
                "max_rounds": 2,
                "steps": [{"review": "github"}, "triage", {"repair": {"auto": "all", "else": "ask"}}],
            }
        },
    ]
    preserved = cycle_cmds.extract_loops(bare_then_loop, source_of, "all")
    assert [loop.reviews for loop in preserved] == [("local",), ("github",)]


def test_review_plan_honors_workflow_unattended_without_a_workstream_record(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user_config("workflow:\n  unattended: true\n")
    plan = Plan(worktree, capsys)

    out = plan("local-review-cycle")
    assert "cycle: unattended" in out
    assert "record them as deferred" in out


def test_non_loop_groups_do_not_duplicate_in_review_round_and_stop_local_cycle_at_boundary(
    env: tuple[Next, Plan]
) -> None:
    next_, plan = env
    user_config(
        "cycles:\n  default:\n"
        "    - review: local\n"
        "    - triage\n"
        "    - repair: {auto: all, else: ask}\n"
        "    - review: github\n"
        "    - triage\n"
        "    - repair: {auto: all, else: ask}\n"
    )
    next_()

    rr = plan("review-round")
    assert "position: matches step 1" in rr
    assert "## review-round: local" not in rr
    assert "## review-round: github (1 round)" in rr

    plan("local-review-cycle")
    next_("--done", "1")
    next_("--done", "2")
    done_local = next_("--done", "3")
    assert "review run complete — stop here (next cycle step: 4: review)" in done_local
    assert "run" not in next_.record()["cycle"]
