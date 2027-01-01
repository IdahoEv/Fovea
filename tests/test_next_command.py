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


LOCAL = ["review", "triage", "repair"]
DEFAULT = ["plan", "stop", "build", *LOCAL * 3, "open-pr", *LOCAL * 3, "stop"]


def kinds(seen: list[tuple[str, str]]) -> list[str]:
    return [re.search(r"^## step \S+: (\S+)", out, re.M).group(1) for _, out in seen]  # type: ignore[union-attr]


def test_default_cycle_walks_to_completion(next_: Next) -> None:
    seen = next_.walk()

    assert kinds(seen) == DEFAULT
    texts = [out for _, out in seen]
    assert "--cause plan-approval" in texts[1] and "Approve the plan for GitHub issue #7?" in texts[1]
    assert "Local review `local`, round 1 of 3" in texts[3] and "read-only reviewers" in texts[3]
    assert "fovea:review-triage-agent" in texts[4] and "`critical`, `major` or `minor`" in texts[4]
    assert "Commit the fixes" in texts[5] and "fovea request-review" not in texts[5]
    assert "/open-pr" in texts[12] and "pr-draft.json" in texts[12]
    assert "GitHub review `github`, round 1 of 3" in texts[13]
    assert "Stop before merge" in texts[-1]
    assert not any("/local-review-cycle " in t or "/github-review-comments" in t for t in texts)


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

    assert stages == ["plan", "plan", "wip", *["review"] * (len(DEFAULT) - 3)]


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

    assert "## step 4.r1.1: review" in out and "--session claude-n2" in out


def test_config_edits_wait_for_a_reset(next_: Next) -> None:
    next_()
    next_("--done", "1")
    user_config("cycles:\n  default:\n    - prompt: Write the release note.\n")

    assert "## step 2: stop" in next_()
    reset = next_("--reset")

    assert "## step 1: prompt" in reset and "Write the release note." in reset


def test_a_disabled_review_is_skipped(next_: Next) -> None:
    user_config("reviews:\n  github:\n    enabled: false\n")

    assert kinds(next_.walk()) == ["plan", "stop", "build", *LOCAL * 3, "open-pr", "stop"]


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
        "plan", "stop", *["build", *LOCAL] * 2, *LOCAL * 3, "open-pr", *LOCAL * 3, "stop",
    ]
    texts = [out for _, out in seen]
    head = next_.record()["cycle"]["heads"]["3.t1.2.r1.3"]
    assert "ticket 7 (1 of 2" in texts[2] and "ticket 8 (2 of 2" in texts[6]
    assert "BASE `origin/<default branch>`" in texts[3] and "obvious correctness bugs only" in texts[3]
    assert f"BASE `{head}`" in texts[7] and "this ticket's changes only" in texts[7]
    assert "the whole chain" in texts[10]
    assert "One PR closes every ticket" in texts[19]


def test_unattended_cycle(next_: Next) -> None:
    user_config("reviews:\n  github:\n    unattended: true\n")

    seen = next_.walk()

    assert next_.record()["cycle"]["name"] == "unattended"
    assert kinds(seen) == DEFAULT
    texts = [out for _, out in seen]
    assert "github-review-poll.sh" in texts[13]
    assert "one table across every local and GitHub round" in texts[-1] and "--attn" in texts[-1]
    assert next_.record()["cycle"]["steps"][3]["loop"]["steps"][2]["repair"]["else"] == "defer"


def reach(next_: Next, *done: str) -> str:
    out = next_()
    for step_id in done:
        out = next_("--done", step_id)
    return out


def finish_rounds(next_: Next, loop: str, rounds: int) -> None:
    for number in range(1, rounds + 1):
        for index in (1, 2, 3):
            next_("--done", f"{loop}.r{number}.{index}")


def test_the_last_round_offers_the_findings_question(next_: Next) -> None:
    out = reach(next_, "1", "2", "3", "4.r1.1")

    assert "--significant" in out and "`critical` or `major`" in out
    next_("--done", "4.r1.2")
    next_("--done", "4.r1.3")
    finish_rounds(next_, "4", 2)
    for step_id in ("4.r3.1", "4.r3.2"):
        next_("--done", step_id)

    assert "## step 4.ask: stop" in next_("--done", "4.r3.3", "--significant")


