"""Review-loop step text: leaving a loop, accepting a round, and what each agent launch carries."""

from __future__ import annotations

from pathlib import Path

import pytest

from fovea.record import paths
from test_next_command import PARALLEL, Next, make_ws, reach, reach_github_review, user_config

GITHUB_OPEN = "reviews:\n  github:\n    trigger: open\n"
GITHUB_LOOP = (
    "cycles:\n  default:\n    - loop:\n        max_rounds: 2\n        steps:\n"
    "          - review: github\n          - triage\n          - repair: {auto: all, else: ask}\n"
)


@pytest.fixture
def next_(state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]) -> Next:
    make_ws(worktree)
    return Next(worktree, capsys)


def test_a_mixed_loop_keeps_reviewing_locally_when_no_github_review_will_come(next_: Next) -> None:
    user_config(GITHUB_OPEN + PARALLEL)

    next_()
    for step_id in ("1.r1.1.1", "1.r1.1.2"):
        next_("--done", step_id)
    repair = next_("--done", "1.r1.2")

    assert "if this round changed no code, and not otherwise." in repair
    assert "no new GitHub review will come" not in repair

    later = next_("--done", "1.r1.3")

    assert "No new GitHub review will come" in later and "skip steps 2 and 3" in later


def test_a_github_loop_leaves_when_no_review_will_come(next_: Next) -> None:
    user_config(GITHUB_OPEN + GITHUB_LOOP)

    repair = reach(next_, "1.r1.1", "1.r1.2")

    assert "or if no new GitHub review will come" in repair
    assert "pushed code that no review will see" in repair
    assert "do not run `fovea request-review`" in repair.lower()


def test_a_failed_push_stops_the_github_step(next_: Next) -> None:
    user_config(GITHUB_LOOP)

    repair = reach(next_, "1.r1.1", "1.r1.2")

    assert "--request \"Push failed: <error>\"" in repair and "stop without `--done`" in repair


def test_sign_off_in_a_loop_is_accepted_only_when_the_loop_ends(next_: Next) -> None:
    out = reach_github_review(next_)

    assert "fovea phase --review G next" in out
    assert "fovea phase --review G ok" not in out


def test_two_github_reviews_push_and_post_once(next_: Next) -> None:
    user_config(
        "reviews:\n  second:\n    source: github\n"
        "cycles:\n  default:\n    - loop:\n        max_rounds: 1\n        steps:\n"
        "          - parallel:\n              - review: github\n              - review: second\n"
        "          - triage\n          - repair: {auto: all, else: ask}\n"
    )

    repair = reach(next_, "1.r1.1.1", "1.r1.1.2", "1.r1.2")

    assert repair.count("1. Push.") == 1 and "`github`, `second`" in repair


def test_repair_carries_the_whole_agent_kickoff(next_: Next) -> None:
    user_config("reviews:\n  github:\n    reviewer: copilot\n" + PARALLEL)

    next_()
    for step_id in ("1.r1.1.1", "1.r1.1.2"):
        next_("--done", step_id)
    triage = next_()
    repair = next_("--done", "1.r1.2")

    for text, mode in ((triage, "triage"), (repair, "repair")):
        for line in (f"Mode: {mode}", "BASE: ", "Findings: ", "Ledger: ", "Bots: copilot"):
            assert line in text


def test_reset_drops_the_previous_review_ledgers(next_: Next) -> None:
    next_()
    state = paths.worktree_state_dir(next_.worktree)
    folder = state / paths.review_dir_name("4")
    folder.mkdir(parents=True)
    (folder / "ledger.md").write_text("old", encoding="utf-8")
    (state / "review-report.json").write_text("{}", encoding="utf-8")

    next_()
    assert (folder / "ledger.md").exists()
    next_("--reset")

    assert not folder.exists()
    assert (state / "review-report.json").exists()


def test_sign_off_outside_a_loop_is_accepted_at_once(next_: Next) -> None:
    user_config("cycles:\n  default:\n    - review: github\n")

    assert "fovea phase --review G ok --session claude-n1" in next_()


LOCAL_LOOP = GITHUB_LOOP.replace("review: github", "review: local")


def test_the_full_suite_passes_before_the_local_round_is_accepted(next_: Next) -> None:
    user_config(LOCAL_LOOP)

    repair = reach(next_, "1.r1.1", "1.r1.2")

    assert repair.index("full test suite") < repair.index("--review L ok")
    assert "Fix and commit any new failure" in repair


def test_a_failed_reviewer_is_not_an_empty_result(next_: Next) -> None:
    user_config(LOCAL_LOOP)

    assert "failed or timed out" in next_()


def test_an_unsound_design_is_not_skipped_for_want_of_findings(next_: Next) -> None:
    user_config(LOCAL_LOOP)

    assert "no findings file has a finding or `DESIGN: unsound`" in reach(next_, "1.r1.1")


