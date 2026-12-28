"""`fovea project-review-record` and `fovea project-review-report`."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from fovea import cli
from fovea.commands.project_review import finding_key
from fovea.record import paths
from fovea.telemetry import project_review as pr_telemetry


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    rc = cli.main(list(argv))
    out, err = capsys.readouterr()
    return rc, out, err


def _events(state_root: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for file in sorted(paths.telemetry_log_dir(state_root).glob("*.jsonl")):
        rows.extend(json.loads(line) for line in file.read_text(encoding="utf-8").splitlines())
    return rows


def test_record_completed_run_and_cross_lens_findings_without_leaking_text(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    payload = {
        "findings": [
            {
                "lens": "quality",
                "lenses": ["quality", "architecture"],
                "severity": "P1",
                "status": "NEW",
                "title": "Secret defect title in src/foo.py",
                "body": "Sensitive body content",
                "recurring": 3,
            },
            {
                "lens": "docs",
                "severity": "P3",
                "status": "KNOWN",
                "title": "Stale doc",
                "body": "Fix doc",
            },
        ],
        "closures": [{"issue": 5, "action": "close", "detail": "done"}],
    }
    findings_file = tmp_path / "findings.json"
    findings_file.write_text(json.dumps(payload), encoding="utf-8")

    rc, out, err = _run(
        capsys,
        "project-review-record",
        str(findings_file),
        "--outcome",
        "completed",
        "--run-id",
        "r-1",
        "--repo",
        "acme/widget",
        "--branch",
        "main",
        "--sha",
        "abc1234",
        "--window",
        "7",
        "--tracker-status",
        "ok",
        "--lens-run",
        "quality",
        "--lens-run",
        "architecture",
        "--lens-run",
        "docs",
        "--lens-skipped",
        "plan",
        "--dir",
        str(tmp_path),
    )
    assert (rc, err) == (0, "")
    assert out.strip() == "recorded\tr-1\t3"

    raw = _events(state_root)
    assert len(raw) == 4
    run_ev = raw[0]
    assert run_ev["type"] == "project_review.run"
    assert run_ev["run_id"] == "r-1"
    assert run_ev["outcome"] == "completed"
    assert run_ev["repo"] == "acme/widget"
    assert run_ev["default_branch"] == "main"
    assert run_ev["head_sha"] == "abc1234"
    assert run_ev["window_days"] == 7
    assert run_ev["tracker_status"] == "ok"
    assert run_ev["lenses_run"] == ["quality", "architecture", "docs"]
    assert run_ev["lenses_skipped"] == ["plan"]
    assert run_ev["findings_count"] == 2
    assert run_ev["closures_count"] == 1

    finding_evs = raw[1:]
    assert [e["lens"] for e in finding_evs] == ["quality", "architecture", "docs"]
    assert finding_evs[0]["finding_key"] == finding_key("Secret defect title in src/foo.py")
    assert finding_evs[0]["recurring"] == 3
    assert "recurring" not in finding_evs[2]
    dumped = json.dumps(raw)
    assert "Secret defect title" not in dumped
    assert "Sensitive body content" not in dumped


def test_record_skipped_and_aborted_without_findings_file(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out, _ = _run(
        capsys,
        "project-review-record",
        "--outcome",
        "skipped",
        "--run-id",
        "r-skip",
        "--repo",
        "acme/widget",
        "--window",
        "14",
        "--tracker-status",
        "skipped",
        "--dir",
        str(tmp_path),
    )
    assert rc == 0 and out.strip() == "recorded\tr-skip\t0"

    rc, out, _ = _run(
        capsys,
        "project-review-record",
        "--outcome",
        "aborted",
        "--run-id",
        "r-abort",
        "--repo",
        "acme/widget",
        "--tracker-status",
        "error",
        "--dir",
        str(tmp_path),
    )
    assert rc == 0 and out.strip() == "recorded\tr-abort\t0"

    events = _events(state_root)
    assert [(e["run_id"], e["outcome"]) for e in events] == [("r-skip", "skipped"), ("r-abort", "aborted")]


def test_record_respects_disabled_telemetry(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = Path(os.environ["XDG_CONFIG_HOME"]) / "fovea" / "config.yaml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text("telemetry:\n  enabled: false\n", encoding="utf-8")

    rc, out, _ = _run(
        capsys,
        "project-review-record",
        "--outcome",
        "skipped",
        "--run-id",
        "r-off",
        "--dir",
        str(tmp_path),
    )
    assert rc == 0
    assert out.strip() == "skipped\tr-off\ttelemetry disabled"
    assert _events(state_root) == []


def test_record_rejects_invalid_inputs(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, _, err = _run(capsys, "project-review-record", "--outcome", "completed", "--dir", str(tmp_path))
    assert rc == 1 and "requires a findings JSON" in err
    assert _events(state_root) == []

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"findings": [{"severity": "P1", "status": "NEW", "title": "x"}]}), encoding="utf-8")
    rc, _, err = _run(capsys, "project-review-record", str(bad), "--dir", str(tmp_path))
    assert rc == 1 and "finding missing lens" in err
    assert err.count("project-review-record:") == 1
    assert _events(state_root) == []

    partial = tmp_path / "partial.json"
    partial.write_text(
        json.dumps(
            {
                "findings": [
                    {"lens": "quality", "severity": "P1", "status": "NEW", "title": "valid first"},
                    {"lens": "docs", "severity": "P9", "status": "NEW", "title": "invalid second"},
                ]
            }
        ),
        encoding="utf-8",
    )
    rc, _, err = _run(capsys, "project-review-record", str(partial), "--dir", str(tmp_path))
    assert rc == 1 and "severity" in err
    assert _events(state_root) == []


def test_record_deduplicates_lenses_and_drops_empty_lens_flags(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "f.json"
    f.write_text(json.dumps({"findings": []}), encoding="utf-8")
    rc, _, _ = _run(
        capsys,
        "project-review-record",
        str(f),
        "--run-id",
        "r-dedup",
        "--lens-run",
        "quality",
        "--lens-run",
        "quality",
        "--lens-skipped",
        "",
        "--lens-skipped",
        "plan",
        "--lens-skipped",
        "plan",
        "--dir",
        str(tmp_path),
    )
    assert rc == 0
    ev = _events(state_root)[0]
    assert ev["lenses_run"] == ["quality"]
    assert ev["lenses_skipped"] == ["plan"]


@pytest.mark.parametrize("bad_since", ["yesterday", "20261210", "2026-W50-1"])
def test_report_rejects_invalid_since(bad_since: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, _, err = _run(capsys, "project-review-report", "--since", bad_since, "--dir", str(tmp_path))
    assert rc == 1 and "YYYY-MM-DD" in err


def test_report_groups_by_lens_and_filters_by_repo_and_since(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f1 = tmp_path / "f1.json"
    f1.write_text(
        json.dumps(
            {
                "findings": [
                    {"lens": "quality", "severity": "P1", "status": "NEW", "title": "A"},
                    {"lens": "quality", "severity": "P2", "status": "KNOWN", "title": "B"},
                ]
            }
        ),
        encoding="utf-8",
    )
    f2 = tmp_path / "f2.json"
    f2.write_text(
        json.dumps(
            {"findings": [{"lens": "docs", "severity": "P0", "status": "ALREADY TICKETED", "title": "C"}]}
        ),
        encoding="utf-8",
    )

    assert _run(
        capsys, "project-review-record", str(f1), "--run-id", "r1", "--repo", "acme/one",
        "--lens-run", "quality", "--lens-run", "docs", "--dir", str(tmp_path),
    )[0] == 0
    assert _run(
        capsys, "project-review-record", str(f2), "--run-id", "r2", "--repo", "acme/two",
        "--lens-run", "docs", "--dir", str(tmp_path),
    )[0] == 0
    assert _run(
        capsys, "project-review-record", "--outcome", "skipped", "--run-id", "r3", "--repo", "acme/one",
        "--dir", str(tmp_path),
    )[0] == 0

    rc, out, _ = _run(capsys, "project-review-report", "--repo", "acme/one", "--format", "json", "--dir", str(tmp_path))
    assert rc == 0
    data = json.loads(out)
    assert data["runs"] == {"total": 2, "completed": 1, "skipped": 1, "aborted": 0}
    assert data["findings_total"] == 2
    assert [row["lens"] for row in data["lenses"]] == ["quality", "docs"]
    quality, docs = data["lenses"]
    assert quality["runs"] == 1 and quality["findings"] == 2 and quality["per_run"] == 2.0
    assert quality["severity"]["P1"] == 1 and quality["severity"]["P2"] == 1
    assert quality["status"]["NEW"] == 1 and quality["status"]["KNOWN"] == 1
    assert docs["runs"] == 1 and docs["findings"] == 0 and docs["per_run"] == 0.0

    rc, table, _ = _run(capsys, "project-review-report", "--dir", str(tmp_path))
    assert rc == 0
    assert "Runs: 3 (completed: 2, skipped: 1, aborted: 0)" in table
    assert "| quality | 1 | 2 | 2.00 | 0 | 1 | 1 | 0 | 1 | 1 | 0 |" in table
    assert "| docs | 2 | 1 | 0.50 | 1 | 0 | 0 | 0 | 0 | 0 | 1 |" in table


def test_report_since_filter_and_empty_state(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, table, _ = _run(capsys, "project-review-report", "--dir", str(tmp_path))
    assert rc == 0
    assert "Runs: 0 (completed: 0, skipped: 0, aborted: 0)" in table
    assert "No lens data recorded." in table

    runs = [
        {
            "type": "project_review.run",
            "run_id": "r1",
            "time": "2026-12-01T10:00:00.000Z",
            "outcome": "completed",
            "lenses_run": ["a", "a"],
        },
        {
            "type": "project_review.run",
            "run_id": "r2",
            "time": "2026-12-20T10:00:00.000Z",
            "outcome": "completed",
            "lenses_run": ["a", "a"],
        },
        {
            "type": "project_review.run",
            "run_id": "r3",
            "time": "2026-12-21T10:00:00.000Z",
            "outcome": "aborted",
            "lenses_run": ["a"],
        },
    ]
    findings = [
        {
            "type": "project_review.finding",
            "run_id": "r1",
            "time": "2026-12-01T10:00:00.000Z",
            "lens": "a",
            "severity": "P1",
            "status": "NEW",
        },
        {
            "type": "project_review.finding",
            "run_id": "r2",
            "time": "2026-12-20T10:00:00.000Z",
            "lens": "a",
            "severity": "P2",
            "status": "KNOWN",
        },
        {
            "type": "project_review.finding",
            "run_id": "orphan",
            "time": "2026-12-22T10:00:00.000Z",
            "lens": "a",
            "severity": "P0",
            "status": "NEW",
        },
    ]
    summary = pr_telemetry.summarize(runs, findings, since="2026-12-10")
    assert summary["runs"]["total"] == 2
    assert summary["runs"]["completed"] == 1
    assert summary["runs"]["aborted"] == 1
    assert summary["findings_total"] == 1
    assert summary["lenses"][0]["runs"] == 1
    assert summary["lenses"][0]["per_run"] == 1.0
    assert summary["lenses"][0]["severity"]["P2"] == 1
    assert summary["lenses"][0]["severity"]["P0"] == 0
