import pytest
from calibrate import agreement, match_raw, round_sha
from triage import RunnerUnavailable, first_available, parse_runner, triage_rules


def test_parse_runner_splits_launcher_and_model():
    assert parse_runner("codex:gpt-x") == ("codex", "gpt-x")
    with pytest.raises(ValueError):
        parse_runner("opus")


def test_first_available_falls_back_and_names_the_runner_used():
    def call(runner):
        if runner[0] == "claude":
            raise RunnerUnavailable("quota")
        return "ok"

    assert first_available([("claude", "opus"), ("codex", "gpt-x")], call) == ("codex:gpt-x", "ok")
    with pytest.raises(RunnerUnavailable, match="quota"):
        first_available([("claude", "opus")], call)


def test_triage_rules_quotes_the_procedure_section():
    skill = "3. other\n## 3. Review\n2. launch\n3. discard\n4. table\n5. defer\n## 4. Finish\n5. no"

    assert triage_rules(skill) == "3. discard\n5. defer"


def test_match_raw_pairs_a_logged_finding_with_its_full_text():
    logged = {"path": "a.py", "line": 40}
    raw = [{"path": "a.py", "line": 90, "text": "far"}, {"path": "a.py", "line": 45, "text": "near"}]

    assert match_raw(logged, raw) == "near"
    assert match_raw({"path": "b.py", "line": 40}, raw) is None
    assert match_raw({"path": None, "line": None}, raw) is None


def test_round_sha_is_the_latest_start_of_that_round_before_the_finding():
    events = [
        {"event": "review.round", "state": "start", "round": 1, "ts": "1", "sha": "earlier"},
        {"event": "review.round", "state": "start", "round": 1, "ts": "3", "sha": "current"},
        {"event": "review.round", "state": "start", "round": 1, "ts": "9", "sha": "later"},
    ]

    assert round_sha(events, {"round": 1, "ts": "5"}) == "current"
    assert round_sha(events, {"round": 2, "ts": "5"}) is None


def test_agreement_reports_both_classes_separately():
    pairs = [("fixed", "fix"), ("fixed", "dismiss"), ("dismissed", "dismiss"),
             ("dismissed", "defer")]

    assert agreement(pairs) == {"fixed_kept": (1, 2), "dismissed_dropped": (1, 2),
                                "dismiss_rate": (2, 4)}
