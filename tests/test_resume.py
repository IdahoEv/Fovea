"""What `fovea resume` does with a jump target: open a view, resume, ask first, or refuse."""

from __future__ import annotations

import pytest

from fovea.commands import snapshot
from fovea.ui import jump, resume

AGENTS = [
    ("claude", ("claude", "--resume", "n1")),
    ("codex", ("codex", "resume", "n1")),
    ("opencode", ("opencode", "--session", "n1")),
    ("agy", ("agy", "--conversation", "n1")),
]


def decide(
    *, tool: str = "claude", running: str = "not_running", state: str = "open", cwd: str = "/tmp",
    terminal: str = "", job: str = "", machine: str = "", stale: str = "",
) -> resume.Plan:
    session = {"id": f"{tool}-n1", "tool": tool, "native_id": "n1", "cwd": cwd, "state": state}
    join = {"terminal": terminal, "job": job}
    target = jump.resolve(
        session, join, resume=snapshot.resume_command, running=running, machine=machine, stale=stale
    )
    return resume.decide(
        target, argv=snapshot.resume_argv(tool, "n1"), cwd=cwd, running=running, ended=state == "ended",
        machine=machine, stale=stale,
    )


@pytest.mark.parametrize(("tool", "argv"), AGENTS)
def test_a_stopped_session_of_each_agent_resumes_in_its_folder(tool: str, argv: tuple[str, ...]) -> None:
    found = decide(tool=tool, state="ended", running="unknown")

    kind = resume.VIEW if tool == "opencode" else resume.RUN
    assert (found.kind, found.argv, found.folder) == (kind, argv, "/tmp")


def test_a_live_terminal_is_attached() -> None:
    assert decide(terminal="t1", running="running").argv == ("hc", "attach", "t1")


def test_a_background_job_is_attached_to_not_resumed() -> None:
    assert decide(job="j1", running="running").argv == ("claude", "attach", "j1")


def test_a_running_session_is_refused_with_the_command() -> None:
    found = decide(running="running")

    assert found.kind == resume.REFUSE and "second copy" in found.warning
    assert found.command == "cd /tmp && claude --resume n1"


def test_an_unknown_state_needs_confirmation() -> None:
    found = decide(running="unknown")

    assert (found.kind, found.argv) == (resume.CONFIRM, ("claude", "--resume", "n1"))


@pytest.mark.parametrize("machine", ["", "tower"])
def test_a_removed_session_is_refused_with_no_command_that_would_recreate_it(machine: str) -> None:
    found = decide(tool="opencode", running="removed", machine=machine)

    assert (found.kind, found.command, found.warning) == (resume.REFUSE, "", "")


def test_another_hosts_session_is_resumed_there() -> None:
    assert decide(machine="tower").kind == resume.REMOTE


def test_another_hosts_running_session_is_refused() -> None:
    assert decide(machine="tower", running="running").kind == resume.REFUSE


@pytest.mark.parametrize(
    ("running", "state", "confirm"),
    [("unknown", "open", True), ("unknown", "ended", False), ("not_running", "open", False)],
)
def test_another_hosts_session_needs_confirmation_only_when_it_would_locally(
    running: str, state: str, confirm: bool
) -> None:
    assert decide(machine="tower", running=running, state=state).confirm is confirm


def test_another_hosts_viewable_session_is_opened_there() -> None:
    found = decide(machine="tower", job="j1", running="running")

    assert (found.kind, found.confirm) == (resume.REMOTE, False)


def test_a_stale_report_runs_nothing() -> None:
    found = decide(machine="tower", stale="tower's report is stale")

    assert (found.kind, found.argv, found.reason) == (resume.REFUSE, (), "tower's report is stale")


def test_a_missing_folder_is_refused() -> None:
    assert decide(cwd="/nowhere/at/all").kind == resume.REFUSE
