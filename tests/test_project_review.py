"""`fovea pending-actions`, `project-review-config` and `project-review-apply` (ADR-0011)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from fovea import cli
from test_tracker import FakeGh, gh, issue, repo, run

__all__ = ["gh", "repo"]

HEADER = "| issue | action | detail | command |"


def upsert(file: Path, issue_id: str, action: str, detail: str, *extra: str) -> int:
    return cli.main(["pending-actions", "upsert", str(file), "--issue", issue_id, "--action", action,
                     "--detail", detail, *extra])


def test_upsert_creates_the_table_and_replaces_a_matching_row(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "docs" / "pending.md"
    assert upsert(file, "12", "close", "first") == 0
    assert upsert(file, "013", "close", "other", "--command", "gh issue close 13") == 0
    assert upsert(file, "12", "close", "a | b") == 0
    assert file.read_text().splitlines() == [
        HEADER, "| --- | --- | --- | --- |",
        r"| 12 | close | a \| b |  |",
        "| 13 | close | other | gh issue close 13 |",
    ]
    rc, out, _ = run(capsys, "pending-actions", "list", str(file))
    assert rc == 0
    assert out == "12\tclose\ta | b\t\n13\tclose\tother\tgh issue close 13\n"


def test_upsert_keeps_surrounding_text_and_file_mode(repo: Path, tmp_path: Path) -> None:
    file = tmp_path / "pending.md"
    file.write_text(f"# Queue\n\n{HEADER}\n| --- | --- | --- | --- |\n\nTrailing note.\n", encoding="utf-8")
    file.chmod(0o640)
    assert upsert(file, "new-abcdef123456", "file-ticket", "d") == 0
    assert file.read_text().splitlines()[-3:] == [
        "| new-abcdef123456 | file-ticket | d |  |", "", "Trailing note.",
    ]
    assert file.stat().st_mode & 0o777 == 0o640


def test_has_answers_by_exit_code(repo: Path, tmp_path: Path) -> None:
    file = tmp_path / "pending.md"
    upsert(file, "7", "close", "d")
    assert cli.main(["pending-actions", "has", str(file), "--issue", "7", "--action", "close"]) == 0
    assert cli.main(["pending-actions", "has", str(file), "--issue", "7", "--action", "redefine"]) == 1
    assert cli.main(["pending-actions", "has", str(tmp_path / "none"), "--issue", "7", "--action", "x"]) == 1


@pytest.mark.parametrize(("issue_id", "detail"), [("abc", "d"), ("7", "two\nlines"), ("7", "a\ttab")])
def test_upsert_rejects_malformed_fields(repo: Path, tmp_path: Path, issue_id: str, detail: str) -> None:
    file = tmp_path / "pending.md"
    assert upsert(file, issue_id, "close", detail) == 2
    assert not file.exists()


CONFIG = """# Project review settings

## Review state
- backlog: `docs/backlog.md`
- archive: `<path>`
- pending-actions: `docs/pending.md`

## Actions
- file-tickets: P1 NEW
<!-- a comment -->
- ticket-labels: `debt`, `review`
- queue-ticket-closures: on
- doc-pr: off

