"""Host memory pressure, process-tree attribution, `{memory}` formatting, and pre-launch guard."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from fovea.adapters import exec as ex
from fovea.adapters.host import footprint
from fovea.contracts import AgentSessionFacts, MemorySample

EXIT_BLOCKED = 3
LEVELS = ("ok", "warn", "block")
DEFAULT_AGENT_NAMES: tuple[str, ...] = ("claude", "agy", "codex", "opencode")
PS_CMD = ["ps", "-axo", "pid=,ppid=,rss=,lstart=,comm="]
TOP_CMD = ["top", "-l", "1", "-stats", "pid,mem"]
STOPPED_STATES = ("not_running", "removed")

Runner = Callable[..., ex.CommandResult]
_LIVE_RUN: Runner = ex.run

_DARWIN_LEVELS = {"1": "normal", "2": "warn", "4": "critical"}
_TOP_MEM_RE = re.compile(r"^(\d+(?:\.\d+)?)([BKMGT])[+-]?$", re.IGNORECASE)
_TOP_UNIT_KB: dict[str, float] = {
    "B": 1.0 / 1024.0,
    "K": 1.0,
    "M": 1024.0,
    "G": 1024.0 * 1024.0,
    "T": 1024.0 * 1024.0 * 1024.0,
}


@dataclass(frozen=True)
class GuardConfig:
    guard: bool = True
    warn_free_pct: float = 20.0
    block_free_pct: float = 8.0
    session_warn_mb: int = 4096
    agents_warn_mb: int = 0
    fail_closed: bool = False
    agent_names: tuple[str, ...] = DEFAULT_AGENT_NAMES


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    rss_kb: int
    name: str  # executable path from `ps comm=` (never argv)
    started_at: str = ""  # `ps lstart=` under UTC: identifies the process across PID reuse


@dataclass(frozen=True)
class Root:
    pid: int
    label: str
    source: str  # "session" | "shared" | "worktree" | "unmanaged"
    key: str = ""


@dataclass(frozen=True)
class SessionMem:
    label: str
    source: str
    root_pid: int
    key: str
    backend: str
    procs: int
    mem_kb: int | None
    state: str  # "live" | "gone" | "unknown"
    pids: tuple[int, ...]

    @property
    def mb(self) -> float | None:
        return None if self.mem_kb is None else self.mem_kb / 1024.0


@dataclass(frozen=True)
class HostPressure:
    level: str  # "normal" | "warn" | "critical" | "unknown" | "n/a"
    free_pct: float | None
    available_mb: int
    source: str
    detail: str = ""


@dataclass(frozen=True)
class GuardVerdict:
    status: str  # "ok" | "warn" | "block" | "unknown"
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class CheckOutcome:
    blocked: bool
    exit_code: int
    verdict: GuardVerdict
    host: HostPressure
    message: str


def _exec_stdout(
    cmd: list[str],
    *,
    run: Runner = ex.run,
    env: Mapping[str, str] | None = None,
    timeout: float = 10.0,
    accept_nonzero: bool = False,
) -> str | None:
    exec_env = {**(os.environ if env is None else env), "LC_ALL": "C"}
    try:
        res = run(cmd, env=exec_env, timeout=timeout)
    except (OSError, TimeoutError, subprocess.SubprocessError):
        return None
    return res.stdout if (res.returncode == 0 or accept_nonzero) else None


def parse_ps(text: str) -> dict[int, Proc]:
    """Parse `ps -axo pid=,ppid=,rss=,lstart=,comm=`; malformed lines are skipped."""
    procs: dict[int, Proc] = {}
    for line in text.splitlines():
        # lstart is five fixed tokens, so comm (a path, possibly with spaces) is whatever follows.
        parts = line.split(None, 8)
        if len(parts) < 9:
            continue
        try:
            pid, ppid, rss = int(parts[0]), int(parts[1]), int(parts[2])
        except ValueError:
            continue
        started_at = " ".join(parts[3:8])
        procs[pid] = Proc(pid, ppid, max(0, rss), parts[8].strip(), started_at)
    return procs


def sample_processes(
    *,
    run: Runner = ex.run,
    env: Mapping[str, str] | None = None,
) -> dict[int, Proc] | None:
    """Snapshot of all processes; None when `ps` or the test fixture is unreadable."""
    source_env = os.environ if env is None else env
    fixture = source_env.get("MEM_GUARD_PS_FIXTURE", "")
    if fixture:
        try:
            return parse_ps(Path(fixture).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return None
    # Sessions record their start time from `ps -o lstart=` under UTC; render this one the same way.
    out = _exec_stdout(PS_CMD, run=run, env={**source_env, "TZ": "UTC"})
    if out is None:
        return None
    procs = parse_ps(out)
    return procs or None


def parse_top_mem(text: str) -> dict[int, int]:
    """Parse `top -l 1 -stats pid,mem` into `{pid: footprint_kb}`."""
    out: dict[int, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        m = _TOP_MEM_RE.match(parts[1])
        if not m:
            continue
        val, unit = float(m.group(1)), m.group(2).upper()
        out[int(parts[0])] = max(0, int(val * _TOP_UNIT_KB[unit]))
    return out


def sample_footprint(
    pids: Collection[int],
    *,
    run: Runner = ex.run,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    load_reader: Callable[[], footprint.Reader | None] | None = None,
) -> dict[int, int]:
    """Per-PID `phys_footprint` in KB on macOS for tracked PIDs; `{}` when unavailable. A PID that can't be
    read is left out, so its resident size stands in. `top` takes about a second, so it is only the fallback."""
    pid_set = set(pids)
    if not pid_set or (platform or sys.platform) != "darwin":
        return {}
    source_env = os.environ if env is None else env
    # PIDs from a fixture or an injected runner say nothing about this host's processes.
    live = run is _LIVE_RUN and not source_env.get("MEM_GUARD_PS_FIXTURE")
    reader = (load_reader or footprint.libproc_reader)() if live else None
    if reader is not None:
        return {pid: kb for pid in pid_set if (kb := reader(pid)) is not None}
    out = _exec_stdout(TOP_CMD, run=run, env=env)
    if out is None:
        return {}
    parsed = parse_top_mem(out)
    return {pid: kb for pid, kb in parsed.items() if pid in pid_set}


def _basename(name: str) -> str:
    return name.rstrip("/").rsplit("/", 1)[-1].lower()


def agent_name_of(name: str, agent_names: tuple[str, ...] = DEFAULT_AGENT_NAMES) -> str | None:
    """CLI agent name for an executable path, or None.

    Matches basename or `<...>/<agent>/versions/<file>` native installs; desktop `.app` bundles
    and their helpers are excluded so desktop apps never count as CLI agent sessions.
    """
    low = name.lower()
    if ".app/" in low:
        return None
    parts = low.rstrip("/").split("/")
    if parts[-1] in agent_names:
        return parts[-1]
    if len(parts) >= 3 and parts[-2] == "versions" and parts[-3] in agent_names:
        return parts[-3]
    return None


def is_agent(proc: Proc, agent_names: tuple[str, ...] = DEFAULT_AGENT_NAMES) -> bool:
    return agent_name_of(proc.name, agent_names) is not None


def backend_of(
    proc_names: Sequence[str], agent_names: tuple[str, ...] = DEFAULT_AGENT_NAMES
) -> str:
    for name in proc_names:
        found = agent_name_of(name, agent_names)
        if found:
            return found
    return "-"


def _owner(pid: int, root_pids: set[int], procs: Mapping[int, Proc]) -> int | None:
    """Nearest ancestor-or-self of `pid` that is a root; None if none."""
    seen: set[int] = set()
    cur = pid
    while cur in procs and cur not in seen:
        if cur in root_pids:
            return cur
        seen.add(cur)
        cur = procs[cur].ppid
    return cur if cur in root_pids else None


def discover_agent_roots(
    procs: Mapping[int, Proc],
    known_roots: Collection[int],
    agent_names: tuple[str, ...] = DEFAULT_AGENT_NAMES,
) -> list[int]:
    """Top-most agent processes outside `known_roots` so nested subagents are not counted twice."""
    known = set(known_roots)
    agent_pids = {p.pid for p in procs.values() if is_agent(p, agent_names)}
    found: list[int] = []
    for pid in sorted(agent_pids):
        if _owner(pid, known, procs) is not None:
            continue
        seen: set[int] = {pid}
        cur = procs[pid].ppid
        nested = False
        while cur in procs and cur not in seen:
            if cur in agent_pids:
                nested = True
                break
            seen.add(cur)
            cur = procs[cur].ppid
        if not nested:
            found.append(pid)
    return found


def attribute(
    procs: Mapping[int, Proc],
    roots: Sequence[Root],
    agent_names: tuple[str, ...] = DEFAULT_AGENT_NAMES,
    footprint_kb: Mapping[int, int] | None = None,
) -> list[SessionMem]:
    """Assign each process to its nearest root ancestor and sum each root's memory."""
    fp = footprint_kb or {}
    root_pids = {r.pid for r in roots}
    members: dict[int, list[Proc]] = {r.pid: [] for r in roots}
    for proc in procs.values():
        owner = _owner(proc.pid, root_pids, procs)
        if owner is not None:
            members[owner].append(proc)
    out: list[SessionMem] = []
    for root in roots:
        group = members.get(root.pid, [])
        live = root.pid in procs
        ordered = sorted(group, key=lambda p: p.pid)
        out.append(
            SessionMem(
                label=root.label,
                source=root.source,
                root_pid=root.pid,
                key=root.key,
                backend=backend_of([p.name for p in ordered], agent_names),
                procs=len(group),
                mem_kb=sum(fp.get(p.pid, p.rss_kb) for p in group) if live else None,
                state="live" if live else "gone",
                pids=tuple(p.pid for p in ordered),
            )
        )
    return out


