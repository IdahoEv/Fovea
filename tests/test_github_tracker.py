"""Marking a GitHub issue in progress: a label or a comment is enough."""

from __future__ import annotations

import subprocess
from typing import Any

import pytest

from fovea.adapters import exec as ex
from fovea.adapters.tracker import TrackerError, github


def runner(failing: set[str], error: Exception | None = None) -> github.Runner:
    def run(args: list[str], **_: Any) -> ex.CommandResult:
        action = args[2]
        if action in failing:
            if error:
                raise error
            return ex.CommandResult(1, "", f"{action} refused")
        return ex.CommandResult(0, "", "")

    return run


@pytest.mark.parametrize("failing", [set(), {"edit"}, {"comment"}])
def test_one_successful_write_is_enough(failing: set[str]) -> None:
    github.mark_in_progress("acme/widget", "7", "gh-7", run=runner(failing))


@pytest.mark.parametrize("error", [None, subprocess.TimeoutExpired("gh", 60), FileNotFoundError("gh")])
def test_both_writes_failing_is_a_tracker_error(error: Exception | None) -> None:
    with pytest.raises(TrackerError):
        github.mark_in_progress("acme/widget", "7", "gh-7", run=runner({"edit", "comment"}, error))
