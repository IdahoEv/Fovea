"""Atomic writers for disposable readings and caches (not authoritative records)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fovea.record import paths
from fovea.record.files import atomic_write_json, file_lock
from fovea.record.schema import utc_now


def write_reading(session_id: str, data: dict[str, Any], root: Path | None = None) -> Path:
    path = paths.readings_path(session_id, root)
    atomic_write_json(path, {"read_at": utc_now(), **data}, root=root)
    return path


def write_cache_host(host_id: str, data: dict[str, Any], root: Path | None = None) -> Path:
    path = paths.cache_host_path(host_id, root)
    atomic_write_json(path, {"read_at": utc_now(), **data}, root=root)
    return path


def write_cache_issue(owner: str, repo: str, number: int, data: dict[str, Any], root: Path | None = None) -> None:
    atomic_write_json(paths.cache_issue_path(owner, repo, number, root), data, root=root)


def write_host_name(data: dict[str, Any], root: Path | None = None) -> None:
    atomic_write_json(paths.host_name_path(root), data, root=root)


@contextmanager
def host_cache_lock(root: Path | None = None) -> Iterator[None]:
    """Held while comparing and replacing cached host entries or the host bindings."""
    with file_lock((root or paths.state_root()) / "cache" / "hosts.lock", root=root):
        yield


def write_host_bindings(bindings: dict[str, str], root: Path | None = None) -> None:
    atomic_write_json(paths.host_bindings_path(root), {"schema_version": 0, "bindings": bindings}, root=root)


def remove_cache_file(path: Path) -> None:
    path.unlink(missing_ok=True)


def write_cache_pr(owner: str, repo: str, number: int, data: dict[str, Any], root: Path | None = None) -> Path:
    """Written as given: a failed refresh keeps the last successful `read_at`, so this must not stamp one."""
    path = paths.cache_pr_path(owner, repo, number, root)
    atomic_write_json(path, data, root=root)
    return path
