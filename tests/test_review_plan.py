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
    assert "Do not run `fovea phase --review G next` again" in comments_at_triage
    assert "`fovea next --done 6.r1.2 --clean --session claude-n1`" in comments_at_triage
    repair_after_triage = next_("--done", "6.r1.2")
    assert "Do not run `fovea request-review`." in repair_after_triage

    comments_at_repair = plan("github-review-comments")
    assert "position: matches step 6.r1.3" in comments_at_repair
    assert "Fetch unresolved PR review comments" in comments_at_repair
    assert "Triage collected comments before repairing" in comments_at_repair
    assert "Do not run `fovea phase --review G next` again" in comments_at_repair
    assert "`fovea next --done 6.r1.3 --clean --session claude-n1`" in comments_at_repair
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

    # Matching local-review-cycle with --base origin/release --narrow --rounds 2 --unattended.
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
    assert next_.record()["cycle"]["run"]["mode"] == "quick"

    # `fovea next --done` preserves base and unattended on triage, and unattended overrides Quick mode on repair.
    triage = next_("--done", "1.r1.1")
    assert "BASE: origin/release" in triage
    assert "defer any significant findings" in triage

    repair = next_("--done", "1.r1.2")
    assert "Repair (**Quick mode**)" not in repair
    assert "record them as deferred" in repair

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
    assert next_.record()["cycle"]["run"]["limits"] == {"4": 5}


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


