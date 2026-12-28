import json

import pytest
from aggregate import coverage, precision, recall
from local_sources import transcript_findings, worktree_of
from records import (
    dedupe_local,
    last_round_sha,
    lens_name,
    period,
    read_jsonl,
    reported,
    seen_bucket,
    valid_bot,
)
from report import claim_key, judged_rows, local_in_window, read_judgments, themed_precision


def local(**kw):
    return {"event": "review.finding", "repo": "o/r", "branch": "b", "source": "local",
            "ts": "2026-11-01T00:00:00Z", "reviewer": "correctness-reviewer",
            "verdict": "fixed", "validity": "valid", "round": 1, **kw}


def test_read_jsonl_counts_unreadable_lines(tmp_path):
    log = tmp_path / "log.jsonl"
    log.write_text('{"a": 1}\nnot json\n{"a": 2}\n')

    events, bad = read_jsonl(log)

    assert [e["a"] for e in events] == [1, 2]
    assert bad == 1


def test_lens_name_merges_every_historical_spelling():
    names = ["correctness-reviewer", "pr-reviewer-correctness", "fovea:pr-lens-correctness",
             "correctness", "pr-reviewer-correctness severity=Low verdict=fixed"]

    assert {lens_name(n) for n in names} == {"correctness"}


def test_period_boundaries():
    assert period("2026-11-17T23:00:00Z") == "P0"
    assert period("2026-11-18T05:00:00Z") == "P1"
    assert period("2026-11-23T08:00:00Z") == "P2"
    assert period("2026-12-10T00:00:00Z") == "P3"


def test_dedupe_local_merges_reviewers_sharing_a_finding_id():
    events = [local(finding_id="r1-1"), local(finding_id="r1-1", reviewer="pr-reviewer-robustness"),
              local(finding_id="r1-2"), local(source="bot")]

    found = dedupe_local(events)

    assert [f["lenses"] for f in found] == [["correctness", "robustness"], ["correctness"]]


def test_dedupe_local_keeps_equal_ids_from_different_branches_apart():
    events = [local(finding_id="r1-1"), local(finding_id="r1-1", branch="other")]

    assert len(dedupe_local(events)) == 2


def test_dedupe_local_keeps_equal_ids_from_later_cycles_apart():
    start = {"event": "review.round", "repo": "o/r", "branch": "b", "round": 1, "state": "start"}
    done = {"event": "review.result", "repo": "o/r", "branch": "b", "round": 1}
    finding = local(finding_id="r1-1")

    assert len(dedupe_local([start, finding, finding, start, finding])) == 2
    assert len(dedupe_local([finding, done, finding])) == 2
    assert len(dedupe_local([finding, {**done, "source": "bot"}, finding])) == 1


def test_last_round_sha_takes_the_newest_cycle_not_the_highest_round():
    def start(round_, ts, sha):
        return {"event": "review.round", "state": "start", "round": round_, "ts": ts, "sha": sha}

    events = [start(1, "1", "a"), start(3, "2", "b"), start(1, "3", "c")]

    assert last_round_sha(events) == {1: "c"}
    assert last_round_sha([]) == {}


def test_seen_bucket_keeps_unverified_misses_out_of_seen():
    statuses = ["in reviewed diff", "in reviewed diff (SHA unverified)",
                "code not in the diff the reviewer saw"]

    assert [seen_bucket(s) for s in statuses] == ["seen", "unverified", "unseen"]


def test_local_findings_are_dated_like_recall():
    class Data:
        local = [{"repo": "o/r", "branch": "b", "ts": "2026-11-19T00:00:00Z"}]

        def review_date(self, pr):
            return "2026-11-01T00:00:00Z"

    assert [f["period"] for f in local_in_window(Data())] == ["P0"]


def themed(claim, verdict):
    return {"repo": "o/r", "branch": "b", "ts": "t", "path": "a.py", "claim": claim,
            "verdict": verdict}


