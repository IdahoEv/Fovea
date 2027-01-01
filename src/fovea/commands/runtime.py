"""Composition shared by commands: lifecycle env, per-agent probes, and calling-session resolution."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Iterable, Sequence
from functools import partial
from pathlib import Path
from typing import Any, Protocol

from fovea.adapters.agent import agy, claude, codex, detect, opencode
from fovea.adapters.telemetry.jsonl import JsonlSink
from fovea.adapters.worktree import git
from fovea.commands.agent_locks import AgentLocks
from fovea.commands.settings_resolver import SettingsResolver
from fovea.contracts import StopResult
from fovea.lifecycle import projects
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv, build_env
from fovea.record import paths, query
from fovea.settings.layers import SettingsContext

Record = dict[str, Any]


class SessionArgs(Protocol):
    @property
    def dir(self) -> str: ...
    @property
    def session(self) -> str: ...
    @property
    def tool(self) -> str: ...


KNOWN_TOOLS = ("claude", "opencode", "codex", "agy")
BaseRefError = git.BaseRefError
NoMainCheckoutError = git.NoMainCheckoutError


def lifecycle_env(cwd: str | Path) -> LifecycleEnv:
    return build_env(cwd, sink_factory=lambda tdir, log_dir: JsonlSink(Path(tdir), log_dir))


def register_project_here(target: str | Path | None = None) -> None:
    env = LifecycleEnv()
    try:
        projects.register_quietly(os.getcwd(), env)
    except OSError:
        pass
    if target is not None:
        projects.register_quietly(Path(target).resolve(), env)


def settings_for(
    cwd: str | Path,
    *,
    calling_tool: str = "",
    repo_slug: str = "",
    base_config_path: str | None = None,
    xdg_config_home: str | Path | None = None,
    worktree: Path | None = None,
    base_ref: str = "",
) -> SettingsContext:
    """One folder's settings. A command that needs several shares a `SettingsResolver`."""
    resolver = SettingsResolver(
        calling_tool=calling_tool, repo_slug=repo_slug, xdg_config_home=xdg_config_home, base_ref=base_ref,
        base_config_path=base_config_path,
    )
    return resolver.settings_for(cwd, worktree=worktree)


class ClaudeProbe:
    tool = "claude"
    unknown_may_be_live = True
    can_schedule_shutdown = True

    def __init__(self) -> None:
        self._background: set[str] | None = None
        self._fetched = False

    def _background_ids(self, run: Any) -> set[str] | None:
        # One `claude agents --json` per command, however many sessions are checked.
        if not self._fetched:
            self._background = claude.background_session_ids(run)
            self._fetched = True
        return self._background

    def env_native_id(self) -> str:
        return claude.env_native_id()

    def headless_run(self) -> bool:
        return claude.headless_run()

    def listed_native_ids(self, cwd: str) -> list[str] | None:
        return None

    def worktree_native_ids(self, worktree: Path) -> list[str] | None:
        return claude.worktree_native_ids(partial(paths.in_worktree, worktree=worktree))

    def hidden_native_ids(self) -> set[str]:
        files = claude.process_files()
        return claude.spare_native_ids(files) | set(claude.parked_sessions(files))

    def running_state(self, record: Record, caller_native_id: str = "") -> str:
        if caller_native_id and record.get("native_id") == caller_native_id:
            return session_lc.RUNNING
        proc = record.get("process") if isinstance(record.get("process"), dict) else {}
        assert isinstance(proc, dict)
        return claude.running_state(
            str(record.get("native_id", "")),
            pid=proc.get("pid"),
            process_started_at=str(proc.get("started_at", "")),
            background=self._background_ids,
        )

    def stop_session(self, record: Record) -> StopResult:
        proc = record.get("process") if isinstance(record.get("process"), dict) else {}
        assert isinstance(proc, dict)
        raw_pid = proc.get("pid")
        pid = raw_pid if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) else None
        return claude.stop_session(
            str(record.get("native_id", "")),
            pid=pid,
            process_started_at=str(proc.get("started_at", "")),
        )

    def schedule_shutdown(
        self, record: Record, then: list[str] | None = None, cwd: str | Path | None = None
    ) -> StopResult:
        return claude.schedule_shutdown(str(record.get("native_id", "")), then=then, cwd=cwd)


