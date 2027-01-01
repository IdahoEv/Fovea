"""Traversal of a declared cycle: which steps are pending, given what is done (ADR-0017)."""

from __future__ import annotations

from typing import Any

from fovea.lifecycle.cycle import engine

REPAIR = {"repair": {"auto": "all", "else": "ask"}}
REVIEW_LOOP = {"loop": {"max_rounds": 3, "steps": [{"review": "local"}, "triage", REPAIR]}}


def ids(steps: list[Any], done: list[str] | None = None, **kw: Any) -> list[str]:
    return [p.id for p in engine.pending(steps, done or [], **kw)]


def walk(steps: list[Any], **kw: Any) -> list[str]:
    """Complete every step in turn; returns the kinds in the order they were handed out."""
    done: list[str] = []
    kinds: list[str] = []
    while found := engine.pending(steps, done, **kw):
        kinds.append(found[0].kind)
        done.append(found[0].id)
    return kinds


def test_sequence_hands_out_one_step_at_a_time() -> None:
    steps = ["plan", "stop", "build"]

    assert ids(steps) == ["1"]
    assert ids(steps, ["1"]) == ["2"]
    assert ids(steps, ["1", "2", "3"]) == []


def test_each_step_knows_what_came_before_and_whether_it_is_last() -> None:
    steps = ["plan", "stop", "build", "stop"]

    first_stop = engine.pending(steps, ["1"])[0]
    last_stop = engine.pending(steps, ["1", "2", "3"])[0]

    assert (first_stop.after, first_stop.last) == ("plan", False)
    assert (last_stop.after, last_stop.last) == ("build", True)


def test_parallel_members_are_all_pending_and_completed_separately() -> None:
    steps = [{"parallel": [{"review": "local"}, {"review": "github"}]}, "stop"]

    assert ids(steps) == ["1.1", "1.2"]
    assert ids(steps, ["1.2"]) == ["1.1"]
    assert ids(steps, ["1.1", "1.2"]) == ["2"]


def test_loop_repeats_to_max_rounds() -> None:
    steps = [{"loop": {"max_rounds": 2, "steps": ["triage", REPAIR]}}, "stop"]

    assert walk(steps) == ["triage", "repair", "triage", "repair", "stop"]
    second = engine.pending(steps, ["1.r1.1", "1.r1.2"])[0]
    assert (second.id, second.loop, second.round, second.max_rounds) == ("1.r2.1", "1", 2, 2)


def test_exited_loop_is_skipped() -> None:
    steps = [{"loop": {"max_rounds": 3, "steps": ["triage", REPAIR]}}, "stop"]

    assert ids(steps, ["1.r1.1"], exited=["1"]) == ["2"]


def test_significant_findings_after_the_last_round_ask_before_moving_on() -> None:
    steps = [{"loop": {"max_rounds": 1, "steps": ["triage"]}}, "build"]

    ask = engine.pending(steps, ["1.r1.1"], ask=["1"])[0]

    assert (ask.id, ask.kind, ask.arg) == ("1.ask", "stop", "findings")
    assert ids(steps, ["1.r1.1", "1.ask"], ask=["1"]) == ["2"]


def test_a_review_loop_hands_out_review_triage_and_repair() -> None:
    assert walk([REVIEW_LOOP], exited=[])[:3] == ["review", "triage", "repair"]
    step = engine.pending([REVIEW_LOOP], [])[0]
    assert (step.id, step.round, step.max_rounds, step.reviews) == ("1.r1.1", 1, 3, ("local",))


def test_steps_in_a_loop_know_every_review_in_it() -> None:
    both = {"parallel": [{"review": "local"}, {"review": "github"}]}
    steps = [{"loop": {"max_rounds": 2, "steps": [both, "triage", REPAIR]}}]

    assert ids(steps) == ["1.r1.1.1", "1.r1.1.2"]
    triage = engine.pending(steps, ["1.r1.1.1", "1.r1.1.2"])[0]
    assert (triage.kind, triage.reviews) == ("triage", ("local", "github"))


def test_a_loop_left_early_still_asks_about_significant_findings() -> None:
    ask = engine.pending([REVIEW_LOOP, "build"], ["1.r1.1"], exited=["1"], ask=["1"])[0]

    assert (ask.id, ask.arg) == ("1.ask", "findings")


def test_per_ticket_repeats_for_each_ticket() -> None:
    steps = [{"per_ticket": ["build", "open-pr"]}, "stop"]

    assert walk(steps, tickets=2) == ["build", "open-pr", "build", "open-pr", "stop"]
    second = engine.pending(steps, ["1.t1.1", "1.t1.2"], tickets=2)[0]
    assert (second.id, second.ticket, second.ticket_prefix) == ("1.t2.1", 2, "1.t2.")


