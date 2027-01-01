from replay_cases import first_report, first_round_sha, ticket_number
from replay_score import arm_score, found_targets, shuffled


def start(ts, sha, **kw):
    return {"event": "review.round", "state": "start", "ts": ts, "sha": sha, **kw}


def test_first_round_sha_takes_the_code_before_any_fix():
    events = [start("2026-11-02", "fixed"), start("2026-11-01", "original")]

    assert first_round_sha(events) == "original"
    assert first_round_sha([{"event": "review.finding", "ts": "1"}]) is None


def test_ticket_number_comes_from_the_branch_name():
    assert ticket_number("Is248-cut-dismissed") == 248
    assert ticket_number("Is212+213-sync") == 212
    assert ticket_number("project-review-2026-12-13") is None


def test_shuffled_hides_the_arm_but_keeps_it_recoverable():
    arms = {"old": [{"defect": "a"}, {"defect": "b"}], "new": [{"defect": "c"}]}

    findings, origin = shuffled(arms, seed="case")

    assert sorted(f["defect"] for f in findings) == ["a", "b", "c"]
    assert all(set(f) == {"id", "defect"} for f in findings)
    assert sorted(origin.values()) == ["new", "old", "old"]


def test_first_report_keeps_only_the_first_round_run():
    rounds = [start("2026-11-01T10", "a"), start("2026-11-01T12", "b")]
    later = {"ts": "2026-11-01T13", "findings": ["fix-round"]}
    first = {"ts": "2026-11-01T11", "findings": ["first"]}

    assert first_report([later, first], rounds) == ["first"]
    assert first_report([later], rounds) is None
    assert first_report([first], []) is None


def test_arm_score_counts_only_dismissals_for_that_arm():
    origin = {"f0": "old", "f1": "old", "f2": "new"}
    verdicts = {"f0": "dismiss", "f1": "defer", "f2": "fix"}

    assert arm_score("old", origin, verdicts) == (2, 1)
    assert arm_score("new", origin, verdicts) == (1, 0)


def test_found_targets_ignores_unmatched_and_unknown_ids():
    origin = {"f0": "old", "f1": "new", "f2": "new"}
    matches = {"f0": "h1", "f1": None, "f2": "h9"}

    assert found_targets("old", origin, matches, {"h1"}) == {"h1"}
    assert found_targets("new", origin, matches, {"h1"}) == set()