def resolve_cwds(
    pids: Sequence[int],
    *,
    run: Runner = ex.run,
    env: Mapping[str, str] | None = None,
) -> dict[int, str]:
    """Working directory per PID via one `lsof` call; `lsof` exit 1 on vanished PIDs is tolerated."""
    if not pids:
        return {}
    cmd = ["lsof", "-a", "-d", "cwd", "-Fpn", "-p", ",".join(str(p) for p in pids)]
    out = _exec_stdout(cmd, run=run, env=env, accept_nonzero=True)
    cwds: dict[int, str] = {}
    cur: int | None = None
    for line in (out or "").splitlines():
        if line.startswith("p") and line[1:].isdigit():
            cur = int(line[1:])
        elif line.startswith("n") and cur is not None:
            cwds[cur] = line[1:]
    return cwds


def workstream_label(cwd: str) -> str:
    """Label from the nearest `.workstream.json` at or above `cwd` (v0 or legacy); '' if none."""
    if not cwd:
        return ""
    cur = Path(cwd)
    while True:
        candidate = cur / ".workstream.json"
        if candidate.is_file():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict):
                key = str(data.get("key", "")).strip()
                if key:
                    return key
                tickets = data.get("tickets")
                if isinstance(tickets, list):
                    ids = "+".join(
                        str(t["id"]) for t in tickets if isinstance(t, dict) and t.get("id")
                    )
                    if ids:
                        return ids
                slug = str(data.get("slug", "")).strip()
                return slug or cur.name
        if cur.parent == cur:
            break
        cur = cur.parent
    return ""


