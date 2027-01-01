"""Which sessions get a record: Fovea's launches always do, throwaway runs never."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from fovea.contracts import AgentSessionFacts
from fovea.record.write import Record


def _resolved(path: Path) -> Path:
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return path.absolute()


def _home(os_env: Mapping[str, str]) -> Path:
    explicit = os_env.get("HOME", "").strip()
    return Path(explicit).expanduser() if explicit else Path.home()


def _under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _under_job_tmp(path: Path, os_env: Mapping[str, str]) -> bool:
    config = os_env.get("CLAUDE_CONFIG_DIR", "").strip()
    base = Path(config).expanduser() if config else _home(os_env) / ".claude"
    jobs = _resolved(base / "jobs")
    try:
        parts = path.relative_to(jobs).parts
    except ValueError:
        return False
    # `~/.claude/jobs/<job id>/tmp`, and anything a run left underneath it.
    return len(parts) >= 2 and parts[1] == "tmp"


def is_temp_cwd(cwd: str, os_env: Mapping[str, str] | None = None) -> bool:
    """A session under the scratch folder is throwaway: `tempfile`'s root (`$TMPDIR`, else `/tmp`),
    or a Claude job's replay dir."""
    if not cwd:
        return False
    source = os.environ if os_env is None else os_env
    path = _resolved(Path(cwd))
    tmpdir = source.get("TMPDIR", "").strip()
    root = Path(tmpdir).expanduser() if tmpdir else Path("/tmp")
    if _under(path, _resolved(root)):
        return True
    return _under_job_tmp(path, source)


def should_record(facts: AgentSessionFacts, declaration: Record | None) -> bool:
    """A Fovea launch (or a subagent of a recorded session) is always recorded, whatever its cwd;
    any other headless or scratch-folder run is not."""
    if declaration:
        return True
    if facts.headless:
        return False
    return not is_temp_cwd(facts.cwd)
