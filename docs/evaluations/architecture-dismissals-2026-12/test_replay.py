from replay_cases import first_round_sha, ticket_number
from replay_score import arm_score, lost, shuffled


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


HISTORY = {"h1": "fixed", "h2": "dismissed", "h3": "fixed"}


def test_arm_score_prefers_the_logged_verdict_over_the_judge():
    judged = [
        {"match": "h1", "verdict": "dismiss"},
        {"match": "h2", "verdict": "fix"},
        {"match": None, "verdict": "dismiss"},
        {"match": None, "verdict": "fix"},
    ]

    score = arm_score(judged, HISTORY)

    assert (score["raised"], score["dismissed"]) == (4, 2)
    assert score["judge_dismissed"] == 2
    assert score["fixed_found"] == {"h1"}


def test_lost_lists_fixed_findings_only_the_old_brief_found():
    assert lost({"h1", "h3"}, {"h3"}) == {"h1"}