def test_deferred_findings_are_marked_before_actions_are_planned(next_: Next) -> None:
    user_config(GITHUB_LOOP.replace("else: ask", "else: defer"))

    repair = reach(next_, "1.r1.1", "1.r1.2")

    assert "mark them `deferred` before it plans GitHub actions" in repair


def test_the_github_summary_counts_this_round_only(next_: Next) -> None:
    user_config(GITHUB_LOOP)

    repair = reach(next_, "1.r1.1", "1.r1.2")

    assert "/r1-*.md" in repair.split("--review-summary G")[0].split("3. Record")[1]


def test_a_human_review_saves_its_findings_for_triage(next_: Next) -> None:
    user_config("reviews:\n  owner:\n    source: human\n" + GITHUB_LOOP.replace("review: github", "review: owner"))

    assert "/review-1/r1-owner.md" in next_()


def test_a_failed_review_request_stops_the_github_step(next_: Next) -> None:
    user_config(GITHUB_LOOP)

    repair = reach(next_, "1.r1.1", "1.r1.2")

    assert "If `fovea request-review` fails" in repair and "do not run `--done`" in repair


def test_every_deferred_finding_is_filed(next_: Next) -> None:
    user_config(LOCAL_LOOP)

    triage = reach(next_, "1.r1.1")
    repair = next_("--done", "1.r1.2")

    assert "File each finding it marks `deferred`" in triage
    assert "file each deferred one" in repair


def test_steps_outside_a_loop_get_preceding_sources_and_github_repair_instructions(next_: Next) -> None:
    user_config(
        "cycles:\n  default:\n"
        "    - review: local\n"
        "    - triage\n"
        "    - repair: {auto: all, else: ask}\n"
        "    - open-pr\n"
        "    - review: github\n"
        "    - triage\n"
        "    - repair: {auto: all, else: ask}\n"
    )

    local_review = next_()
    assert "/review-1/r1-local.md" in local_review

    local_triage = next_("--done", "1")
    assert "Sources: local" in local_triage
    assert "/review-1/r1-*.md" in local_triage

    local_repair = next_("--done", "2")
    assert "Sources: local" in local_repair
    assert "full test suite" in local_repair and "--review L ok" in local_repair
    assert "1. Push." not in local_repair

    next_("--done", "3")
    gh_review = next_("--done", "4")
    assert "/review-5/r1-github.md" in gh_review

    gh_triage = next_("--done", "5")
    assert "Sources: github" in gh_triage
    assert "Bots: copilot" in gh_triage
    assert "/review-5/r1-*.md" in gh_triage

    gh_repair = next_("--done", "6")
    assert "Sources: github" in gh_repair
    assert "Bots: copilot" in gh_repair
    assert "1. Push." in gh_repair
    assert "planned GitHub actions" in gh_repair
    assert "--review-summary G" in gh_repair
    assert "Do not run `fovea request-review`." in gh_repair
    assert "if the GitHub round is still running" in gh_repair
    assert "fovea phase --review G ok" in gh_repair
    assert "clean exit" not in gh_repair and "round cap" not in gh_repair


def test_non_loop_stop_between_triage_and_repair_keeps_github_instructions(next_: Next) -> None:
    user_config(
        "cycles:\n  default:\n"
        "    - review: github\n"
        "    - triage\n"
        "    - stop\n"
        "    - repair: {auto: all, else: ask}\n"
    )

    repair = reach(next_, "1", "2", "3")
    assert "Sources: github" in repair
    assert "/review-1/r1-*.md" in repair
    assert "1. Push." in repair and "planned GitHub actions" in repair


def test_parallel_reviews_outside_a_loop_feed_shared_triage_and_repair(next_: Next) -> None:
    user_config(
        "cycles:\n  default:\n"
        "    - parallel:\n"
        "        - review: local\n"
        "        - review: github\n"
        "    - triage\n"
        "    - repair: {auto: major, else: ask}\n"
    )

    reviews = next_()
    assert "/review-1/r1-local.md" in reviews
    assert "/review-1/r1-github.md" in reviews

    next_("--done", "1.1")
    triage = next_("--done", "1.2")
    assert "Sources: local, github" in triage
    assert "Bots: copilot" in triage

    repair = next_("--done", "2")
    assert "Sources: local, github" in repair
    assert "1. Push." in repair and "full test suite" in repair
    assert "Do not run `fovea request-review`." in repair


def test_open_trigger_round_one_checks_whether_review_is_pending(next_: Next) -> None:
    user_config(GITHUB_OPEN + GITHUB_LOOP)

    review = next_()
    assert "already existed" in review
    assert "skip steps 2 and 3" in review


def test_quick_mode_skips_question_when_no_open_findings() -> None:
    from fovea.install import assets

    text = assets.read_prompt("steps", "repair-quick.md")
    assert "no open findings" in text.lower()

