"""The shared panel module, run under Node, and its agreement with `fovea panel`'s own grouping."""

from __future__ import annotations

import itertools
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from fovea.ui import panel
from fovea.ui.view import Row

ROOT = Path(__file__).resolve().parents[1]
NOW = "2026-12-16T10:00:00Z"


def node(*args: str, stdin: str = "") -> str:
    found = shutil.which("node")
    if found is None:
        # A CI image without Node would otherwise stop testing the panel without anyone noticing.
        if os.environ.get("CI"):
            pytest.fail("node is not installed")
        pytest.skip("node is not installed")
    done = subprocess.run([found, *args], input=stdin, capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def row(session: str, *, kind: str = "standalone", agent: str = "claude", **extra: Any) -> Row:
    return Row(kind=kind, glyph="●", agent=agent, name=session, tags=(), status="idle", group=3,
               session_id=session, **extra)


def test_the_module_behaves() -> None:
    node("--test", *(str(ROOT / "tests" / "js" / name) for name in ("triage-panel.test.js", "list-mode.test.js", "park.test.js", "resume.test.js")))


def test_it_groups_and_filters_exactly_as_the_command_does() -> None:
    rows = [
        row("b", project="acme/b", host="h1", agent="claude", kind="workstream"),
        row("none", host="h2", agent="", kind="worktree"),
        row("a", project="acme/a", host="h2", agent="codex", kind="standalone"),
        row("b2", project="acme/b", agent="claude", kind="standalone"),
        row("old", project="acme/a", host="h1", stale=True, read_at=NOW),
        row("set-aside", project="acme/b", host="h1", kind="workstream", parked=True),
    ]
    filters = [
        {"group": g, "project": p, "host": h}
        for g, p, h in itertools.product(
            ("", "project", "host", "agent", "kind"), ("", "acme/a", "acme/b", "gone"), ("", "h1", "h2")
        )
    ]
    request = json.dumps({"data": panel.model(rows, NOW), "filters": filters})

    found = json.loads(node(str(ROOT / "tests" / "js" / "sections.js"), stdin=request))

    assert found == [
        panel.model(rows, NOW, group_by=f["group"], project=f["project"], host=f["host"])["sections"] for f in filters
    ]


def test_it_imports_no_ui() -> None:
    for name in ("triage-panel.js", "list-mode.js"):
        assert "import" not in (ROOT / "assets" / "js" / name).read_text(encoding="utf-8")