def test_leaving_a_loop_early_with_significant_findings_asks(next_: Next) -> None:
    reach(next_, "1", "2", "3", "4.r1.1")

    assert "## step 4.ask: stop" in next_("--done", "4.r1.2", "--clean", "--significant")
    assert "## step 5: open-pr" in next_("--done", "4.ask")


def test_max_rounds_ends_the_loop(next_: Next) -> None:
    reach(next_, "1", "2", "3")
    finish_rounds(next_, "4", 3)

    assert "## step 5: open-pr" in next_()


@pytest.mark.parametrize(
    ("auto", "fixed"),
    [
        ("all", "`critical`, `major` and `minor`"),
        ("major", "`critical` and `major`"),
        ("critical", "`critical`"),
        ("none", "no"),
    ],
)
@pytest.mark.parametrize(("other", "rest"), [("ask", "ask which to fix"), ("defer", "record them as deferred")])
def test_repair_honors_auto_and_else(next_: Next, auto: str, fixed: str, other: str, rest: str) -> None:
    user_config(
        "cycles:\n  default:\n    - loop:\n        max_rounds: 2\n        steps:\n"
        f"          - review: local\n          - triage\n          - repair: {{auto: {auto}, else: {other}}}\n"
    )

    out = reach(next_, "1.r1.1", "1.r1.2")

    assert f"Fix without asking: {fixed} findings." in out
    assert rest in out
    assert ("defer any significant findings" in out) == (other == "defer")


PARALLEL = (
    "cycles:\n  default:\n    - loop:\n        max_rounds: 2\n        steps:\n"
    "          - parallel:\n              - review: local\n              - review: github\n"
    "          - triage\n          - repair: {auto: all, else: ask}\n"
)


def test_parallel_runs_local_and_github_review_together(next_: Next) -> None:
    user_config(PARALLEL)

    out = next_()

    assert "## step 1.r1.1.1: review" in out and "## step 1.r1.1.2: review" in out
    assert "Run these 2 steps together" in out
    assert "--clean" not in out
    assert "--clean is not for a review step" in next_("--done", "1.r1.1.1", "--clean", code=1)
    assert "## step 1.r1.1.1: review" in next_("--done", "1.r1.1.2")
    triage = next_("--done", "1.r1.1.1")
    assert "Sources: local, github" in triage and "no replies are waiting" in triage


def test_a_github_loop_commits_pushes_replies_and_re_requests(next_: Next) -> None:
    out = reach(next_, "1", "2", "3")
    finish_rounds(next_, "4", 3)
    out = reach(next_, "5", "6.r1.1", "6.r1.2")

    for expected in ("Commit the fixes", "Push", "planned GitHub actions", "fovea request-review", "--review-summary G"):
        assert expected in out
    assert "add `--clean`" in out


def test_only_a_clean_github_exit_accepts_the_round(next_: Next) -> None:
    reach(next_, "1", "2", "3")
    finish_rounds(next_, "4", 3)
    out = reach(next_, "5", "6.r1.1", "6.r1.2")

    assert "If you add `--clean`" in out and "fovea phase --review G ok" in out
    for step_id in ("6.r1.3", "6.r2.1", "6.r2.2", "6.r2.3", "6.r3.1", "6.r3.2"):
        out = next_("--done", step_id)
    assert "At the round cap" in out and "unaccepted" in out


def test_unattended_chain_reviews_each_ticket(
    state_root: Path, worktree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_ws(worktree, tickets=2)
    user_config("reviews:\n  github:\n    unattended: true\n")

    seen = Next(worktree, capsys).walk()

    assert kinds(seen)[2:10] == ["build", *LOCAL, "build", *LOCAL]
    assert "this ticket's changes only" in seen[3][1]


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


def reach_github_review(next_: Next) -> str:
    out = next_()
    while "GitHub review `github`" not in out:
        out = next_("--done", re.search(r"^## step (\S+):", out, re.M).group(1))  # type: ignore[union-attr]
    return out


@pytest.mark.parametrize("config", ["", "reviews:\n  github:\n    unattended: true\n"])
def test_the_github_review_step_polls_and_handles_sign_off(next_: Next, config: str) -> None:
    if config:
        user_config(config)

    out = reach_github_review(next_)

    assert "CLAUDE_PLUGIN_ROOT" not in out
    [script] = re.findall(r"`(/[^`]+github-review-poll\.sh)`", out)
    assert Path(script).is_file()
    assert "fovea phase --review G ok --session claude-n1" in out