def test_loop_inside_per_ticket_exits_for_that_ticket_only() -> None:
    steps = [{"per_ticket": [{"loop": {"max_rounds": 2, "steps": ["triage"]}}]}]

    assert ids(steps, tickets=2, exited=["1.t1.1"]) == ["1.t2.1.r1.1"]


def test_prune_drops_disabled_reviews_and_loops_left_without_one() -> None:
    steps = [
        "build",
        REVIEW_LOOP,
        {"parallel": [{"review": "local"}, {"review": "github"}]},
        {"loop": {"max_rounds": 3, "steps": [{"review": "github"}, "triage", REPAIR]}},
        {"per_ticket": [{"review": "github"}]},
    ]

    assert engine.prune(steps, {"github"}) == ["build", REVIEW_LOOP, {"parallel": [{"review": "local"}]}]


def test_prune_keeps_a_loop_that_never_had_a_review() -> None:
    steps = [{"loop": {"max_rounds": 2, "steps": [{"run": "make test"}]}}]

    assert engine.prune(steps, {"github"}) == steps


def test_prune_keeps_the_other_work_around_a_disabled_review() -> None:
    steps = [
        {"per_ticket": ["build", REVIEW_LOOP]},
        {"parallel": [{"review": "local"}, {"run": "make test"}]},
    ]

    assert engine.prune(steps, {"local"}) == [{"per_ticket": ["build"]}, {"parallel": [{"run": "make test"}]}]


def test_ticket_reviews_can_be_dropped() -> None:
    steps = [{"per_ticket": ["build", REVIEW_LOOP]}, REVIEW_LOOP]

    assert engine.drop_ticket_reviews(steps) == [{"per_ticket": ["build"]}, REVIEW_LOOP]

    bare_steps = [{"per_ticket": ["build", {"review": "local"}, "triage", REPAIR]}, REVIEW_LOOP]
    assert engine.drop_ticket_reviews(bare_steps) == [{"per_ticket": ["build"]}, REVIEW_LOOP]


def test_steps_outside_a_loop_take_preceding_reviews_and_reset_between_groups() -> None:
    steps = [
        {"review": "local"},
        "triage",
        REPAIR,
        "open-pr",
        {"parallel": [{"review": "local"}, {"review": "github"}]},
        "triage",
        REPAIR,
    ]

    r1 = engine.pending(steps, [])[0]
    t1 = engine.pending(steps, ["1"])[0]
    rep1 = engine.pending(steps, ["1", "2"])[0]
    assert (r1.reviews, r1.review_group) == (("local",), "1")
    assert (t1.reviews, t1.review_group) == (("local",), "1")
    assert (rep1.reviews, rep1.review_group) == (("local",), "1")

    t2 = engine.pending(steps, ["1", "2", "3", "4", "5.1", "5.2"])[0]
    rep2 = engine.pending(steps, ["1", "2", "3", "4", "5.1", "5.2", "6"])[0]
    assert (t2.reviews, t2.review_group) == (("local", "github"), "5")
    assert (rep2.reviews, rep2.review_group) == (("local", "github"), "5")


def test_prune_drops_orphaned_bare_triage_and_repair_when_preceding_reviews_disabled() -> None:
    steps = [
        "build",
        {"review": "github"},
        "triage",
        REPAIR,
        "open-pr",
        {"review": "local"},
        "triage",
        REPAIR,
    ]

    assert engine.prune(steps, {"github"}) == ["build", "open-pr", {"review": "local"}, "triage", REPAIR]
    # Bare triage/repair with no preceding review is preserved.
    assert engine.prune(["triage", REPAIR], {"github"}) == ["triage", REPAIR]


def test_non_loop_stop_between_triage_and_repair_preserves_sources_and_prunes_cleanly() -> None:
    steps = ["build", {"review": "github"}, "triage", "stop", REPAIR]

    rep = engine.pending(steps, ["1", "2", "3", "4"])[0]
    assert (rep.kind, rep.reviews, rep.review_group) == ("repair", ("github",), "2")
    assert engine.prune(steps, {"github"}) == ["build"]


def test_has_review_after_walks_into_nested_per_ticket_containers() -> None:
    steps = [
        {
            "per_ticket": [
                "build",
                REVIEW_LOOP,
                "open-pr",
                {"loop": {"max_rounds": 2, "steps": [{"review": "github"}, "triage", REPAIR]}},
            ]
        },
        "stop",
    ]

    assert engine.has_review_after(steps, "1.t1.3") is True
    assert engine.has_review_after([{"per_ticket": ["build", REVIEW_LOOP, "open-pr"]}, "stop"], "1.t1.3") is False
