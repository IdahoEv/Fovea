"""Record-to-terminal join: captured identity, then labels, then unique same-host process evidence."""

from __future__ import annotations

from typing import Any

import pytest

from fovea.contracts import TerminalFacts
from fovea.ui import join

CORE = "007cdf9dc2f91ae1ac551c34cf5d54d8"
BEFORE, CAPTURED, AFTER = "2026-12-16T10:00:00Z", "2026-12-16T10:05:00Z", "2026-12-16T10:10:00Z"


def session(native: str, tool: str = "claude", **extra: Any) -> dict[str, Any]:
    return {"id": f"{tool}-{native}", "tool": tool, "native_id": native, "state": "open",
            "cwd": "/w/repo", "started_at": CAPTURED, **extra}


def captured(terminal: str, core: str = CORE) -> dict[str, Any]:
    return {"herdr": {"terminal": terminal, "core_id": core, "captured_at": CAPTURED}}


def term(address: str, tool: str = "claude", pid: int = 100, **extra: Any) -> TerminalFacts:
    return TerminalFacts(terminal=address, tool=tool, pid=pid, argv=(tool,), started_at=BEFORE, **extra)


def run(sessions: list[dict[str, Any]], terminals: list[TerminalFacts], *, running: dict[str, str] | None = None,
        evidence: dict[str, join.Evidence] | None = None) -> dict[str, join.Join]:
    found = join.join(sessions, running or {}, terminals, core_id=CORE, evidence=evidence or {})
    return {j.session_id: j for j in found}


def test_captured_identity_joins_and_keeps_same_cwd_sessions_distinct() -> None:
    found = run([session("a", **captured("t1")), session("b", **captured("t2"))],
                [term("t1", pid=1), term("t2", pid=2)])

    assert (found["claude-a"].terminal, found["claude-b"].terminal) == ("t1", "t2")
    assert found["claude-a"].via == "captured"


def test_cwd_alone_never_joins() -> None:
    assert run([session("a")], [term("t1")]) == {}


def test_a_terminal_id_from_another_core_is_ignored() -> None:
    assert run([session("a", **captured("t1", core="other"))], [term("t1")]) == {}


def test_a_reused_terminal_does_not_keep_the_old_session() -> None:
    later = TerminalFacts(terminal="t1", tool="claude", pid=9, argv=("claude",), started_at=AFTER)

    assert run([session("a", **captured("t1"))], [later]) == {}


def test_a_captured_identity_on_a_terminal_running_something_else_is_ignored() -> None:
    assert run([session("a", **captured("t1"))], [term("t1", tool="")]) == {}


def test_a_captured_identity_whose_process_is_elsewhere_is_ignored() -> None:
    found = run([session("a", **captured("t1"))], [term("t1", pid=1)],
                evidence={"claude-a": join.Evidence(pids=frozenset({2}))})

    assert found == {}


def test_two_sessions_claiming_one_terminal_are_both_ambiguous() -> None:
    found = run([session("a", "opencode", **captured("t1")), session("b", "opencode", **captured("t1"))],
                [term("t1", "opencode")])

    assert [(j.terminal, bool(j.ambiguous)) for j in found.values()] == [("", True), ("", True)]


def test_ended_and_stopped_sessions_never_join() -> None:
    sessions = [session("a", state="ended", **captured("t1")), session("b", **captured("t2"))]

    assert run(sessions, [term("t1"), term("t2")], running={"claude-b": "not_running"}) == {}


def test_a_background_worker_ignores_its_inherited_id_and_joins_by_attach_job_id() -> None:
    attach = TerminalFacts(terminal="t2", tool="claude", pid=5, argv=("claude", "attach", "j7"), started_at=BEFORE)

    found = run([session("a", **captured("t1"))], [term("t1", pid=4), attach],
                evidence={"claude-a": join.Evidence(pids=frozenset({4}), job_id="j7", background=True)})

    assert (found["claude-a"].terminal, found["claude-a"].via) == ("t2", "process")


