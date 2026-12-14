"""Atomic writers for disposable readings and caches (not authoritative records)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fovea.record import paths
from fovea.record.files import atomic_write_json
from fovea.record.schema import utc_now


def write_reading(session_id: str, data: dict[str, Any], root: Path | None = None) -> Path:
    path = paths.readings_path(session_id, root)
    atomic_write_json(path, {"read_at": utc_now(), **data})
    return path


def write_cache_host(host_id: str, data: dict[str, Any], root: Path | None = None) -> Path:
    path = paths.cache_host_path(host_id, root)
    atomic_write_json(path, {"read_at": utc_now(), **data})
    return path


def remove_cache_file(path: Path) -> None:
    path.unlink(missing_ok=True)


def write_cache_pr(owner: str, repo: str, number: int, data: dict[str, Any], root: Path | None = None) -> Path:
    """Written as given: a failed refresh keeps the last successful `read_at`, so this must not stamp one."""
    path = paths.cache_pr_path(owner, repo, number, root)
    atomic_write_json(path, data)
    return path
