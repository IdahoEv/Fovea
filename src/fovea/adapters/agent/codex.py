"""Codex: hook payloads, thread metadata from `state_*.sqlite`, and writer-lock evidence for liveness.

`thread/list` reports a live `--no-daemon` thread as `notLoaded`, so liveness comes from the
`thread-writer-locks/<id>.lock` flock instead; thread metadata only says what exists and where.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
import subprocess
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from fovea.adapters import exec as ex
from fovea.adapters.agent import claude
from fovea.contracts import AgentSessionFacts, StopResult

TOOL = "codex"
RUNNING = "running"
NOT_RUNNING = "not_running"
UNKNOWN = "unknown"

LOCKS_DIR = "thread-writer-locks"
_STATE_DB = re.compile(r"^state_(\d+)\.sqlite$")

Runner = Callable[..., ex.CommandResult]
Prober = Callable[[Path], str | None]
HolderFinder = Callable[[Iterable[Path]], Mapping[Path, list[int]] | None]
PerThreadCheck = Callable[[int], bool]


@dataclass(frozen=True)
class Thread:
    id: str
    cwd: str = ""
    transcript_path: str = ""
    updated_at: int = 0
    source: str = ""


@dataclass(frozen=True)
class Liveness:
    """`pid` is set when exactly one process holds this thread's lock and its command line is a
    `--no-daemon` run (subagents share that process); a daemon's PID is never recorded or signalled."""

    state: str
    pid: int | None = None
    shared: bool = False


