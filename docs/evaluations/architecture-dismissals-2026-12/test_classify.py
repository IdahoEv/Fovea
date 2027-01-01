import pytest
from classify import class_rows, dismissed, finding_key, read_labels


def event(**kw):
    return {"event": "review.finding", "repo": "o/r", "branch": "b", "source": "local",
            "ts": "2026-11-01T00:00:00Z", "reviewer": "pr-lens-architecture",
            "verdict": "dismissed", "validity": "partial", "reason": "why", **kw}


def test_dismissed_keeps_architecture_findings_triage_threw_out():
    events = [
        event(finding_id="1", reason="dismissed"),
        event(finding_id="2", verdict="fixed", validity="valid"),
        event(finding_id="3", verdict="deferred", validity="rejected", reason="rejected"),
        event(finding_id="4", reviewer="correctness"),
        event(finding_id="5", ts="2026-10-01T00:00:00Z"),
    ]

    assert [f["reason"] for f in dismissed(events)] == ["dismissed", "rejected"]


def test_finding_key_is_stable_and_distinguishes_reasons():
    first, second = dismissed([event(finding_id="1"), event(finding_id="2", reason="other")])

    assert finding_key(first) == finding_key(dict(first))
    assert finding_key(first) != finding_key(second)


def test_class_rows_counts_every_class_largest_first():
    findings = dismissed([event(finding_id=str(i), reason=r) for i, r in enumerate("abc")])
    labels = dict(zip(map(finding_key, findings), ["style", "duplication", "style"], strict=True))

    rows = class_rows(findings, labels)

    assert rows[:2] == [("style", 2), ("duplication", 1)]
    assert sum(n for _, n in rows) == 3


def test_class_rows_refuses_an_unlabelled_finding():
    with pytest.raises(KeyError):
        class_rows(dismissed([event(finding_id="1")]), {})


def test_read_labels_rejects_an_unknown_class(tmp_path):
    path = tmp_path / "labels.txt"
    path.write_text("abc nonsense\n")

    with pytest.raises(ValueError, match="nonsense"):
        read_labels(path)