class OpenCodeProbe:
    tool = "opencode"
    unknown_may_be_live = True
    can_schedule_shutdown = False

    def __init__(self, expected: Iterable[Record] = ()) -> None:
        """`expected` are the sessions the command will check, so the first lookup by ID can start them all."""
        self._expected = [r for r in expected if r.get("tool") == self.tool]
        self._lists: dict[str, frozenset[str] | None] = {}
        self._found: dict[str, bool | None] = {}

    def _listed(self, cwd: str) -> frozenset[str] | None:
        worktree = paths.find_worktree_root(cwd)
        gitdir = paths.git_dir(worktree) if worktree is not None else None
        project = str(paths.common_dir(gitdir)) if gitdir is not None else cwd
        if project not in self._lists:
            self._lists[project] = opencode.project_native_ids(cwd)
        return self._lists[project]

    def _exists(self, native_id: str) -> bool | None:
        if native_id not in self._found:
            wanted = {native_id}
            for record in self._expected:
                native, cwd = str(record.get("native_id", "")), str(record.get("cwd", ""))
                if native and cwd and opencode.unlisted(native, cwd, self._listed):
                    wanted.add(native)
            self._found.update(opencode.sessions_exist(sorted(wanted - self._found.keys())))
        return self._found[native_id]

    def env_native_id(self) -> str:
        return opencode.env_native_id()

    # `opencode run` reports no env marker, so a headless caller cannot be told apart here.
    def headless_run(self) -> bool:
        return False

    def parent_native_id(self, native_id: str) -> str | None:
        return opencode.parent_native_id(native_id)

    def listed_native_ids(self, cwd: str) -> list[str] | None:
        return opencode.listed_native_ids(cwd)

    def worktree_native_ids(self, worktree: Path) -> list[str] | None:
        return opencode.worktree_native_ids(worktree, partial(paths.in_worktree, worktree=worktree))

    def hidden_native_ids(self) -> set[str]:
        return set()

    def running_state(self, record: Record, caller_native_id: str = "") -> str:
        return opencode.running_state(
            str(record.get("native_id", "")),
            str(record.get("cwd", "")),
            caller_native_id=caller_native_id,
            listed=self._listed,
            exists=self._exists,
        )

    def stop_session(self, record: Record) -> StopResult:
        return opencode.stop_session(str(record.get("native_id", "")))

    def schedule_shutdown(
        self, record: Record, then: list[str] | None = None, cwd: str | Path | None = None
    ) -> StopResult:
        return opencode.schedule_shutdown(str(record.get("native_id", "")))


class CodexProbe:
    tool = "codex"
    # A live thread holds its writer lock, so one with no lock file is a past thread.
    unknown_may_be_live = False
    can_schedule_shutdown = False

    def __init__(self, locks: AgentLocks | None = None) -> None:
        self._locks = locks or AgentLocks()

    def env_native_id(self) -> str:
        return codex.env_native_id()

    # `codex exec` reports the same env as an interactive start (verified on codex-cli 0.172.0).
    def headless_run(self) -> bool:
        return False

    def listed_native_ids(self, cwd: str) -> list[str] | None:
        # Codex keeps every past thread; guessing the caller from a directory's history would mislink.
        return None

    def worktree_native_ids(self, worktree: Path) -> list[str] | None:
        return codex.worktree_native_ids(partial(paths.in_worktree, worktree=worktree), codex.config_dir())

    def hidden_native_ids(self) -> set[str]:
        return set()

    def running_state(self, record: Record, caller_native_id: str = "") -> str:
        native = str(record.get("native_id", ""))
        if caller_native_id and native == caller_native_id:
            return session_lc.RUNNING
        return self._locks.codex().get(native, codex.Liveness(codex.UNKNOWN)).state

    def stop_session(self, record: Record) -> StopResult:
        return codex.stop_session(str(record.get("native_id", "")))

    def schedule_shutdown(
        self, record: Record, then: list[str] | None = None, cwd: str | Path | None = None
    ) -> StopResult:
        return StopResult(stopped=False, detail="unsupported")


class AgyProbe:
    tool = "agy"
    unknown_may_be_live = True
    can_schedule_shutdown = False

    def __init__(self) -> None:
        self._summaries: dict[str, agy.Summary] | None = None
        self._fetched = False

    def _rows(self) -> dict[str, agy.Summary] | None:
        # One read of the summaries DB per command, however many sessions are checked.
        if not self._fetched:
            self._summaries = agy.read_summaries()
            self._fetched = True
        return self._summaries

    def env_native_id(self) -> str:
        return agy.env_native_id()

    # agy's print mode shows in the payload, not the environment; a CLI caller here is interactive.
    def headless_run(self) -> bool:
        return False

    def listed_native_ids(self, cwd: str) -> list[str] | None:
        return agy.listed_native_ids(cwd)

    def worktree_native_ids(self, worktree: Path) -> list[str] | None:
        return agy.worktree_native_ids(partial(paths.in_worktree, worktree=worktree))

    def hidden_native_ids(self) -> set[str]:
        return set()

    def running_state(self, record: Record, caller_native_id: str = "") -> str:
        native = str(record.get("native_id", ""))
        if caller_native_id and native == caller_native_id:
            return session_lc.RUNNING
        return agy.running_state(native, summaries=self._rows())

    def stop_session(self, record: Record) -> StopResult:
        return agy.stop_session(str(record.get("native_id", "")))

    def schedule_shutdown(
        self, record: Record, then: list[str] | None = None, cwd: str | Path | None = None
    ) -> StopResult:
        return StopResult(stopped=False, detail="unsupported")


Probe = ClaudeProbe | OpenCodeProbe | CodexProbe | AgyProbe
PROBES: dict[str, type[Probe]] = {
    "claude": ClaudeProbe,
    "opencode": OpenCodeProbe,
    "codex": CodexProbe,
    "agy": AgyProbe,
}


