"""Append-only JSONL telemetry sink with a persistent random host ID and monotonic sequence."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

LOCK_FILENAME = ".writer.lock"


def _prepare_dir(path: Path, *, allow_symlink: bool = False) -> None:
    if not allow_symlink and path.is_symlink():
        raise OSError(f"{path} is a symlink")
    path.mkdir(parents=True, exist_ok=True)
    if not allow_symlink and path.is_symlink():
        raise OSError(f"{path} is a symlink")


class JsonlSink:
    def __init__(self, telemetry_dir: Path, log_dir: Path | None = None) -> None:
        self.telemetry_dir = telemetry_dir
        self.host_path = telemetry_dir / "host.json"
        self._explicit_log_dir = log_dir is not None
        self.log_dir = log_dir or telemetry_dir / "log"

    def _read_host(self) -> dict[str, Any]:
        try:
            data = json.loads(self.host_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"host_id": uuid.uuid4().hex, "seq": 0}
        if not isinstance(data, dict) or not isinstance(data.get("host_id"), str):
            raise ValueError(f"{self.host_path}: malformed telemetry host state")
        if not isinstance(data.get("seq"), int):
            raise ValueError(f"{self.host_path}: malformed telemetry sequence")
        return data

    def _write_host(self, data: dict[str, Any]) -> None:
        _prepare_dir(self.host_path.parent)
        fd, tmp = tempfile.mkstemp(dir=self.host_path.parent, prefix=".host.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.host_path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def host_id(self) -> str:
        with self._locked():
            host = self._read_host()
            if not self.host_path.exists():
                self._write_host(host)
            return str(host["host_id"])

    def _locked(self) -> _Lock:
        return _Lock(self.telemetry_dir / LOCK_FILENAME)

    def append(self, event: dict[str, Any]) -> dict[str, Any]:
        with self._locked():
            host = self._read_host()
            host["seq"] = int(host["seq"]) + 1
            # Persist seq before the line so a crash leaves a gap, never a duplicate seq.
            self._write_host(host)
            stored = {**event, "host_id": host["host_id"], "seq": host["seq"]}
            when = datetime.now(UTC)
            log_path = self.log_dir / f"{when:%Y-%m}.jsonl"
            _prepare_dir(log_path.parent, allow_symlink=self._explicit_log_dir)
            line = json.dumps(stored, ensure_ascii=False, separators=(",", ":")) + "\n"
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
            fd = os.open(log_path, flags, 0o644)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
            return stored


class _Lock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.fd = -1

    def __enter__(self) -> _Lock:
        _prepare_dir(self.path.parent)
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *_: object) -> None:
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)
