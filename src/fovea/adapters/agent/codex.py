"""Codex: hook payloads, thread metadata from `state_*.sqlite`, and writer-lock evidence for liveness.

`thread/list` reports a live `--no-daemon` thread as `notLoaded`, so liveness comes from the
`thread-writer-locks/<id>.lock` flock instead; thread metadata only says what exists and where.
"""

from __future__ import annotations

import fcntl
import os
import re
import sqlite3
import subprocess
from collections import Counter
from collections.abc import Callable, Mapping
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
HolderFinder = Callable[[Path], list[int] | None]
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
    """`pid` is set only when exactly one process holds this thread's lock and no other thread's, and its
    command line is a `--no-daemon` run; a daemon's PID is shared across threads and must never be recorded
    or signalled for one of them."""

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


def holder_pids(path: Path, run: Runner = ex.run, proc_root: Path = Path("/proc")) -> list[int] | None:
    """PIDs with `path` open: `lsof` where present, else a `/proc/<pid>/fd` scan; None when neither can say."""
    try:
        res = run(["lsof", "-t", "--", str(path)], timeout=10)
    except FileNotFoundError:
        return _proc_holders(path, proc_root)
    except (OSError, subprocess.TimeoutExpired):
        return None
    # lsof exits 1 with no output when nothing has the file open.
    if res.returncode not in (0, 1):
        return None
    return sorted({int(token) for token in res.stdout.split() if token.isdigit()})


def _proc_holders(path: Path, proc_root: Path) -> list[int] | None:
    if not proc_root.is_dir():
        return None
    target = str(path.resolve())
    found: set[int] = set()
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            for fd in (entry / "fd").iterdir():
                if os.readlink(fd) == target:
                    found.add(int(entry.name))
                    break
        except OSError:
            continue
    return sorted(found)


def is_per_thread_process(pid: int, run: Runner = ex.run) -> bool:
    try:
        res = run(["ps", "-o", "command=", "-p", str(pid)], timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return res.returncode == 0 and "--no-daemon" in res.stdout


def _state_db(config: Path) -> Path | None:
    versions = [
        (int(m.group(1)), p) for p in config.glob("state_*.sqlite") if (m := _STATE_DB.match(p.name))
    ]
    return max(versions)[1] if versions else None


def threads(config: Path) -> list[Thread] | None:
    """Unarchived threads, newest first; None when the state database is missing or unreadable."""
    db = _state_db(config)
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


def _held_ids(config: Path, prober: Prober) -> dict[str, str | None]:
    locks = config / LOCKS_DIR
    if not locks.is_dir():
        return {}
    return {p.stem: prober(p) for p in locks.glob("*.lock")}


def liveness_map(
    config: Path,
    prober: Prober = probe_lock,
    finder: HolderFinder = holder_pids,
    per_thread: PerThreadCheck | None = None,
) -> dict[str, Liveness]:
    """Liveness for every thread that has a lock file. A held lock is running whatever `thread/list` says; a
    free one is a stale lock. A PID is recorded only when exactly one held lock has it open and it is a
    `--no-daemon` process: a daemon with one loaded thread looks the same by lock evidence alone."""
    status = _held_ids(config, prober)
    holders = {tid: finder(lock_path(tid, config)) for tid, s in status.items() if s == "held"}
    uses = Counter(pid for pids in holders.values() for pid in (pids or []))
    out: dict[str, Liveness] = {}
    for tid, s in status.items():
        if s == "free":
            out[tid] = Liveness(NOT_RUNNING)
        elif s != "held":
            out[tid] = Liveness(UNKNOWN)
        else:
            pids = holders[tid] or []
            if len(pids) == 1 and uses[pids[0]] == 1 and (per_thread or is_per_thread_process)(pids[0]):
                out[tid] = Liveness(RUNNING, pid=pids[0])
            else:
                out[tid] = Liveness(RUNNING, shared=len(pids) > 0)
    return out


def liveness(
    native_id: str,
    config: Path,
    *,
    prober: Prober = probe_lock,
    finder: HolderFinder = holder_pids,
    per_thread: PerThreadCheck | None = None,
) -> Liveness:
    """No lock file, or one that can't be read, is unknown."""
    return liveness_map(config, prober, finder, per_thread).get(native_id, Liveness(UNKNOWN))


def discover(
    config: Path,
    *,
    prober: Prober = probe_lock,
    finder: HolderFinder = holder_pids,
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


def resume_command(native_id: str) -> str:
    return f"codex resume {native_id}"
