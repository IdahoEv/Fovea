"""Composition shared by commands: lifecycle env, per-agent probes, and calling-session resolution."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Protocol

from fovea.adapters.agent import agy, claude, codex, detect, opencode
from fovea.adapters.telemetry.jsonl import JsonlSink
from fovea.adapters.worktree import git
from fovea.contracts import StopResult
from fovea.lifecycle import projects
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv, build_env
from fovea.lifecycle.context import settings_for as _hook_settings_for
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
    wt = worktree if worktree is not None else paths.find_worktree_root(cwd)
    gitdir = paths.git_dir(wt) if wt is not None else None
    base_yaml: str | None = None
    base_file = ".fovea/config.yaml (base branch)"
    if base_config_path:
        bp = Path(base_config_path)
        if not bp.is_file():
            raise FileNotFoundError(f"--base-config file not found: {bp}")
        base_yaml = bp.read_text(encoding="utf-8")
        base_file = f"{bp} (base branch)"
    elif wt is not None and gitdir is not None and (paths.common_dir(gitdir) / "objects").is_dir():
        ref = base_ref or git.base_ref(wt)
        base_yaml = git.show_file(wt, ref, ".fovea/config.yaml")
        base_file = f"{ref}:.fovea/config.yaml (base branch)"
    return _hook_settings_for(
        cwd,
        calling_tool=calling_tool,
        repo_slug=repo_slug,
        base_repo_yaml=base_yaml,
        base_repo_file=base_file,
        xdg_config_home=xdg_config_home,
        worktree=wt,
    )


class ClaudeProbe:
    tool = "claude"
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

    def listed_native_ids(self, cwd: str) -> list[str] | None:
        return None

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
    can_schedule_shutdown = False

    def __init__(self) -> None:
        self._lists: dict[str, list[str] | None] = {}

    def _listed(self, cwd: str) -> list[str] | None:
        if cwd not in self._lists:
            self._lists[cwd] = opencode.listed_native_ids(cwd)
        return self._lists[cwd]

    def env_native_id(self) -> str:
        return opencode.env_native_id()

    def parent_native_id(self, native_id: str) -> str | None:
        return opencode.parent_native_id(native_id)

    def listed_native_ids(self, cwd: str) -> list[str] | None:
        return opencode.listed_native_ids(cwd)

    def running_state(self, record: Record, caller_native_id: str = "") -> str:
        return opencode.running_state(
            str(record.get("native_id", "")),
            str(record.get("cwd", "")),
            caller_native_id=caller_native_id,
            listed=self._listed,
        )

    def stop_session(self, record: Record) -> StopResult:
        return opencode.stop_session(str(record.get("native_id", "")))

    def schedule_shutdown(
        self, record: Record, then: list[str] | None = None, cwd: str | Path | None = None
    ) -> StopResult:
        return opencode.schedule_shutdown(str(record.get("native_id", "")))


class CodexProbe:
    tool = "codex"
    can_schedule_shutdown = False

    def __init__(self) -> None:
        self._states: dict[str, codex.Liveness] | None = None

    def env_native_id(self) -> str:
        return codex.env_native_id()

    def listed_native_ids(self, cwd: str) -> list[str] | None:
        # Codex keeps every past thread; guessing the caller from a directory's history would mislink.
        return None

    def running_state(self, record: Record, caller_native_id: str = "") -> str:
        native = str(record.get("native_id", ""))
        if caller_native_id and native == caller_native_id:
            return session_lc.RUNNING
        if self._states is None:
            self._states = codex.liveness_map(codex.config_dir())
        return self._states.get(native, codex.Liveness(codex.UNKNOWN)).state

    def stop_session(self, record: Record) -> StopResult:
        return codex.stop_session(str(record.get("native_id", "")))

    def schedule_shutdown(
        self, record: Record, then: list[str] | None = None, cwd: str | Path | None = None
    ) -> StopResult:
        return StopResult(stopped=False, detail="unsupported")


class AgyProbe:
    tool = "agy"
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

    def listed_native_ids(self, cwd: str) -> list[str] | None:
        return agy.listed_native_ids(cwd)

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


def probe_for(tool: str) -> Probe | None:
    cls = PROBES.get(tool)
    return cls() if cls is not None else None


def env_caller_session_id() -> str:
    tool = detect.calling_tool(os.environ)
    probe = probe_for(tool)
    native = probe.env_native_id() if probe is not None else ""
    return session_lc.session_id_of(tool, native) if native else ""


def running_check(caller_session_id: str = "") -> session_lc.RunningCheck:
    caller_native = caller_session_id.partition("-")[2]
    probes: dict[str, Probe | None] = {}

    def check(record: Record) -> str:
        tool = str(record.get("tool", ""))
        if tool not in probes:
            probes[tool] = probe_for(tool)
        probe = probes[tool]
        if probe is None:
            return session_lc.UNKNOWN
        is_caller = caller_session_id and record.get("id") == caller_session_id
        return probe.running_state(record, caller_native if is_caller else "")

    return check


def add_session_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--session", default="", help="Calling session ID (<tool>-<native_id>)")
    parser.add_argument("--tool", default="", choices=["", *KNOWN_TOOLS], help="Calling agent tool")
    parser.add_argument("--dir", default=".", help="Working directory (default: current)")


def calling_tool(args: SessionArgs) -> str:
    if args.session:
        return str(args.session).partition("-")[0]
    return str(args.tool or detect.calling_tool(os.environ))


def resolve_session(args: SessionArgs, env: LifecycleEnv) -> session_lc.Resolution:
    tool = calling_tool(args)
    probe = probe_for(tool)
    if probe is None:
        raise session_lc.CallingSessionError(
            "cannot tell which agent is calling; pass --session <tool>-<native_id> or --tool claude|opencode|codex|agy"
        )
    cwd = str(Path(args.dir).resolve())
    process: tuple[int, str] | None = None
    if tool == "claude":
        native = str(args.session).partition("-")[2] if args.session else claude.env_native_id()
        process = claude.process_for_session(native) if native else None
    elif tool == "codex":
        native = str(args.session).partition("-")[2] if args.session else codex.env_native_id()
        live = codex.liveness(native, codex.config_dir()) if native else None
        started = claude.process_start(live.pid) if live and live.pid else ""
        process = (live.pid, started) if live and live.pid else None
    resolution = session_lc.resolve_calling(
        cwd=cwd, probe=probe, env=env, explicit_id=str(args.session or ""), process=process
    )
    _capture_terminal(resolution.record, probe, process, env)
    return resolution


def _capture_terminal(record: Record, probe: Probe, process: tuple[int, str] | None, env: LifecycleEnv) -> None:
    """Only the session named by this environment may claim its terminal: `--session` can name another."""
    native = str(record.get("native_id", ""))
    if probe.env_native_id() != native:
        return
    identity = detect.own_terminal(probe.tool, native, process is not None, os.environ)
    if identity:
        session_lc.capture_terminal(str(record["id"]), *identity, env=env)


def worktree_of(directory: str | Path) -> Path | None:
    return paths.find_worktree_root(directory)


def worktree_for_workstream(workstream_id: str) -> Path | None:
    entry = query.read_index(workstream_id)
    return Path(entry["path"]) if entry and isinstance(entry.get("path"), str) else None


def fail(message: str, code: int = 1) -> int:
    print(f"error: {message}", file=sys.stderr)
    return code