def test_two_attach_clients_for_one_job_give_the_newest_to_focus() -> None:
    terminals = [TerminalFacts(terminal=a, tool="claude", pid=p, argv=("claude", "attach", "j7"))
                 for a, p in (("t1", 1), ("t2", 2))]

    found = run([session("a")], terminals, evidence={"claude-a": join.Evidence(job_id="j7", background=True)})

    assert found["claude-a"].terminal == "t2" and not found["claude-a"].ambiguous


def test_a_forked_job_is_found_in_the_terminal_of_the_session_it_came_from() -> None:
    found = run([session("b")], [term("t1", pid=7)],
                evidence={"claude-b": join.Evidence(background=True, job_id="j7", viewers=frozenset({7}))})

    assert found["claude-b"].terminal == "t1"


def test_a_lock_holder_pid_joins_codex_and_agy() -> None:
    found = run([session("a", "codex"), session("b", "agy")], [term("t1", "codex", 1), term("t2", "agy", 2)],
                evidence={"codex-a": join.Evidence(pids=frozenset({1})), "agy-b": join.Evidence(pids=frozenset({2}))})

    assert (found["codex-a"].terminal, found["agy-b"].terminal) == ("t1", "t2")


def test_a_shared_codex_daemon_session_ignores_captured_identity() -> None:
    found = run([session("a", "codex", **captured("t1"))], [term("t1", "codex")],
                evidence={"codex-a": join.Evidence(shared=True)})

    assert found == {}


def test_a_validated_session_label_joins_and_a_stale_one_does_not() -> None:
    labelled = term("t1", pid=7, labels={"fovea_session": "claude-a", "fovea_pid": "7"})
    stale = term("t2", pid=8, labels={"fovea_session": "claude-b", "fovea_pid": "3"})

    found = run([session("a"), session("b")], [labelled, stale])

    assert list(found) == ["claude-a"] and found["claude-a"].via == "label"


def test_a_launch_label_holds_only_for_the_process_that_preceded_the_session() -> None:
    fresh = term("t1", labels={"fovea_launch": "L1"})
    reused = TerminalFacts(terminal="t2", tool="claude", pid=2, argv=("claude",), started_at=AFTER,
                           labels={"fovea_launch": "L2"})

    found = run([session("a", launch_id="L1"), session("b", launch_id="L2")], [fresh, reused])

    assert list(found) == ["claude-a"]


def test_an_opencode_child_record_on_one_terminal_joins_and_on_two_is_rejected() -> None:
    one = term("t1", "opencode", children={"a": ("working", CAPTURED)})
    both = [term(a, "opencode", children={"b": ("working", CAPTURED)}) for a in ("t2", "t3")]

    found = run([session("a", "opencode"), session("b", "opencode")], [one, *both])

    assert found["opencode-a"].terminal == "t1" and found["opencode-a"].status == "working"
    assert found["opencode-b"].terminal == "" and found["opencode-b"].ambiguous


def test_herdr_status_maps_to_activity() -> None:
    for reported, expected in (("working", "working"), ("blocked", "waiting"), ("done", "idle"),
                               ("idle", "idle"), ("error", "")):
        found = run([session("a", **captured("t1"))], [term("t1", status=reported, status_at=AFTER)])

        assert found["claude-a"].status == expected


def test_a_verified_join_makes_liveness_known_and_herdr_status_wins() -> None:
    sessions = [session("a", "opencode", activity={"value": "idle", "updated_at": BEFORE}),
                session("b", "opencode")]
    joins = [{"session_id": "opencode-a", "terminal": "t1", "status": "working", "status_at": AFTER},
             {"session_id": "opencode-b", "ambiguous": "several terminals"}]

    merged, running = join.apply(sessions, {"opencode-a": "unknown", "opencode-b": "unknown"}, joins)

    assert merged[0]["activity"] == {"value": "working", "updated_at": AFTER}
    assert running == {"opencode-a": "running", "opencode-b": "unknown"}


def test_the_newest_capture_of_a_terminal_supersedes_older_ones() -> None:
    newer = {"herdr": {"terminal": "t1", "core_id": CORE, "captured_at": AFTER}}

    found = run([session("a", "opencode", **captured("t1")), session("b", "opencode", **newer)],
                [term("t1", "opencode")])

    assert list(found) == ["opencode-b"] and found["opencode-b"].terminal == "t1"


