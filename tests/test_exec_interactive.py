"""`exec.interactive` with a real child process."""

from __future__ import annotations

import json
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from fovea.adapters import exec as ex

REPORT = """
import json, os, signal, sys
seen = {"cwd": os.getcwd(), "PWD": os.environ.get("PWD"),
        "sigint_ignored": signal.getsignal(signal.SIGINT) == signal.SIG_IGN}
open(sys.argv[1], "w").write(json.dumps(seen))
sys.exit(3)
"""


@pytest.fixture
def sigint_handler() -> Iterator[Any]:
    """A handler of our own, so an inherited ignore in the test runner can't reach the child."""

    def handler(signum: int, frame: object) -> None:
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGINT, handler)
    yield handler
    signal.signal(signal.SIGINT, previous)


def test_interactive_hands_the_child_the_folder_and_keeps_ctrl_c_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sigint_handler: Any
) -> None:
    during_wait: list[Any] = []
    wait = subprocess.Popen.wait

    def recording_wait(self: subprocess.Popen[Any], timeout: float | None = None) -> int:
        during_wait.append(signal.getsignal(signal.SIGINT))
        return wait(self, timeout)

    monkeypatch.setattr(subprocess.Popen, "wait", recording_wait)
    report = tmp_path / "report.json"

    code = ex.interactive([sys.executable, "-c", REPORT, str(report)], cwd=str(tmp_path))

    assert code == 3
    assert json.loads(report.read_text(encoding="utf-8")) == {
        "cwd": str(tmp_path.resolve()),
        "PWD": str(tmp_path),
        "sigint_ignored": False,
    }
    assert during_wait[0] == signal.SIG_IGN
    assert signal.getsignal(signal.SIGINT) is sigint_handler
