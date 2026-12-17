"""Project-review pending-actions queue: a markdown table of tracker actions, keyed (issue, action).

A literal `|` in a field is written `\\|`. Only rows under `HEADER` are read or replaced, so the
file may carry other prose. Nothing here talks to the tracker.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path

from fovea.record import paths
from fovea.record.files import atomic_write_text, file_lock

HEADER = "| issue | action | detail | command |"
RULE = "| --- | --- | --- | --- |"
_ROW = re.compile(r"^\|\s*([0-9]+|new-[0-9a-f]{6,40})\s*\|")
_CELL = re.compile(r"((?:\\.|[^|\\])*)\|")


@dataclass(frozen=True)
class Action:
    issue: str
    action: str
    detail: str = ""
    command: str = ""


def issue_key(issue: str) -> str:
    """A ticket number, or `new-<key>` for a finding not yet filed."""
    if re.fullmatch(r"new-[0-9a-f]{6,40}", issue):
        return issue
    if re.fullmatch(r"[0-9]+", issue):
        return str(int(issue))
    raise ValueError(f"issue must be a number or new-<key>, got {issue!r}")


def _format(row: Action) -> str:
    cells = [c.replace("\\", "\\\\").replace("|", r"\|") for c in (row.action, row.detail, row.command)]
    return f"| {row.issue} | {' | '.join(cells)} |"


def _parse(line: str) -> Action | None:
    if not _ROW.match(line):
        return None
    cells = [re.sub(r"\\(.)", r"\1", c.strip()) for c in _CELL.findall(line.strip())[1:]]
    return Action(*(cells + [""] * 4)[:4])


def _lines(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return text.removesuffix("\n").split("\n") if text else []


def _table_span(lines: list[str]) -> tuple[int, int] | None:
    if HEADER not in lines:
        return None
    start = lines.index(HEADER) + 1
    if start < len(lines) and lines[start] == RULE:
        start += 1
    end = start
    while end < len(lines) and lines[end].startswith("|"):
        end += 1
    return start, end


def rows(path: Path) -> list[Action]:
    lines = _lines(path)
    span = _table_span(lines)
    if span is None:
        return []
    return [row for row in map(_parse, lines[span[0] : span[1]]) if row]


def has(path: Path, issue: str, action: str) -> bool:
    key = issue_key(issue)
    return any(row.issue == key and row.action == action for row in rows(path))


def upsert(path: Path, entry: Action, *, root: Path | None = None) -> None:
    entry = replace(entry, issue=issue_key(entry.issue))
    if any(c in field for field in (entry.action, entry.detail, entry.command) for c in "\n\r\t"):
        raise ValueError("fields must be single-line and tab-free")
    # Resolved, so a symlinked queue is updated in place and every alias takes the same lock.
    path = path.resolve()
    digest = hashlib.sha256(str(path).encode()).hexdigest()[:16]
    with file_lock((root or paths.state_root()) / "locks" / "pending" / f"{digest}.lock", root=root):
        _upsert_locked(path, entry, root=root)


def _upsert_locked(path: Path, entry: Action, *, root: Path | None = None) -> None:
    lines = _lines(path)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    span = _table_span(lines)
    if span is None:
        lines += [HEADER, RULE, _format(entry)]
    else:
        start, end = span
        for i in range(start, end):
            row = _parse(lines[i])
            if row and (row.issue, row.action) == (entry.issue, entry.action):
                lines[i] = _format(entry)
                break
        else:
            lines.insert(end, _format(entry))
    atomic_write_text(path, "\n".join(lines) + "\n", root=root)
    os.chmod(path, mode)