def test_theme_codes_follow_their_claim_when_findings_are_added():
    coded = themed("first", "dismissed")
    codes = {claim_key(coded): "E"}

    out = themed_precision([themed("new", "fixed"), coded], codes)

    assert out == {"error and failure paths": (1, 1)}


def test_theme_codes_for_vanished_findings_are_an_error():
    with pytest.raises(SystemExit):
        themed_precision([], {"gone": "E"})


def test_valid_bot_prefers_the_logged_triage_over_thread_inference():
    fetched = [{"comment_id": 1, "validity": "valid", "reason": "thread-resolved"},
               {"comment_id": 2, "validity": "valid", "reason": "unresolved-at-merge"}]
    logged = {1: {"validity": "rejected"}}

    out = valid_bot(fetched, logged, judged={2: "valid"})

    assert [(f["validity"], f["basis"]) for f in out] == [("rejected", "logged"), ("valid", "judged")]


def test_recall_counts_matches_among_valid_findings():
    rows = [{"period": "P0", "matched": True, "theme": "x"},
            {"period": "P0", "matched": False, "theme": "x"},
            {"period": "P1", "matched": False, "theme": "y"}]

    assert recall(rows, "period") == {"P0": (1, 2), "P1": (0, 1)}


def test_precision_counts_dismissed_or_rejected_once():
    found = [{"lenses": ["correctness"], "verdict": "dismissed", "validity": "rejected"},
             {"lenses": ["correctness"], "verdict": "fixed", "validity": "partial"}]

    assert precision(found, lambda f: f["lenses"]) == {"correctness": (1, 2)}


def test_coverage_reports_findings_missing_from_the_log():
    prs = [{"repo": "o/r", "findings": [{"comment_id": 1}, {"comment_id": 2}]},
           {"repo": "o/r", "findings": []}]

    assert coverage(prs, logged_ids={1}) == {"o/r": {"prs": 1, "full": 0, "found": 2, "logged": 1}}


def test_transcript_findings_takes_review_agents_only(tmp_path):
    for name, agent in (("agent-1", "fovea:pr-lens-correctness"),
                        ("agent-2", "github-review-repair-agent")):
        (tmp_path / f"{name}.meta.json").write_text(json.dumps({"agentType": agent}))
        head = {"cwd": "/x/Development/Fovea/wt", "gitBranch": "b", "timestamp": "2026-12-01"}
        (tmp_path / f"{name}.jsonl").write_text(json.dumps(head) + "\n")
    parsed = {"path": "/x/Development/Fovea/wt/a.py", "line": 3, "claim": "c"}

    found = transcript_findings(tmp_path, lambda _: {"report": ""}, lambda _: [parsed])

    assert [(f["repo"], f["branch"], f["path"], f["lenses"]) for f in found] == [
        ("IdahoEv/Fovea", "b", "a.py", ["correctness"])]


def test_worktree_of_reads_the_branch_from_paths_when_launched_on_main():
    text = "Checked `/x/Development/Fovea/Is9-thing/src/a.py:3`"

    assert worktree_of(text, "/x/Development/Fovea/main", "main") == ("IdahoEv/Fovea", "Is9-thing")


def test_reported_covers_findings_and_nonzero_round_totals():
    assert reported([{"event": "review.finding"}])
    assert reported([{"event": "review.result", "fixed": 0, "dismissed": 2}])
    assert not reported([{"event": "review.result", "fixed": 0, "dismissed": 0, "deferred": 0}])


def test_rows_join_judgments_to_valid_findings(tmp_path):
    path = tmp_path / "judgments.txt"
    path.write_text("1 E m\n2 L\n")
    found = [({"repo": "o/r"}, "P0", {"comment_id": 1, "validity": "valid"}),
             ({"repo": "o/r"}, "P0", {"comment_id": 2, "validity": "partial"}),
             ({"repo": "o/r"}, "P0", {"comment_id": 3, "validity": "rejected"})]

    rows = judged_rows(found, read_judgments(path))

    assert [(r["theme"], r["matched"]) for r in rows] == [("E", True), ("L", False)]