def probe_for(tool: str, locks: AgentLocks | None = None, expected: Iterable[Record] = ()) -> Probe | None:
    if tool == CodexProbe.tool:
        return CodexProbe(locks)
    if tool == OpenCodeProbe.tool:
        return OpenCodeProbe(expected)
    cls = PROBES.get(tool)
    return cls() if cls is not None else None


def env_caller_session_id() -> str:
    tool = detect.calling_tool(os.environ)
    probe = probe_for(tool)
    native = probe.env_native_id() if probe is not None else ""
    return session_lc.session_id_of(tool, native) if native else ""


def running_check(
    caller_session_id: str = "", locks: AgentLocks | None = None, expected: Sequence[Record] = ()
) -> session_lc.RunningCheck:
    """`locks` is shared by a command that also joins terminals, so both ask for lock holders once.
    `expected` are the sessions it will check, which lets slow checks run together."""
    caller_native = caller_session_id.partition("-")[2]
    probes: dict[str, Probe | None] = {}

    def check(record: Record) -> str:
        tool = str(record.get("tool", ""))
        if tool not in probes:
            probes[tool] = probe_for(tool, locks, [r for r in expected if r.get("id") != caller_session_id])
        probe = probes[tool]
        if probe is None:
            return session_lc.UNKNOWN
        is_caller = caller_session_id and record.get("id") == caller_session_id
        return probe.running_state(record, caller_native if is_caller else "")

    return check


def add_session_args(
    parser: argparse.ArgumentParser, session_help: str = "Calling session ID (<tool>-<native_id>)",
) -> None:
    parser.add_argument("--session", default="", help=session_help)
    parser.add_argument("--tool", default="", choices=["", *KNOWN_TOOLS], help="Calling agent tool")
    parser.add_argument("--dir", default=".", help="Working directory (default: current)")


def calling_tool(args: SessionArgs) -> str:
    if args.session:
        return str(args.session).partition("-")[0]
    return str(args.tool or detect.calling_tool(os.environ))


def session_tool_conflict(args: SessionArgs) -> str:
    """Why `--session` and `--tool` can't both be meant, or "" when they agree."""
    prefix = str(args.session).partition("-")[0]
    if not args.session or not args.tool or prefix == args.tool:
        return ""
    return (
        f"--session {args.session} is a {prefix} session but --tool is {args.tool}; "
        "--session names the calling (new) session, not the lead being replaced"
    )


def process_of(tool: str, native: str, locks: AgentLocks | None) -> tuple[int, str] | None:
    if not native:
        return None
    if tool == "claude":
        return claude.process_for_session(native)
    if tool != "codex":
        return None
    live = (locks or AgentLocks()).codex().get(native)
    return (live.pid, claude.process_start(live.pid)) if live and live.pid else None


def no_probe() -> session_lc.CallingSessionError:
    return session_lc.CallingSessionError(
        "cannot tell which agent is calling; pass --tool claude|opencode|codex|agy, "
        "or --session <tool>-<native_id> naming the calling session"
    )


def calling_native_id(args: SessionArgs) -> str:
    """The calling session's native ID from `--session` or its environment; "" when neither names it."""
    if args.session:
        return str(args.session).partition("-")[2]
    probe = probe_for(calling_tool(args))
    return probe.env_native_id() if probe is not None else ""


def resolve_session(
    args: SessionArgs, env: LifecycleEnv, locks: AgentLocks | None = None
) -> session_lc.Resolution:
    if conflict := session_tool_conflict(args):
        raise session_lc.CallingSessionError(conflict)
    tool = calling_tool(args)
    probe = probe_for(tool)
    if probe is None:
        raise no_probe()
    cwd = str(Path(args.dir).resolve())
    process = process_of(tool, calling_native_id(args), locks)
    resolution = session_lc.resolve_calling(
        cwd=cwd, probe=probe, env=env, explicit_id=str(args.session or ""), process=process
    )
    _capture_terminal(resolution.record, probe, process, env)
    return resolution


def _capture_terminal(record: Record, probe: Probe, process: tuple[int, str] | None, env: LifecycleEnv) -> None:
    """Only the session named by this environment may claim its terminal: `--session` can name another."""
    native = str(record.get("native_id", ""))
    if probe.env_native_id() != native or record.get("parent_id"):
        return
    identity = detect.own_terminal(probe.tool, native, process is not None, os.environ)
    if identity:
        session_lc.capture_terminal(str(record["id"]), *identity, env=env)


def worktree_of(directory: str | Path) -> Path | None:
    return paths.find_worktree_root(directory)


def worktree_for_workstream(workstream_id: str) -> Path | None:
    entry = query.read_index(workstream_id)
    return Path(entry["path"]) if entry and isinstance(entry.get("path"), str) else None


def telemetry_log_dir(values: dict[str, Any]) -> Path:
    custom = values.get("telemetry.log_path")
    return Path(os.path.expanduser(str(custom))) if custom else paths.telemetry_log_dir()


def fail(message: str, code: int = 1) -> int:
    print(f"error: {message}", file=sys.stderr)
    return code