def config_dir(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    explicit = source.get("CODEX_HOME", "").strip()
    return Path(explicit).expanduser().resolve() if explicit else (Path.home() / ".codex").resolve()


def env_native_id(env: Mapping[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    return source.get("CODEX_THREAD_ID", "").strip()


def lock_path(native_id: str, config: Path) -> Path:
    return config / LOCKS_DIR / f"{native_id}.lock"


def rollout_parent(transcript_path: str) -> str:
    """The thread that spawned this one, from the rollout's first line; "" for a thread the user started."""
    if not transcript_path:
        return ""
    try:
        with open(transcript_path, encoding="utf-8") as file:
            meta = json.loads(file.readline())["payload"]
        spawned = meta["source"]["subagent"]
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    nested = spawned.get("thread_spawn") if isinstance(spawned, dict) else None
    parent = meta.get("parent_thread_id") or (nested or {}).get("parent_thread_id")
    return str(parent or "")


def probe_lock(path: Path) -> str | None:
    """`"held"`, `"free"`, `"absent"`, or None when the file can't be read. The shared lock is dropped at once
    and is requested without blocking, so the probe never waits on a writer."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        return "absent"
    except OSError:
        return None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return "held"
        except OSError:
            return None
        fcntl.flock(fd, fcntl.LOCK_UN)
        return "free"
    finally:
        os.close(fd)


def holder_pids_many(
    paths: Iterable[Path], run: Runner = ex.run, proc_root: Path = Path("/proc")
) -> dict[Path, list[int]] | None:
    """PIDs with each path open, from one pass over `/proc` or one `lsof`; None when neither can say. A path
    that has vanished has no holder."""
    by_target: dict[str, list[Path]] = {}
    for path in paths:
        # Both sources name the file itself, never a symlink to it.
        by_target.setdefault(str(path.resolve()), []).append(path)
    if not by_target:
        return {}
    open_files = _proc_open_files(proc_root) if proc_root.is_dir() else _lsof_open_files(list(by_target), run)
    if open_files is None:
        return None
    holders: dict[str, set[int]] = {target: set() for target in by_target}
    for pid, name in open_files:
        if name in holders:
            holders[name].add(pid)
    return {path: sorted(holders[target]) for target, same in by_target.items() for path in same}


def _proc_open_files(proc_root: Path) -> Iterator[tuple[int, str]]:
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            for fd in (entry / "fd").iterdir():
                yield int(entry.name), os.readlink(fd)
        except OSError:
            continue


def _lsof_open_files(targets: list[str], run: Runner) -> list[tuple[int, str]] | None:
    try:
        res = run(["lsof", "-Fpn", "--", *targets], timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    # lsof exits 1 when any path is missing or unheld, and still reports the others.
    if res.returncode not in (0, 1):
        return None
    found: list[tuple[int, str]] = []
    pid = 0
    for line in res.stdout.splitlines():
        if line.startswith("p") and line[1:].isdigit():
            pid = int(line[1:])
        elif line.startswith("n") and pid:
            found.append((pid, _unescape(line[1:])))
    return found


def _unescape(name: str) -> str:
    """In the C locale, which a desktop app's children get, lsof writes each non-ASCII byte as `\\xNN`."""
    if "\\x" not in name:
        return name
    raw = re.sub(rb"\\x([0-9a-f]{2})", lambda m: bytes.fromhex(m[1].decode()), name.encode())
    return raw.decode(errors="replace")


def is_per_thread_process(pid: int, run: Runner = ex.run) -> bool:
    try:
        res = run(["ps", "-o", "command=", "-p", str(pid)], timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return res.returncode == 0 and "--no-daemon" in res.stdout


def state_db(config: Path) -> Path | None:
    versions = [
        (int(m.group(1)), p) for p in config.glob("state_*.sqlite") if (m := _STATE_DB.match(p.name))
    ]
    return max(versions)[1] if versions else None


def threads(config: Path) -> list[Thread] | None:
    """Unarchived threads, newest first; None when the state database is missing or unreadable."""
    db = state_db(config)
    if db is None:
        return None
    try:
        conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=2)
        try:
            rows = conn.execute(
                "SELECT id, cwd, rollout_path, updated_at, source FROM threads "
                "WHERE archived = 0 ORDER BY updated_at DESC, id DESC"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return [Thread(str(r[0]), str(r[1] or ""), str(r[2] or ""), int(r[3] or 0), str(r[4] or "")) for r in rows]


def worktree_native_ids(in_worktree: Callable[[str], bool], config: Path) -> list[str] | None:
    """Threads the user started in the worktree; None if unreadable."""
    listed = threads(config)
    if listed is None:
        return None
    return [t.id for t in listed if t.cwd and in_worktree(t.cwd) and not rollout_parent(t.transcript_path)]


def _lock_states(config: Path, prober: Prober) -> dict[str, str | None]:
    locks = config / LOCKS_DIR
    if not locks.is_dir():
        return {}
    return {p.stem: prober(p) for p in locks.glob("*.lock")}


def held_locks(config: Path, prober: Prober = probe_lock) -> list[Path]:
    return [lock_path(tid, config) for tid, state in _lock_states(config, prober).items() if state == "held"]


def liveness_map(
    config: Path,
    prober: Prober = probe_lock,
    finder: HolderFinder = holder_pids_many,
    per_thread: PerThreadCheck | None = None,
) -> dict[str, Liveness]:
    """Liveness for every thread that has a lock file. A held lock is running whatever `thread/list` says; a
    free one is a stale lock. A PID is recorded when exactly one process holds the lock and it is a
    `--no-daemon` process: a `--no-daemon` run may also hold its own subagents' locks, while a daemon is
    excluded by the command-line check."""
    status = _lock_states(config, prober)
    holders = finder([lock_path(tid, config) for tid, s in status.items() if s == "held"]) or {}
    check = per_thread or is_per_thread_process
    is_no_daemon: dict[int, bool] = {}
    out: dict[str, Liveness] = {}
    for tid, s in status.items():
        if s == "free":
            out[tid] = Liveness(NOT_RUNNING)
        elif s != "held":
            out[tid] = Liveness(UNKNOWN)
        else:
            pids = holders.get(lock_path(tid, config), [])
            if len(pids) == 1:
                pid = pids[0]
                if pid not in is_no_daemon:
                    is_no_daemon[pid] = check(pid)
                if is_no_daemon[pid]:
                    out[tid] = Liveness(RUNNING, pid=pid)
                    continue
            out[tid] = Liveness(RUNNING, shared=len(pids) > 0)
    return out


def liveness(
    native_id: str,
    config: Path,
    *,
    prober: Prober = probe_lock,
    finder: HolderFinder = holder_pids_many,
    per_thread: PerThreadCheck | None = None,
) -> Liveness:
    """No lock file, or one that can't be read, is unknown."""
    return liveness_map(config, prober, finder, per_thread).get(native_id, Liveness(UNKNOWN))


def discover(
    config: Path,
    *,
    prober: Prober = probe_lock,
    finder: HolderFinder = holder_pids_many,
    per_thread: PerThreadCheck | None = None,
) -> list[tuple[Thread, Liveness]]:
    """Every unarchived thread with its liveness; threads whose lock can't be read stay `unknown`."""
    listed = threads(config)
    if not listed:
        return []
    states = liveness_map(config, prober, finder, per_thread)
    return [(t, states.get(t.id, Liveness(UNKNOWN))) for t in listed]


def facts_from_payload(
    payload: Mapping[str, object],
    env: Mapping[str, str] | None = None,
    *,
    liveness_of: Callable[[str], Liveness] | None = None,
    run: Runner | None = None,
    with_process: bool = True,
) -> AgentSessionFacts:
    native_id = str(payload.get("session_id") or env_native_id(env))
    # `codex exec` sends the same payload and env as an interactive start (verified on codex-cli
    # 0.172.0), so there is no headless marker to read here; a finished exec run is swept instead.
    config = config_dir(env)
    live = Liveness(UNKNOWN)
    if native_id and with_process:
        live = (liveness_of or (lambda nid: liveness(nid, config)))(native_id)
    return AgentSessionFacts(
        tool=TOOL,
        native_id=native_id,
        cwd=str(payload.get("cwd") or os.getcwd()),
        transcript_path=str(payload.get("transcript_path") or ""),
        pid=live.pid,
        process_started_at=claude.process_start(live.pid, run) if live.pid else "",
        entry=str(payload.get("source") or "startup"),
    )


def stop_session(native_id: str) -> StopResult:
    return StopResult(stopped=False, detail="unsupported")


def resume_argv(native_id: str) -> tuple[str, ...]:
    return ("codex", "resume", native_id)


def resume_command(native_id: str) -> str:
    return " ".join(resume_argv(native_id))