def test_in_cycle_rounds_do_not_skip_later_loops_and_mid_round_sync_stays_on_round_one(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_ws(worktree, tickets=2)
    next_ = Next(worktree, capsys)
    reach(next_, "1", "2", "3.t1.1")

    # Entering 3.t1.2 with 0 prior manual rounds freezes offsets['3.t1.2']=0 so mid-round review recording doesn't skip r1.1.
    assert next_.record()["cycle"]["offsets"]["3.t1.2"] == 0
    reviews_lc.transition(worktree, "local", "start", round_number=1, env=ENV)
    assert "## step 3.t1.2.r1.1: review" in next_()

    # Completing ticket 1's loop and ticket 2's build enters ticket 2's loop at round 1 (not skipped!).
    reach(next_, "3.t1.2.r1.1", "3.t1.2.r1.2", "3.t1.2.r1.3")
    t2_review = next_("--done", "3.t2.1")
    assert "## step 3.t2.2.r1.1: review" in t2_review and "round 1 of 1" in t2_review

    # Completing ticket 2's loop enters whole-branch loop 4 at round 1 of 3.
    reviews_lc.transition(worktree, "local", "start", round_number=2, env=ENV)
    whole = reach(next_, "3.t2.2.r1.1", "3.t2.2.r1.2", "3.t2.2.r1.3")
    assert "## step 4.r1.1: review" in whole and "round 1 of 3" in whole


def test_review_cycle_boundaries_across_disabled_github_in_loop_stop_and_multi_loop_rounds(
    env: tuple[Next, Plan]
) -> None:
    next_, plan = env
    # (1) When GitHub review is disabled, /review-cycle stops after local loop instead of entering open-pr.
    user_config("reviews:\n  github:\n    enabled: false\n")
    reach(next_, "1", "2", "3")
    plan("review-cycle")
    next_("--done", "4.r1.1")
    ended = next_("--done", "4.r1.2", "--clean")
    assert "review run complete — stop here (next cycle step: 5: open-pr)" in ended

    # (2) In-loop stop without --unattended keeps cycle['run'] active across stop into round 2.
    user_config(
        "cycles:\n  default:\n    - loop:\n        max_rounds: 2\n        steps:\n"
        "          - review: local\n          - triage\n          - repair: {auto: all, else: ask}\n"
        "          - stop\n"
    )
    next_("--reset")
    plan("review-cycle", "--mode", "quick")
    next_("--done", "1.r1.1")
    assert "Repair (**Quick mode**)" in next_("--done", "1.r1.2")
    stop_step = next_("--done", "1.r1.3")
    assert "## step 1.r1.4: stop" in stop_step
    assert "run" in next_.record()["cycle"]
    r2_review = next_("--done", "1.r1.4")
    assert "## step 1.r2.1: review" in r2_review
    next_("--done", "1.r2.1")
    assert "Repair (**Quick mode**)" in next_("--done", "1.r2.2")


def test_review_cycle_rounds_override_and_over_cap_apply_to_second_loop(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    reach(next_, "1", "2", "3")
    # Pre-record 3 manual GitHub rounds (at loop 6's declared max_rounds=3) before running /review-cycle --rounds 1.
    reviews_lc.transition(next_.worktree, "github", "start", round_number=3, env=ENV)

    assert "round 1 of 1" in plan("review-cycle", "--rounds", "1")
    next_("--done", "4.r1.1")
    next_("--done", "4.r1.2")
    assert "## step 5: open-pr" in next_("--done", "4.r1.3")
    gh_step = next_("--done", "5")
    assert "## step 6.r4.1: review" in gh_step and "round 4 of 4" in gh_step
    next_("--done", "6.r4.1")
    next_("--done", "6.r4.2")
    finished = next_("--done", "6.r4.3")
    assert "review run complete — stop here (next cycle step: 7: stop)" in finished
    # Clearing `run` must not rewind back behind completed `5: open-pr` into `4.r2.1`!
    assert "## step 7: stop" in next_()


def test_early_rounds_override_with_significant_does_not_disable_final_loop_ask(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    reach(next_, "1", "2", "3")

    plan("local-review-cycle", "--rounds", "1")
    next_("--done", "4.r1.1")
    next_("--done", "4.r1.2")
    # Round 1 of 3 ended with --significant under --rounds 1; loop itself isn't at declared cap yet.
    assert "review run complete" in next_("--done", "4.r1.3", "--significant")
    assert "4" not in next_.record()["cycle"]["ask"]

    # Completing rounds 2 and 3 with --significant still triggers step 4.ask!
    for step_id in ("4.r2.1", "4.r2.2", "4.r2.3", "4.r3.1", "4.r3.2"):
        next_("--done", step_id)
    assert "## step 4.ask: stop" in next_("--done", "4.r3.3", "--significant")


def test_abandoned_run_override_is_cleared_for_another_session(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    reach(next_, "1", "2", "3")
    plan("local-review-cycle", "--mode", "slow", "--unattended")
    assert next_.record()["cycle"]["run"]["session"] == "claude-n1"

    next_.session = "claude-n2"
    next_("--done", "4.r1.1")
    next_("--done", "4.r1.2")
    repair = next_()
    assert "Repair (**Slow mode**)" not in repair
    assert "run" not in next_.record()["cycle"]


def test_standalone_preserves_in_loop_stop_custom_steps_and_sequential_reviews(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    user_config(
        "cycles:\n  default:\n    - build\n    - loop:\n        max_rounds: 2\n        steps:\n"
        "          - review: local\n          - review: github\n"
        "          - prompt: Check release notes.\n"
        "          - stop\n"
    )
    next_()

    out = plan("review-cycle")
    assert "Run these 2 steps together" not in out
    assert "Check release notes." in out
    assert "### 4. Stop" in out
    assert "### 2. Triage" not in out

    unattended = plan("review-cycle", "--unattended")
    assert "### 4. Stop" not in unattended
    assert "Check release notes." in unattended


def test_quick_and_slow_github_repair_defer_posts_until_after_push(env: tuple[Next, Plan]) -> None:
    _, plan = env
    quick = plan("github-review-comments", "--mode", "quick")
    assert "fovea phase --attn --cause question" in quick
    assert "fovea phase --ok --session claude-n1" in quick
    assert "record each planned GitHub action" in quick
    assert "without posting anything until after commit and push" in quick

    slow = plan("github-review-comments", "--mode", "slow")
    assert "record each chosen GitHub write as a planned action" in slow
    assert "post nothing until after commit and push" in slow


def test_unattended_bypassed_in_loop_stops_do_not_resurrect_after_run_clears(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    user_config(
        "cycles:\n  default:\n    - loop:\n        max_rounds: 2\n        steps:\n"
        "          - review: local\n          - triage\n          - repair: {auto: all, else: ask}\n"
        "          - stop\n    - open-pr\n"
    )
    next_()

    plan("local-review-cycle", "--unattended", "--rounds", "1")
    next_("--done", "1.r1.1")
    next_("--done", "1.r1.2")
    assert "review run complete" in next_("--done", "1.r1.3")
    # Round 1's bypassed stop (1.r1.4) stays done so resuming moves to round 2, not back to 1.r1.4!
    assert "## step 1.r2.1: review" in next_()


def test_manual_round_skipping_ticket_one_review_is_not_recounted_against_ticket_two(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_ws(worktree, tickets=2)
    next_ = Next(worktree, capsys)
    reach(next_, "1", "2")
    reviews_lc.transition(worktree, "local", "start", round_number=1, env=ENV)

    # 1 manual round during ticket 1 skips 3.t1.2 (max_rounds=1) and enters ticket 2 build.
    t2_build = next_("--done", "3.t1.1")
    assert "## step 3.t2.1: build" in t2_build

    # Ticket 2's review is NOT skipped, and whole-branch loop 4 still starts at round 1 of 3.
    t2_review = next_("--done", "3.t2.1")
    assert "## step 3.t2.2.r1.1: review" in t2_review and "round 1 of 1" in t2_review
    whole = reach(next_, "3.t2.2.r1.1", "3.t2.2.r1.2", "3.t2.2.r1.3")
    assert "## step 4.r1.1: review" in whole and "round 1 of 3" in whole


def test_early_rounds_override_does_not_prematurely_freeze_adjacent_loop_offset(
    env: tuple[Next, Plan]
) -> None:
    next_, plan = env
    user_config(
        "cycles:\n  default:\n"
        "    - loop:\n        max_rounds: 3\n        steps:\n"
        "          - review: local\n          - triage\n          - repair: {auto: all, else: ask}\n"
        "    - loop:\n        max_rounds: 3\n        steps:\n"
        "          - review: github\n          - triage\n          - repair: {auto: all, else: ask}\n"
    )
    next_()

    plan("local-review-cycle", "--rounds", "1")
    next_("--done", "1.r1.1")
    next_("--done", "1.r1.2")
    assert "review run complete" in next_("--done", "1.r1.3")
    assert "2" not in next_.record()["cycle"]["offsets"]

    # Manual GitHub rounds run before loop 1 finishes are still deducted when loop 2 actually starts.
    reviews_lc.transition(next_.worktree, "github", "start", round_number=2, env=ENV)
    next_("--done", "1.r2.1")
    gh_entered = next_("--done", "1.r2.2", "--clean")
    assert "## step 2.r3.1: review" in gh_entered and "round 3 of 3" in gh_entered


def test_extended_rounds_override_does_not_queue_ask_before_active_cap(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    reach(next_, "1", "2", "3")
    plan("local-review-cycle", "--rounds", "5")
    for r in (1, 2):
        for s in (1, 2, 3):
            next_("--done", f"4.r{r}.{s}")
    next_("--done", "4.r3.1")
    next_("--done", "4.r3.2")
    next_("--done", "4.r3.3", "--significant")
    assert "4" not in next_.record()["cycle"]["ask"]
    next_("--done", "4.r4.1")
    assert "review run complete — stop here (next cycle step: 5: open-pr)" in next_("--done", "4.r4.2", "--clean")


def test_standalone_plan_preserves_active_cycle_run_and_ticket_two_review_round_dedupes(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_ws(worktree, tickets=2)
    next_ = Next(worktree, capsys)
    plan = Plan(worktree, capsys)
    user_config(
        "cycles:\n  chain:\n"
        "    - per_ticket:\n"
        "        - build\n"
        "        - loop:\n"
        "            max_rounds: 1\n"
        "            steps:\n"
        "              - review: local\n"
        "              - triage\n"
        "              - repair: {auto: all, else: ask}\n"
        "    - open-pr\n"
        "    - loop:\n"
        "        max_rounds: 2\n"
        "        steps:\n"
        "          - review: github\n"
        "          - triage\n"
        "          - repair: {auto: all, else: ask}\n"
    )
    reach(next_, "1.t1.1", "1.t1.2.r1.1", "1.t1.2.r1.2", "1.t1.2.r1.3", "1.t2.1")

    # On ticket 2's per_ticket local loop (1.t2.2), /review-round must not repeat local as an extra segment.
    rr = plan("review-round")
    assert "position: matches step 1.t2.2.r1.1" in rr
    assert "## review-round: local" not in rr
    assert "## review-round: github (1 round)" in rr

    # Start /review-cycle --mode quick and cross into open-pr; standalone local-review-round must NOT wipe cycle['run'].
    plan("review-cycle", "--mode", "quick")
    next_("--done", "1.t2.2.r1.1")
    next_("--done", "1.t2.2.r1.2")
    assert "## step 2: open-pr" in next_("--done", "1.t2.2.r1.3")
    standalone = plan("local-review-round")
    assert "position: unchanged" in standalone
    assert "Repair (**Quick mode**)" not in standalone
    assert next_.record()["cycle"]["run"]["mode"] == "quick"
    next_("--done", "2")
    next_("--done", "3.r1.1")
    assert "Repair (**Quick mode**)" in next_("--done", "3.r1.2")


def test_review_round_on_shipped_chain_per_ticket_local_does_not_repeat_local(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_ws(worktree, tickets=2)
    next_ = Next(worktree, capsys)
    plan = Plan(worktree, capsys)
    reach(next_, "1", "2", "3.t1.1")

    rr = plan("review-round")
    assert "position: matches step 3.t1.2.r1.1" in rr
    assert "## review-round: local" not in rr
    assert "## review-round: github (1 round)" in rr


def test_review_cycle_capped_loop_exit_preserves_significant_ask(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    reach(next_, "1", "2", "3")
    plan("review-cycle", "--rounds", "1")
    next_("--done", "4.r1.1")
    next_("--done", "4.r1.2")

    ask = next_("--done", "4.r1.3", "--significant")
    assert "## step 4.ask: stop" in ask
    assert "4" in next_.record()["cycle"]["exited"]
    assert "4" in next_.record()["cycle"]["ask"]


def test_unattended_bypassed_stop_index_comparison_is_numeric_past_step_nine(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    user_config(
        "cycles:\n  default:\n    - loop:\n        max_rounds: 2\n        steps:\n"
        "          - review: local\n          - triage\n          - run: s3\n          - run: s4\n"
        "          - run: s5\n          - run: s6\n          - run: s7\n          - run: s8\n"
        "          - stop\n          - repair: {auto: all, else: ask}\n          - stop\n"
    )
    next_()
    plan("local-review-cycle", "--unattended")

    # Advancing from step 1 to step 2 must NOT mark step 11 (`1.r1.11` < `1.r1.2` lexicographically) as done.
    next_("--done", "1.r1.1")
    assert "1.r1.11" not in next_.record()["cycle"]["done"]

    # Advancing from step 8 to step 10 MUST mark bypassed step 9 (`1.r1.9`) as done (not missed by `'1.r1.9' < '1.r1.10'`).
    for idx in range(2, 9):
        next_("--done", f"1.r1.{idx}")
    assert "1.r1.9" in next_.record()["cycle"]["done"]
    assert "1.r1.11" not in next_.record()["cycle"]["done"]


def test_single_round_on_chain_per_ticket_local_is_full_review_unless_narrow(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_ws(worktree, tickets=2)
    next_ = Next(worktree, capsys)
    plan = Plan(worktree, capsys)
    reach(next_, "1", "2", "3.t1.1")

    full = plan("local-review-round")
    assert "obvious correctness bugs only" not in full

    narrow = plan("local-review-round", "--narrow")
    assert "obvious correctness bugs only" in narrow


def test_unattended_overrides_quick_and_slow_modes(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    reach(next_, "1", "2", "3")

    for mode in ("quick", "slow"):
        out = plan("local-review-cycle", "--mode", mode, "--unattended")
        assert "Unattended override active" in out

    # Standalone rendering also defers instead of pausing for user input.
    next_("--reset")
    standalone_quick = plan("local-review-cycle", "--mode", "quick", "--unattended")
    assert "Repair (**Quick mode**)" not in standalone_quick
    assert "record them as deferred" in standalone_quick

    standalone_slow = plan("local-review-cycle", "--mode", "slow", "--unattended")
    assert "Repair (**Slow mode**)" not in standalone_slow
    assert "record them as deferred" in standalone_slow

    # Matching run respects unattended precedence on repair too.
    reach(next_, "1", "2", "3")
    plan("local-review-cycle", "--mode", "quick", "--unattended")
    next_("--done", "4.r1.1")
    repair = next_("--done", "4.r1.2")
    assert "Repair (**Quick mode**)" not in repair
    assert "record them as deferred" in repair


def test_single_round_at_cap_with_significant_keeps_run_active_for_ask(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    user_config(
        "cycles:\n  default:\n    - loop:\n        max_rounds: 1\n        steps:\n"
        "          - review: local\n          - triage\n          - repair: {auto: all, else: ask}\n"
        "    - open-pr\n"
    )
    next_()

    plan("local-review-round")
    next_("--done", "1.r1.1")
    next_("--done", "1.r1.2")
    ask = next_("--done", "1.r1.3", "--significant")
    assert "## step 1.ask: stop" in ask
    assert "review run complete" not in ask
    assert "run" in next_.record()["cycle"]


def test_review_step_does_not_request_when_provider_has_no_request_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fovea.commands import review_bots, review_step_text
    from fovea.commands.step_context import StepContext
    from fovea.lifecycle.cycle import engine

    no_req_provider = review_bots.BotProvider(
        name="noreq",
        label="NoReq",
        authors=("noreq[bot]",),
        author_pattern="^noreq",
        signoff_patterns=(),
        unavailable_patterns=(),
        request_method="none",
        request_handle="",
        request_body="",
        in_flight="none",
        text="",
    )
    monkeypatch.setattr(review_bots, "load_provider", lambda name: no_req_provider if name == "noreq" else None)
    ctx = StepContext(
        session="s1",
        ref="PR",
        ticket_ids=("1",),
        values={
            "reviews.github.source": "github",
            "reviews.github.reviewer": "noreq",
            "reviews.github.trigger": "request",
            "reviews.github.request": True,
        },
        cycle="default",
        done=(),
        heads={},
    )
    step = engine.Step(id="1.r1.1", kind="review", arg="github", loop="1", round=1, max_rounds=2, reviews=("github",))
    text = review_step_text.review(step, ctx)
    assert "fovea request-review" not in text
    assert "No review request action is available" in text


def test_review_cycle_preserves_run_across_stop_in_non_loop_review_group(env: tuple[Next, Plan]) -> None:
    next_, plan = env
    user_config(
        "cycles:\n  default:\n"
        "    - review: local\n"
        "    - stop\n"
        "    - repair: {auto: all, else: ask}\n"
    )
    next_()

    plan("review-cycle", "--mode", "quick")
    stop_out = next_("--done", "1")
    assert "## step 2: stop" in stop_out
    assert "review run complete" not in stop_out
    assert next_.record()["cycle"]["run"]["mode"] == "quick"

    repair_out = next_("--done", "2")
    assert "Repair (**Quick mode**)" in repair_out


def test_plan_command_uses_cycle_baseline_and_offsets_for_later_same_source_loop() -> None:
    source_of = lambda name: name  # noqa: E731
    cycle_steps = [
        {
            "loop": {
                "max_rounds": 3,
                "steps": [{"review": "local"}, "triage", {"repair": {"auto": "all", "else": "ask"}}],
            }
        },
        {
            "loop": {
                "max_rounds": 3,
                "steps": [{"review": "local"}, "triage", {"repair": {"auto": "all", "else": "ask"}}],
            }
        },
    ]
    record = {
        "reviews": [{"source": "local", "round": 3}],
        "cycle": {
            "baseline": {"local": 3},
            "offsets": {},
        },
    }
    plan = cycle_cmds.plan_command(
        cycle_cmds.REVIEW_COMMANDS["local-review-cycle"],
        cycle_steps,
        pending=[],
        record=record,
        source_of=source_of,
    )
    # Two declared local loops; baseline already consumed round 3, so both see 0 unconsumed prior rounds.
    assert len(plan.segments) == 2
    assert plan.segments[0].start_round == 1
    assert plan.segments[0].run_rounds == 3
    assert plan.segments[1].start_round == 1
    assert plan.segments[1].run_rounds == 3

    # With an explicit offset frozen on loop 2 and baseline updated, loop 2 starts at offset + 1.
    record_with_offset = {
        "reviews": [{"source": "local", "round": 4}],
        "cycle": {
            "baseline": {"local": 4},
            "offsets": {"2": 1},
        },
    }
    plan2 = cycle_cmds.plan_command(
        cycle_cmds.REVIEW_COMMANDS["local-review-cycle"],
        cycle_steps,
        pending=[],
        record=record_with_offset,
        source_of=source_of,
    )
    assert plan2.segments[1].start_round == 2
    assert plan2.segments[1].run_rounds == 2

