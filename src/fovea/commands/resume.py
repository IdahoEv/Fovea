"""`fovea resume`: open a session in this terminal, resuming it when nothing shows it."""

from __future__ import annotations

import argparse
import os
import shlex
import sys
from dataclasses import replace

from fovea.adapters import exec as ex
from fovea.adapters.agent import detect
from fovea.adapters.ui import herdr
from fovea.commands import jump_targets, runtime, snapshot
from fovea.lifecycle.review_runners import RUNNER_ENV_MARKER
from fovea.ui import resume


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("resume", help="Open a session here, resuming it in its folder if it has stopped")
    p.add_argument("id", help="<tool>-<native_id> or ws-<id> (its lead), as in fovea list's id column")
    p.add_argument("--host", default="", help="The host: its name, or how its ID starts")
    p.add_argument("--hold", action="store_true", help="Wait for Enter before closing on a refusal or failure")


def _at_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _say(*lines: str) -> None:
    for line in lines:
        if line:
            print(line, file=sys.stderr)


def _by_hand(plan: resume.Plan) -> str:
    return f"run it yourself: {plan.command}" if plan.command else ""


def _unattended() -> bool:
    """An agent's shell is unattended even when it has a terminal."""
    return bool(detect.marked_tools(os.environ) or os.environ.get(RUNNER_ENV_MARKER))


def _ask(prompt: str) -> str:
    """Ctrl-C and Ctrl-D answer nothing."""
    try:
        return input(prompt)
    except (EOFError, KeyboardInterrupt):
        print(file=sys.stderr)
        return ""


def _agent_may_not_answer(plan: resume.Plan) -> None:
    _say(plan.reason, plan.warning, "a person has to confirm this", _by_hand(plan))


def _confirmed(plan: resume.Plan) -> bool:
    if _unattended():
        _agent_may_not_answer(plan)
        return False
    _say(plan.reason, plan.warning)
    if _ask("Resume anyway? [y/N] ").strip().lower() in ("y", "yes"):
        return True
    _say("not resumed", _by_hand(plan))
    return False


def _take_over(plan: resume.Plan, recovery: str = "") -> int:
    recovery = recovery or _by_hand(plan)
    try:
        code = ex.interactive(list(plan.argv), cwd=plan.folder or None)
    except OSError as exc:
        _say(f"resume failed: {exc}", recovery)
        return 1
    if code == 0:
        return 0
    _say(f"resume failed: {shlex.join(plan.argv)} exited with status {code}", recovery)
    return 1


def _on_host(plan: resume.Plan, found: jump_targets.Found) -> int:
    """That host runs its own `fovea resume` in a terminal there, which this one then shows."""
    # The host can't see that an agent is calling from here.
    if plan.confirm and _unattended():
        _agent_may_not_answer(plan)
        return 1
    hosts = jump_targets.configured_hosts(found.machine)
    if not hosts:
        _say(f"resume failed: {found.machine} is not configured", _by_hand(plan))
        return 1
    path = [f"PATH={hosts[0].path}"] if hosts[0].path else []
    env = ["env", *path] if path else []
    argv = [*env, hosts[0].command, "resume", "--hold", "--", found.target.session_id]
    try:
        address = herdr.run_on(found.machine, argv)
    except herdr.HerdrError as exc:
        # `hc run` can time out or answer unreadably after the terminal there has started.
        maybe = f"it may have started on {found.machine}; check there first, or you may open a second copy"
        _say(f"resume failed: {exc}", maybe, _by_hand(plan))
        return 1
    attach = ("hc", "attach", address)
    # The resume has started there, so running the resume command now could open a second copy.
    recovery = f"the session may still be running on {found.machine}; reattach: {shlex.join(attach)}"
    return _take_over(replace(plan, argv=attach, folder=""), recovery)


def _open(found: jump_targets.Found) -> int:
    plan = plan_of(found)
    if plan.kind == resume.REFUSE:
        _say(plan.reason, plan.warning, _by_hand(plan))
        return 1
    if not _at_terminal():
        _say(plan.reason, plan.warning, "resume needs a terminal to take over", _by_hand(plan))
        return 1
    if plan.kind == resume.REMOTE:
        return _on_host(plan, found)
    if plan.kind == resume.CONFIRM and not _confirmed(plan):
        return 1
    return _take_over(plan)


def plan_of(found: jump_targets.Found) -> resume.Plan:
    session = found.session or {}
    return resume.decide(
        found.target,
        argv=snapshot.resume_argv(str(session.get("tool", "")), str(session.get("native_id", ""))),
        cwd=str(session.get("cwd", "")),
        running=found.running,
        ended=session.get("state") == "ended",
        machine=found.machine,
        stale=found.stale,
    )


def handle(args: argparse.Namespace) -> int:
    found = jump_targets.find(args.id, args.host)
    code = runtime.fail(found) if isinstance(found, str) else _open(found)
    if code and args.hold and _at_terminal():
        _ask("Press Enter to close ")
    return code
