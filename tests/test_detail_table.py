"""`fovea show --table`: the detail text as label and value rows."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fovea import cli
from fovea.ui.detail_table import table_rows


def test_label_lines_become_pairs_and_the_rest_stay_text() -> None:
    text = "\n".join([
        "◆ Fix login  [L1]",
        "  status: idle (2m ago)",
        "  quota 5h: 40%",
        "  end_reason: clear",
        "  review local/x: accepted round 2 (2026-12-11T10:00:00Z)",
        "  PR #3: open Fix login https://example.test/3",
        "  [!] question: 'ready: now?' since 10:00 (OPEN)",
        "  no linked sessions",
        "",
        "  session claude-a  (lead, open)",
        "    resume: claude --resume a",
    ])
    assert table_rows(text) == [
        {"text": "◆ Fix login  [L1]"},
        {"label": "status", "value": "idle (2m ago)"},
        {"label": "quota 5h", "value": "40%"},
        {"label": "end_reason", "value": "clear"},
        {"label": "review local/x", "value": "accepted round 2 (2026-12-11T10:00:00Z)"},
        {"text": "PR #3: open Fix login https://example.test/3"},
        {"text": "[!] question: 'ready: now?' since 10:00 (OPEN)"},
        {"text": "no linked sessions"},
        {"text": "session claude-a  (lead, open)"},
        {"label": "resume", "value": "claude --resume a"},
    ]


def test_show_table_prints_the_rows_of_the_text(
    state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    ident = "claude-nobody"
    broken = state_root / "sessions" / f"{ident}.json"
    broken.parent.mkdir(parents=True, exist_ok=True)
    broken.write_text("{", encoding="utf-8")
    assert cli.main(["show", ident, "--table"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0] == {"text": f"session {ident}"}
    assert rows[1]["label"] == "status"
