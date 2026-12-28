"""`fovea next`: the cycle snapshot, position, stage and step instructions (ADR-0017)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from fovea import cli
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query


def make_ws(worktree: Path, tickets: int = 1) -> None:
    workstream_lc.create(
        worktree, slug="add widget", tickets=[{"provider": "github", "id": str(7 + n)} for n in range(tickets)],
        branch="Is7-add-widget", origin="ticket", env=LifecycleEnv(),
    )


def user_config(text: str) -> None:
    import os

    path = Path(os.environ["XDG_CONFIG_HOME"]) / "fovea" / "config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class Next:
    def __init__(self, worktree: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.worktree = worktree
        self.capsys = capsys
        self.session = "claude-n1"

    def __call__(self, *args: str, code: int = 0) -> str:
        rc = cli.main(["next", "--session", self.session, "--dir", str(self.worktree), *args])
        captured = self.capsys.readouterr()
        assert rc == code, captured.err
        return captured.out + captured.err

    def walk(self) -> list[tuple[str, str]]:
        """Complete every step; returns (id, instructions) in order."""
        out = self()
        seen: list[tuple[str, str]] = []
        while "cycle complete" not in out:
            step_id = re.search(r"^## step (\S+):", out, re.M).group(1)  # type: ignore[union-attr]
            seen.append((step_id, out))
            out = self("--done", step_id)
        return seen

    def record(self) -> dict[str, Any]:
        read = query.read_workstream(self.worktree)
        assert read is not None
        return read.record


@pytest.fixture
def next_(state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]) -> Next:
    make_ws(worktree)
    return Next(worktree, capsys)


def kinds(seen: list[tuple[str, str]]) -> list[str]:
    return [re.search(r"^## step \S+: (\S+)", out, re.M).group(1) for _, out in seen]  # type: ignore[union-attr]


def test_default_cycle_walks_to_completion(next_: Next) -> None:
    seen = next_.walk()

    assert kinds(seen) == ["plan", "stop", "build", "review-loop", "open-pr", "review-loop", "stop"]
    texts = [out for _, out in seen]
    assert "--cause plan-approval" in texts[1] and "Approve the plan for GitHub issue #7?" in texts[1]
    assert "/local-review-cycle --rounds 3" in texts[3]
    assert "/open-pr" in texts[4]
    assert "/github-review-comments` for up to `--max-rounds 3`" in texts[5]
    assert "Stop before merge" in texts[6]


def test_plain_next_does_not_advance(next_: Next) -> None:
    first = next_()

    assert next_() == first
    assert next_.record()["cycle"]["done"] == []


def test_stage_follows_the_step(next_: Next) -> None:
    stages = []
    out = next_()
    while "cycle complete" not in out:
        stages.append(next_.record()["stage"])
        out = next_("--done", re.search(r"^## step (\S+):", out, re.M).group(1))  # type: ignore[union-attr]

    assert stages == ["plan", "plan", "wip", "review", "review", "review", "review"]


def test_repeating_done_is_harmless_and_an_unknown_step_fails(next_: Next) -> None:
    next_()
    next_("--done", "1")

    assert "## step 2: stop" in next_("--done", "1")
    assert "step '5' is not pending; pending: 2" in next_("--done", "5", code=1)
    assert "--clean needs a step inside a loop" in next_("--done", "2", "--clean", code=1)


def test_another_session_resumes_mid_cycle(next_: Next) -> None:
    next_()
    for step_id in ("1", "2", "3"):
        next_("--done", step_id)

    next_.session = "claude-n2"
    out = next_()

    assert "## step 4: review-loop" in out and "--session claude-n2" in out


def test_config_edits_wait_for_a_reset(next_: Next) -> None:
    next_()
    next_("--done", "1")
    user_config("cycles:\n  default:\n    - prompt: Write the release note.\n")

    assert "## step 2: stop" in next_()
    reset = next_("--reset")

    assert "## step 1: prompt" in reset and "Write the release note." in reset


def test_a_disabled_review_is_skipped(next_: Next) -> None:
    user_config("reviews:\n  github:\n    enabled: false\n")

    assert kinds(next_.walk()) == ["plan", "stop", "build", "review-loop", "open-pr", "stop"]


def test_custom_parallel_and_loop_steps(next_: Next) -> None:
    user_config(
        "cycles:\n  default:\n"
        "    - parallel:\n        - run: make lint\n        - run: make test\n"
        "    - loop:\n        max_rounds: 1\n        steps:\n          - triage\n"
    )

    both = next_()
    assert "## step 1.1: run" in both and "## step 1.2: run" in both and "make lint" in both
    next_("--done", "1.2")
    loop = next_("--done", "1.1")
    assert "## step 2.r1.1: triage" in loop and "--significant" in loop
    ask = next_("--done", "2.r1.1", "--significant")

    assert "## step 2.ask: stop" in ask and "significant findings left" in ask


def test_design_gate_is_attached_to_build(next_: Next) -> None:
    user_config("workflow:\n  design_gate: new visuals\n")

    [build] = [out for _, out in next_.walk() if ": build" in out]

    assert "this project's criteria: new visuals" in build


def test_chain_cycle_builds_each_ticket_against_the_previous_one(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_ws(worktree, tickets=2)
    next_ = Next(worktree, capsys)

    seen = next_.walk()

    assert next_.record()["cycle"]["name"] == "chain"
    assert kinds(seen) == [
        "plan", "stop", "build", "review-loop", "build", "review-loop", "review-loop", "open-pr", "review-loop", "stop",
    ]
    texts = [out for _, out in seen]
    head = next_.record()["cycle"]["heads"]["3.t1.2"]
    assert "ticket 7 (1 of 2" in texts[2] and "ticket 8 (2 of 2" in texts[4]
    assert "/local-review-cycle origin/<default branch> --rounds 1" in texts[3]
    assert f"/local-review-cycle {head} --rounds 1" in texts[5]
    assert "covering the whole chain" in texts[6]
    assert "One PR closes every ticket" in texts[7]


def test_unattended_cycle(next_: Next) -> None:
    user_config("reviews:\n  github:\n    unattended: true\n")

    seen = next_.walk()

    assert next_.record()["cycle"]["name"] == "unattended"
    assert kinds(seen) == ["plan", "stop", "build", "review-loop", "open-pr", "review-loop", "stop"]
    texts = [out for _, out in seen]
    assert "github-review-poll.sh" in texts[5]
    assert "unattended stop procedure" in texts[6]
    assert next_.record()["cycle"]["steps"][3]["loop"]["steps"][2]["repair"]["else"] == "defer"


def reach(next_: Next, *done: str) -> str:
    out = next_()
    for step_id in done:
        out = next_("--done", step_id)
    return out


def test_review_loop_offers_the_findings_question_and_states_the_repair_rule(next_: Next) -> None:
    out = reach(next_, "1", "2", "3")

    assert "--significant" in out and "--clean" not in out
    assert "down to severity `all`" in out and "`ask`" in out
    assert "## step 4.ask: stop" in next_("--done", "4", "--significant")


def test_a_custom_repair_rule_reaches_the_review_loop(next_: Next) -> None:
    user_config(
        "cycles:\n  default:\n    - loop:\n        max_rounds: 2\n        steps:\n"
        "          - review: local\n          - triage\n          - repair: {auto: none, else: defer}\n"
    )

    out = next_()

    assert "down to severity `none`" in out
    assert "defer any significant findings" in out and "--significant" not in out


def test_interactive_github_step_carries_its_own_round_cap(next_: Next) -> None:
    out = reach(next_, "1", "2", "3", "4", "5")

    assert "do not start another round after round 3" in out


def test_unattended_chain_reviews_each_ticket(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_ws(worktree, tickets=2)
    user_config("reviews:\n  github:\n    unattended: true\n")

    seen = Next(worktree, capsys).walk()

    assert kinds(seen)[2:7] == ["build", "review-loop", "build", "review-loop", "review-loop"]
    assert "on this ticket's changes only" in seen[3][1]


def test_chain_with_local_review_disabled_still_builds_every_ticket(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_ws(worktree, tickets=2)
    user_config("reviews:\n  local:\n    enabled: false\n")

    seen = Next(worktree, capsys).walk()

    assert kinds(seen).count("build") == 2


def test_a_stalled_chain_is_not_marked_done(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_ws(worktree, tickets=2)

    out = reach(Next(worktree, capsys), "1", "2")

    assert "do not run `fovea next --done`" in out


def test_a_custom_loop_that_defers_never_asks(next_: Next) -> None:
    user_config(
        "cycles:\n  default:\n    - loop:\n        max_rounds: 1\n        steps:\n"
        "          - triage\n          - repair: {auto: major, else: defer}\n    - build\n"
    )
    next_()

    out = next_("--done", "1.r1.1")

    assert "defer any significant findings" in out and "add `--significant`" not in out.lower()
    assert "## step 2: build" in next_("--done", "1.r1.2", "--significant")


def test_a_bare_human_review_waits_for_it(next_: Next) -> None:
    user_config("reviews:\n  owner:\n    source: human\ncycles:\n  default:\n    - review: owner\n")

    assert "Wait for the `owner` review" in next_()


def test_github_steps_print_a_runnable_poll_path(next_: Next) -> None:
    interactive = reach(next_, "1", "2", "3", "4", "5")
    user_config("reviews:\n  github:\n    unattended: true\n")
    next_("--reset")
    unattended = reach(next_, "1", "2", "3.t1.1", "4", "5")

    for out in (interactive, unattended):
        assert "CLAUDE_PLUGIN_ROOT" not in out
        [script] = re.findall(r"`(/[^`]+github-review-poll\.sh)`", out)
        assert Path(script).is_file()


def test_a_clean_review_does_not_skip_the_rest_of_the_round(next_: Next) -> None:
    user_config(
        "cycles:\n  default:\n    - loop:\n        max_rounds: 2\n        steps:\n"
        "          - parallel:\n              - review: local\n              - review: github\n"
        "          - triage\n"
    )

    assert "--clean" not in next_()
    assert "--clean is not for a review step" in next_("--done", "1.r1.1.1", "--clean", code=1)


def test_the_github_poll_sign_off_and_alert_order(next_: Next) -> None:
    interactive = reach(next_, "1", "2", "3", "4", "5")

    assert "Exit 3 is reviewer sign-off" in interactive
    assert "fovea phase --review G ok --session claude-n1" in interactive
    user_config("reviews:\n  github:\n    unattended: true\n")
    next_("--reset")
    unattended = reach(next_, "1", "2", "3.t1.1", "4", "5")
    assert "before the procedure raises its `--attn` request" in unattended