def build_roots_for_untracked(
    procs: Mapping[int, Proc],
    known: Sequence[Root],
    agent_names: tuple[str, ...] = DEFAULT_AGENT_NAMES,
    *,
    run: Runner = ex.run,
    env: Mapping[str, str] | None = None,
) -> list[Root]:
    pids = discover_agent_roots(procs, {r.pid for r in known}, agent_names)
    cwds = resolve_cwds(pids, run=run, env=env)
    roots: list[Root] = []
    for pid in pids:
        cwd = cwds.get(pid, "")
        ws = workstream_label(cwd) if cwd else ""
        name = agent_name_of(procs[pid].name, agent_names) or _basename(procs[pid].name)
        if ws:
            roots.append(Root(pid, f"{ws} ({name})", "worktree"))
        else:
            where = Path(cwd).name if cwd else "?"
            roots.append(Root(pid, f"{name} pid {pid} [{where}]", "unmanaged"))
    return roots


def read_host(
    *,
    run: Runner = ex.run,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    meminfo_path: Path | None = None,
) -> HostPressure:
    """Host-wide memory pressure. Never raises; unreadable signals return level 'unknown'."""
    source_env = os.environ if env is None else env
    fixture = source_env.get("MEM_GUARD_HOST_FIXTURE", "")
    if fixture:
        kv = dict(re.findall(r"(\w+)=(\S+)", fixture))
        try:
            free = float(kv["free_pct"]) if "free_pct" in kv else None
        except ValueError:
            free = None
        try:
            avail_mb = int(kv.get("available_mb", "0"))
        except ValueError:
            avail_mb = 0
        return HostPressure(kv.get("level", "unknown"), free, avail_mb, "fixture")

    plat = platform or sys.platform
    if plat == "darwin":
        raw = (
            _exec_stdout(
                ["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], run=run, env=source_env
            )
            or ""
        ).strip()
        level = _DARWIN_LEVELS.get(raw, "unknown")
        mp = _exec_stdout(["memory_pressure"], run=run, env=source_env) or ""
        free_match = re.search(r"free percentage:\s*(\d+)%", mp)
        free = float(free_match.group(1)) if free_match else None
        bytes_match = re.search(r"The system has\s+(\d+)", mp)
        avail_mb = (
            round((int(bytes_match.group(1)) * (free / 100.0)) / (1024 * 1024))
            if bytes_match and free is not None
            else 0
        )
        src = "sysctl kern.memorystatus_vm_pressure_level" + (
            " + memory_pressure" if free is not None else ""
        )
        return HostPressure(
            level, free, avail_mb, src, "" if level != "unknown" else "pressure level unreadable"
        )

    if plat.startswith("linux"):
        target = meminfo_path or Path("/proc/meminfo")
        try:
            text = target.read_text(encoding="utf-8")
            total_m = re.search(r"MemTotal:\s+(\d+)", text)
            avail_m = re.search(r"MemAvailable:\s+(\d+)", text)
            if total_m is None or avail_m is None:
                raise ValueError("missing MemTotal or MemAvailable")
            total_kb, avail_kb = int(total_m.group(1)), int(avail_m.group(1))
            return HostPressure(
                "n/a",
                100.0 * avail_kb / total_kb,
                avail_kb // 1024,
                "/proc/meminfo MemAvailable",
                "no OS pressure level on Linux",
            )
        except (OSError, ValueError, ZeroDivisionError):
            return HostPressure("unknown", None, 0, "/proc/meminfo", "unreadable")

    return HostPressure("unknown", None, 0, plat, "unsupported platform")


def _worse(a: str, b: str) -> str:
    return a if LEVELS.index(a) >= LEVELS.index(b) else b


def fmt_mb(mb: float | int | None) -> str:
    """Rounded, '~'-prefixed figure for guard messages; '-' when absent."""
    if mb is None:
        return "-"
    if mb >= 1024:
        return f"~{mb / 1024:.1f} GB"
    return f"~{int(round(mb / 10.0)) * 10} MB"


def format_memory(mb: float | int | None) -> str:
    """Format `{memory}` for display: rounded '~'-prefixed estimate, or 'NA' when unavailable."""
    return "NA" if mb is None else fmt_mb(mb)


def host_line(host: HostPressure) -> str:
    free = f", ~{host.free_pct:.0f}% free" if host.free_pct is not None else ""
    return f"host pressure: {host.level}{free}"


def evaluate(
    host: HostPressure,
    sessions: Sequence[SessionMem] | None,
    cfg: GuardConfig = GuardConfig(),
) -> GuardVerdict:
    """Pure threshold logic. Only the host signal can block; per-session estimates only warn."""
    if host.level == "unknown" and host.free_pct is None:
        detail = f": {host.detail}" if host.detail else ""
        return GuardVerdict(
            "unknown", (f"host memory pressure unreadable ({host.source}{detail})",)
        )

    status = "ok"
    degraded = False
    reasons: list[str] = []
    warn_pct = max(cfg.warn_free_pct, cfg.block_free_pct)

    if host.level == "critical":
        status = "block"
        reasons.append("OS memory pressure is critical")
    elif host.level == "warn":
        status = "warn"
        reasons.append("OS memory pressure is elevated")
    elif host.level == "unknown":
        # Keep degraded flag so fail_closed still applies when free % alone looks healthy.
        degraded = True
        reasons.append(f"OS pressure level unreadable ({host.source}); relying on free memory only")

    if host.free_pct is not None:
        if host.free_pct <= cfg.block_free_pct:
            status = _worse(status, "block")
            reasons.append(
                f"free memory {host.free_pct:.0f}% <= block threshold {cfg.block_free_pct:g}%"
            )
        elif host.free_pct < warn_pct:
            status = _worse(status, "warn")
            reasons.append(f"free memory {host.free_pct:.0f}% < warn threshold {warn_pct:g}%")

    live = [s for s in (sessions or ()) if s.mem_kb is not None]
    if cfg.session_warn_mb:
        for s in live:
            if s.mb is not None and s.mb > cfg.session_warn_mb:
                status = _worse(status, "warn")
                reasons.append(
                    f"{s.label} uses {fmt_mb(s.mb)} (> {cfg.session_warn_mb} MB per-session warning)"
                )
    if cfg.agents_warn_mb:
        total = sum(s.mb or 0.0 for s in live)
        if total > cfg.agents_warn_mb:
            status = _worse(status, "warn")
            reasons.append(f"agent sessions total {fmt_mb(total)} (> {cfg.agents_warn_mb} MB)")

    if degraded and status == "ok":
        status = "unknown"  # free % looked fine, but the kernel's own verdict is missing
    return GuardVerdict(status, tuple(reasons))


def collect(
    cfg: GuardConfig = GuardConfig(),
    *,
    run: Runner = ex.run,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[list[SessionMem], bool]:
    """`(sessions, procs_ok)` for all discovered agent trees on this host."""
    procs = sample_processes(run=run, env=env)
    if procs is None:
        return ([], False)
    roots = build_roots_for_untracked(procs, (), cfg.agent_names, run=run, env=env)
    sessions = attribute(procs, roots, cfg.agent_names)
    tracked_pids = {pid for s in sessions for pid in s.pids}
    footprint_kb = sample_footprint(tracked_pids, run=run, platform=platform, env=env)
    if footprint_kb:
        sessions = attribute(procs, roots, cfg.agent_names, footprint_kb=footprint_kb)
    return (sessions, True)


def _session_id(session: AgentSessionFacts) -> str:
    return f"{session.tool}-{session.native_id}"


def _live_pid(session: AgentSessionFacts, procs: Mapping[int, Proc]) -> int | None:
    """`session.pid` when the snapshot holds that same process for this session.

    A stopped session never claims its PID, and a recorded start time that disagrees with the
    snapshot means the PID was reused, so the tree under it belongs to some other process.
    """
    pid = session.pid
    if pid is None or session.running_state in STOPPED_STATES or pid not in procs:
        return None
    recorded = " ".join(session.process_started_at.split())
    actual = procs[pid].started_at
    if recorded and actual and recorded != actual:
        return None
    return pid


def sample_memory(
    sessions: Sequence[AgentSessionFacts] = (),
    *,
    shared_pids: Collection[int] = (),
    cfg: GuardConfig = GuardConfig(),
    run: Runner = ex.run,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    sessions_only: bool = False,
) -> MemorySample:
    """Attribute memory per distinct session process tree and sample host pressure.

    Sessions without a live distinct client/worker PID here (or sharing a server/daemon PID whose
    RSS cannot be split, or whose recorded start time shows the PID was reused) receive `None` in
    `per_session_rss_mb` (rendered as `'NA'`), while shared servers and untracked agent trees still
    count once in `total_agent_rss_mb`. With `sessions_only`, only `per_session_rss_mb` is meaningful:
    host pressure and agents outside `sessions` are not read.
    """
    source_env = os.environ if env is None else env
    host = (
        HostPressure("unknown", None, 0, "not read")
        if sessions_only
        else read_host(run=run, platform=platform, env=source_env)
    )
    procs = sample_processes(run=run, env=source_env)
    per_session: dict[str, int | None] = {_session_id(s): None for s in sessions}

    if procs is None:
        verdict = evaluate(host, None, cfg)
        blocked = verdict.status == "block" or (verdict.status == "unknown" and cfg.fail_closed)
        return MemorySample(
            pressure_state=verdict.status,
            available_mb=host.available_mb,
            total_agent_rss_mb=0,
            per_session_rss_mb=per_session,
            blocked=blocked,
        )

    pid_counts: dict[int, int] = {}
    for s in sessions:
        pid = _live_pid(s, procs)
        if pid is not None:
            pid_counts[pid] = pid_counts.get(pid, 0) + 1

    unsplit_pids = {pid for pid in shared_pids if pid in procs} | {
        pid for pid, count in pid_counts.items() if count > 1
    }

    roots: list[Root] = []
    for s in sessions:
        sid = _session_id(s)
        pid = _live_pid(s, procs)
        if pid is not None and pid not in unsplit_pids:
            roots.append(Root(pid=pid, label=sid, source="session", key=sid))

    for pid in sorted(unsplit_pids):
        roots.append(Root(pid=pid, label=f"shared pid {pid}", source="shared"))

    known_pids = {r.pid for r in roots}
    others = [] if sessions_only else discover_agent_roots(procs, known_pids, cfg.agent_names)
    for pid in others:
        name = agent_name_of(procs[pid].name, cfg.agent_names) or _basename(procs[pid].name)
        roots.append(Root(pid=pid, label=f"{name} pid {pid}", source="unmanaged"))

    attributed = attribute(procs, roots, cfg.agent_names)
    tracked_pids = {pid for sm in attributed for pid in sm.pids}
    footprint_kb = sample_footprint(tracked_pids, run=run, platform=platform, env=source_env)
    if footprint_kb:
        attributed = attribute(procs, roots, cfg.agent_names, footprint_kb=footprint_kb)

    for sm in attributed:
        if sm.source == "session" and sm.key and sm.mem_kb is not None:
            per_session[sm.key] = sm.mem_kb // 1024

    total_kb = sum(sm.mem_kb or 0 for sm in attributed)
    verdict = evaluate(host, attributed, cfg)
    blocked = verdict.status == "block" or (verdict.status == "unknown" and cfg.fail_closed)
    return MemorySample(
        pressure_state=verdict.status,
        available_mb=host.available_mb,
        total_agent_rss_mb=total_kb // 1024,
        per_session_rss_mb=per_session,
        blocked=blocked,
    )


def session_memory(sample: MemorySample, session_id: str) -> str:
    """Formatted `{memory}` value for `session_id`, or `'NA'` when unattributable."""
    return format_memory(sample.per_session_rss_mb.get(session_id))


def check(
    context: str = "",
    *,
    force: bool = False,
    quiet: bool = False,
    cfg: GuardConfig = GuardConfig(),
    run: Runner = ex.run,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
) -> CheckOutcome:
    """Pre-launch memory guard matching `mem-guard.sh check` (exit 0 go, exit 3 blocked)."""
    source_env = os.environ if env is None else env
    if not cfg.guard:
        return CheckOutcome(
            False, 0, GuardVerdict("ok", ()), HostPressure("n/a", None, 0, "disabled"), ""
        )

    override = force or source_env.get("MEM_GUARD_OVERRIDE", "") not in ("", "0")
    host = read_host(run=run, platform=platform, env=source_env)
    sessions, _ = collect(cfg, run=run, platform=platform, env=source_env)
    verdict = evaluate(host, sessions, cfg)

    ctx = f" ({context})" if context else ""
    top = sorted((s for s in sessions if s.mem_kb), key=lambda s: -(s.mem_kb or 0))[:3]
    detail = "; ".join(f"{s.label} {fmt_mb(s.mb)}" for s in top)

    def explain() -> list[str]:
        out = [f"mem-guard:   - {r}" for r in verdict.reasons]
        if detail:
            out.append(f"mem-guard:   largest sessions (estimates): {detail}")
        return out

    lines: list[str] = []
    blocked = False
    if verdict.status == "ok":
        pass
    elif verdict.status == "warn":
        lines = [
            f"mem-guard: WARNING{ctx}: memory is getting tight; launching anyway ({host_line(host)})",
            *explain(),
        ]
    elif verdict.status == "unknown":
        if cfg.fail_closed and not override:
            blocked = True
            lines = [
                f"mem-guard: BLOCKED{ctx}: cannot read memory pressure and fail-closed is enabled",
                *explain(),
                "mem-guard:   override: --force or MEM_GUARD_OVERRIDE=1 (nothing was killed or discarded)",
            ]
        else:
            lines = [
                f"mem-guard: WARNING{ctx}: cannot read memory pressure; not blocking (fail-open)",
                *explain(),
            ]
    elif override:
        lines = [
            f"mem-guard: OVERRIDE{ctx}: memory pressure is dangerous but the guard was overridden ({host_line(host)})",
            *explain(),
        ]
    else:
        blocked = True
        lines = [
            f"mem-guard: BLOCKED{ctx}: not launching more work while memory pressure is dangerous ({host_line(host)})",
            *explain(),
            "mem-guard:   free memory by closing sessions yourself (no session was killed, no work discarded),",
            "mem-guard:   or override once with MEM_GUARD_OVERRIDE=1 or --force",
        ]

    exit_code = EXIT_BLOCKED if blocked else 0
    message = "" if quiet else "\n".join(lines)
    return CheckOutcome(
        blocked=blocked, exit_code=exit_code, verdict=verdict, host=host, message=message
    )
