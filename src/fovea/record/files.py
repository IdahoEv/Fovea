"""Atomic JSON file writes and advisory file locks shared by record stores."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fovea.record import paths


def atomic_write_text(path: Path, text: str, *, root: Path | None = None) -> None:
    paths.reject_symlinked_state_path(path, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    paths.reject_symlinked_state_path(path, root)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, data: Any, *, root: Path | None = None) -> None:
    atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", root=root)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@contextmanager
def file_lock(lock_path: Path, *, root: Path | None = None) -> Iterator[Path]:
    paths.reject_symlinked_state_path(lock_path, root)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    paths.reject_symlinked_state_path(lock_path, root)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield lock_path
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