## Delivery
file:reports/review.md
<!-- inline | file:<path> | email:<address> -->
- fallback: inline
"""


def parse(tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str) -> tuple[int, str, str]:
    doc = tmp_path / "project-review.md"
    doc.write_text(text, encoding="utf-8")
    return run(capsys, "project-review-config", str(doc))


def test_config_parses_review_state_actions_and_delivery(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out, _ = parse(tmp_path, capsys, CONFIG)
    assert rc == 0
    assert json.loads(out) == {
        "actions": {"file_tickets": {"severity": "P1", "status": "NEW"}, "labels": ["debt", "review"],
                    "queue_closures": True, "doc_pr": False},
        "delivery": {"kind": "file", "target": "reports/review.md", "fallback": {"kind": "inline", "target": ""}},
        "review_state": {"backlog": "docs/backlog.md", "archive": None, "pending_actions": "docs/pending.md"},
    }


def test_config_without_actions_or_delivery_is_report_only_inline(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out, _ = parse(tmp_path, capsys, "## Actions\n\nnothing listed\n")
    parsed = json.loads(out)
    assert rc == 0
    assert parsed["actions"] is None
    assert parsed["delivery"] == {"kind": "inline", "target": "", "fallback": {"kind": "inline", "target": ""}}


def test_config_treats_placeholders_as_unset(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = "## Actions\n- file-tickets: off\n- ticket-labels: `<label>`\n\n## Delivery\nemail:<address>\n"
    parsed = json.loads(parse(tmp_path, capsys, text)[1])
    assert parsed["actions"] == {"file_tickets": None, "labels": [], "queue_closures": False, "doc_pr": False}
    assert parsed["delivery"]["kind"] == "inline"


@pytest.mark.parametrize(
    "text",
    [
        "## Actions\n- file-tickets: P9 NEW\n",
        "## Actions\n- file-tickets: P1\n",
        "## Actions\n- file-tickets: P1 OLD\n",
        "## Actions\n- doc-pr: yes\n",
        "## Delivery\ncarrier-pigeon\n",
        "## Delivery\ninline\n- fallback: email:a@b.c\n",
    ],
)
def test_config_rejects_unparseable_values(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    rc, out, err = parse(tmp_path, capsys, text)
    assert (rc, out) == (1, "")
    assert "project-review-config" in err


def finding(title: str, severity: str = "P1", status: str = "NEW") -> dict[str, str]:
    return {"lens": "quality", "severity": severity, "status": status, "title": title, "body": f"About {title}."}


class Apply:
    def __init__(self, repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.repo, self.capsys = repo, capsys
        self.pending = repo / "docs" / "pending.md"

    def __call__(
        self, findings: list[dict[str, str]], closures: list[dict[str, object]] | None = None, **actions: object
    ) -> tuple[int, list[list[str]]]:
        findings_file = self.repo.parent / "findings.json"
        findings_file.write_text(json.dumps({"findings": findings, "closures": closures or []}), encoding="utf-8")
        config = {
            "actions": {"file_tickets": {"severity": "P1", "status": "NEW"}, "labels": [],
                        "queue_closures": True, "doc_pr": False, **actions},
            "review_state": {"pending_actions": "docs/pending.md"},
        }
        config_file = self.repo.parent / "config.json"
        config_file.write_text(json.dumps(config), encoding="utf-8")
        rc, out, _ = run(self.capsys, "project-review-apply", str(findings_file), str(config_file))
        return rc, [line.split("\t") for line in out.splitlines()]


@pytest.fixture
def apply(repo: Path, capsys: pytest.CaptureFixture[str]) -> Apply:
    return Apply(repo, capsys)


def test_apply_files_each_new_finding_once(apply: Apply, gh: FakeGh) -> None:
    findings = [finding("Leaky lock"), finding("Minor", "P3"), finding("Old", status="KNOWN"),
                finding("Ticketed", status="ALREADY TICKETED")]
    rc, lines = apply(findings)
    assert rc == 0
    assert [line[0] for line in lines] == ["filed"]
    key = lines[0][1]
    assert gh.issues()[0]["body"] == f"About Leaky lock.\n\n<!-- project-review-key: {key} -->\n"
    rc, lines = apply([finding("leaky   LOCK!")])
    assert lines == [["duplicate", key, "#100"]]
    assert len(gh.issues()) == 1


def test_apply_retries_without_labels_when_a_label_is_missing(apply: Apply, gh: FakeGh) -> None:
    gh.set(missing_labels=["nope"])
    rc, lines = apply([finding("A")], labels=["nope"])
    assert (rc, lines[0][0]) == (0, "filed")
    assert gh.issues()[0]["labels"] == []


def test_apply_does_not_retry_a_create_that_failed_for_another_reason(apply: Apply, gh: FakeGh) -> None:
    gh.set(fail_create=True)
    rc, lines = apply([finding("A")], labels=["debt"])
    assert (rc, lines[0][0]) == (1, "failed")
    assert gh.issues() == []


def test_apply_reports_a_failed_create(apply: Apply, gh: FakeGh) -> None:
    gh.set(fail_create=True)
    rc, lines = apply([finding("A")])
    assert rc == 1
    assert lines[0][0] == "failed"
    assert lines[0][2] == "P1 quality: A"


def test_apply_queues_findings_when_the_pull_is_truncated(apply: Apply, gh: FakeGh) -> None:
    gh.set([issue(n) for n in range(501)])
    rc, lines = apply([finding("A")])
    assert rc == 0
    assert lines[0][0] == "queued"
    assert lines[0][2] == "file-ticket"
    assert f"| {lines[0][1]} | file-ticket | P1 quality: A |  |" in apply.pending.read_text()


def test_apply_queues_findings_for_a_provider_that_cannot_list(apply: Apply, gh: FakeGh) -> None:
    config = Path(os.environ["XDG_CONFIG_HOME"]) / "fovea" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("tracker:\n  provider: shortcut\n", encoding="utf-8")
    rc, lines = apply([finding("A")])
    assert (rc, lines[0][0]) == (0, "queued")
    assert gh.issues() == []


def test_apply_queues_a_pending_closure_and_never_edits_tickets(apply: Apply, gh: FakeGh) -> None:
    gh.set([issue(5)])
    closures: list[dict[str, object]] = [
        {"issue": 5, "action": "close", "detail": "done\nalready", "command": "gh issue close 5"}
    ]
    rc, lines = apply([], closures)
    apply([], closures)
    assert (rc, lines) == (0, [["queued", "5", "close"]])
    rows = [line for line in apply.pending.read_text().splitlines() if line.startswith("| 5 ")]
    assert rows == ["| 5 | close | done already | gh issue close 5 |"]
    assert gh.issues() == [issue(5)]


def test_apply_without_a_pending_path_reports_skipped(apply: Apply, gh: FakeGh, tmp_path: Path) -> None:
    findings = tmp_path / "f.json"
    findings.write_text(json.dumps({"findings": [], "closures": [{"issue": 1, "action": "close", "detail": "d"}]}))
    config = tmp_path / "c.json"
    config.write_text(json.dumps({"actions": {"queue_closures": True}, "review_state": {}}))
    rc, out, _ = run(apply.capsys, "project-review-apply", str(findings), str(config))
    assert (rc, out) == (0, "skipped\t1\tno pending-actions path in § Review state\n")


def test_apply_rejects_a_findings_file_without_a_list(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    findings = tmp_path / "f.json"
    findings.write_text("{}")
    config = tmp_path / "c.json"
    config.write_text("{}")
    rc, _, err = run(capsys, "project-review-apply", str(findings), str(config))
    assert rc == 1
    assert "findings" in err


def test_apply_dedups_against_closed_tickets(apply: Apply, gh: FakeGh) -> None:
    from fovea.commands.project_review import finding_key

    key = finding_key("Leaky lock")
    gh.set([issue(7, "CLOSED", f"x\n<!-- project-review-key: {key} -->")])
    rc, lines = apply([finding("Leaky lock")])
    assert (rc, lines) == (0, [["duplicate", key, "#7"]])
    assert len(gh.issues()) == 1


@pytest.mark.parametrize("payload", [{"findings": [1]}, {"findings": [], "closures": ["x"]}])
def test_apply_rejects_non_object_entries(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], payload: dict[str, object]
) -> None:
    findings = tmp_path / "f.json"
    findings.write_text(json.dumps(payload))
    config = tmp_path / "c.json"
    config.write_text("{}")
    rc, _, err = run(capsys, "project-review-apply", str(findings), str(config))
    assert rc == 1
    assert "project-review-apply" in err


def test_apply_skips_a_finding_missing_required_fields(apply: Apply, gh: FakeGh) -> None:
    rc, lines = apply([{"title": "A"}])
    assert (rc, lines) == (0, [])
    assert gh.issues() == []


def test_upsert_into_an_empty_file_has_no_leading_blank_line(repo: Path, tmp_path: Path) -> None:
    file = tmp_path / "pending.md"
    file.write_text("")
    assert upsert(file, "3", "close", "d") == 0
    assert file.read_text().splitlines()[0] == HEADER