@pytest.mark.parametrize("claim", [captured("t1"), {}])
def test_a_terminal_that_moved_to_another_session_drops_the_old_claim(claim: dict[str, Any]) -> None:
    terminal = term("t1", "opencode", pid=7, labels={"fovea_session": "opencode-a", "fovea_pid": "7"},
                    children={"b": ("working", CAPTURED)})

    found = run([session("a", "opencode", **claim), session("b", "opencode")], [terminal])

    assert list(found) == ["opencode-b"] and found["opencode-b"].terminal == "t1"


def opened(native: str, **extra: Any) -> TerminalFacts:
    return TerminalFacts(terminal="t1", tool="opencode", pid=7, argv=("opencode", "--session", native),
                         started_at=BEFORE, **extra)


def test_the_tab_opened_for_an_opencode_session_joins_it_by_its_arguments() -> None:
    found = run([session("a", "opencode"), session("b", "opencode")], [opened("a")])

    assert list(found) == ["opencode-a"] and found["opencode-a"].terminal == "t1"


def test_opencode_arguments_stop_counting_once_the_terminal_moved_to_another_session() -> None:
    found = run([session("a", "opencode"), session("b", "opencode")],
                [opened("a", children={"b": ("working", CAPTURED)})])

    assert list(found) == ["opencode-b"] and found["opencode-b"].terminal == "t1"


def test_an_attach_client_beside_a_separate_copy_of_the_conversation_stays_ambiguous() -> None:
    copy = TerminalFacts(terminal="t1", tool="claude", pid=1, argv=("claude", "--resume", "a"), started_at=BEFORE)
    attach = TerminalFacts(terminal="t2", tool="claude", pid=2, argv=("claude", "attach", "j7"), started_at=BEFORE)

    found = run([session("a")], [copy, attach], evidence={"claude-a": join.Evidence(pids=frozenset({1}), job_id="j7")})

    assert found["claude-a"].terminal == "" and found["claude-a"].ambiguous


THREAD, OTHER = "01a2d38e-d2cf-71c2-b564-e76a09b7629e", "01a2d398-a00b-7dc0-9bea-d61e93a1f643"


def titled(address: str, thread: str, **extra: Any) -> TerminalFacts:
    # Codex cuts a long title item to 29 characters and an ellipsis.
    return term(address, "codex", title=f"{thread[:29]}... | repo", **extra)


def test_a_shared_codex_session_joins_by_the_thread_id_in_its_title() -> None:
    found = run([session(THREAD, "codex")], [titled("t1", THREAD), titled("t2", OTHER, pid=2)],
                evidence={f"codex-{THREAD}": join.Evidence(shared=True)})

    assert (found[f"codex-{THREAD}"].terminal, found[f"codex-{THREAD}"].via) == ("t1", "process")


@pytest.mark.parametrize("title", [THREAD, f"⠋ repo | {THREAD}"])
def test_a_whole_thread_id_anywhere_in_the_title_counts(title: str) -> None:
    found = run([session(THREAD, "codex")], [term("t1", "codex", title=title)])

    assert found[f"codex-{THREAD}"].terminal == "t1"


@pytest.mark.parametrize("title", [THREAD[:29], f"{THREAD[:13]}... | repo", "repo"])
def test_a_title_without_enough_of_a_thread_id_joins_nothing(title: str) -> None:
    assert run([session(THREAD, "codex")], [term("t1", "codex", title=title)]) == {}


def test_a_title_naming_another_thread_overrides_earlier_claims() -> None:
    resumed = TerminalFacts(terminal="t1", tool="codex", pid=100, argv=("codex", "resume", THREAD),
                            started_at=BEFORE, title=f"{OTHER[:29]}... | repo")

    assert run([session(THREAD, "codex", **captured("t1"))], [resumed],
               evidence={f"codex-{THREAD}": join.Evidence(pids=frozenset({100}))}) == {}


def test_another_agents_title_is_not_read_as_a_thread_id() -> None:
    assert run([session(THREAD, "claude")], [term("t1", title=THREAD)]) == {}
