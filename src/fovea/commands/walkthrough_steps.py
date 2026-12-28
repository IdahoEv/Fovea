"""The pure part of a walkthrough: file order, mechanical batching, `--from` and step navigation."""

from __future__ import annotations

import difflib
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import groupby
from pathlib import PurePosixPath

from fovea.contracts import FileChange

NAV_WORDS = ("next", "skip", "back", "summary", "stop")
_LOCKFILES = frozenset({
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "Gemfile.lock", "poetry.lock", "uv.lock",
    "Cargo.lock", "go.sum",
})
_OUTPUT_DIRS = frozenset({"vendor", "node_modules", "dist", "generated", "__generated__"})
_OUTPUT_SUFFIXES = (".min.js", ".min.css", ".pb.go", "_pb2.py", "_pb2_grpc.py")
_INDENTED_SUFFIXES = (".py", ".yaml", ".yml", ".haml", ".slim", ".sass", ".coffee", ".gd", ".mk", ".md")


@dataclass(frozen=True)
class Step:
    files: tuple[FileChange, ...]
    mechanical: bool = False

    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(f.path for f in self.files)


def tree_key(path: str) -> tuple[tuple[int, str, str], ...]:
    """The order a file tree shows: at every level subdirectories before files, each alphabetically."""
    *folders, name = path.split("/")
    return (*((0, x.casefold(), x) for x in folders), (1, name.casefold(), name))


def _change_blocks(patch: str) -> list[dict[str, list[str]]]:
    """The removed and added lines of each contiguous run of changed lines."""
    blocks: list[dict[str, list[str]]] = []
    in_hunk = in_block = False
    for line in patch.splitlines():
        if line.startswith(("@@", "diff ")):
            in_hunk, in_block = line.startswith("@@"), False
        elif in_hunk and line.startswith(("-", "+")):
            if not in_block:
                blocks.append({"-": [], "+": []})
                in_block = True
            blocks[-1][line[0]].append(line[1:])
        elif not line.startswith("\\"):
            in_block = False
    return blocks


def _normalized(lines: list[str]) -> list[str]:
    """Indentation, spacing width and blank lines dropped; whether tokens are separated is kept, and so
    is all inner spacing on a line that may hold a string literal."""
    return [
        text for line in lines
        if (text := line.strip() if any(q in line for q in "\"'`") else " ".join(line.split()))
    ]


def _whitespace_only(change: FileChange) -> bool:
    name = PurePosixPath(change.path).name
    if name.endswith(_INDENTED_SUFFIXES) or name == "Makefile":
        return False
    blocks = _change_blocks(change.patch)
    # GitHub truncates large patches, and the part that arrived says nothing about the rest.
    seen = sum(len(block["-"]) + len(block["+"]) for block in blocks)
    if seen < change.additions + change.deletions:
        return False
    # Compared block by block: a line moved past unchanged code is a behaviour change.
    return bool(blocks) and all(_normalized(block["-"]) == _normalized(block["+"]) for block in blocks)


def is_mechanical(change: FileChange) -> bool:
    path = PurePosixPath(change.path)
    return (
        path.name in _LOCKFILES
        or path.name.endswith(_OUTPUT_SUFFIXES)
        or not _OUTPUT_DIRS.isdisjoint(path.parts[:-1])
        or _whitespace_only(change)
    )


def build_steps(changes: Sequence[FileChange]) -> list[Step]:
    """One step per file in tree order, except that a run of mechanical files is one step."""
    steps: list[Step] = []
    ordered = sorted(changes, key=lambda c: tree_key(c.path))
    for mechanical, run in groupby(ordered, key=is_mechanical):
        files = tuple(run)
        if mechanical and len(files) > 1:
            steps.append(Step(files, mechanical=True))
        else:
            steps.extend(Step((f,)) for f in files)
    return steps


def from_index(steps: Sequence[Step], path: str) -> tuple[int, list[str]]:
    """(1-based step holding `path`, []), or (0, the closest paths)."""
    for index, step in enumerate(steps, 1):
        if path in step.paths:
            return index, []
    known = [p for step in steps for p in step.paths]
    return 0, difflib.get_close_matches(path, known, n=3, cutoff=0.0)


def navigate(word: str, at: int, total: int) -> tuple[str, int]:
    """(action, step it applies to) for a control word said while step `at` of `total` is current."""
    if word not in NAV_WORDS:
        raise ValueError(f"unknown control {word!r}")
    if not 1 <= at <= total:
        raise ValueError(f"step {at} is outside 1–{total}")
    if word in ("next", "skip"):
        if at == total:
            return "complete", at
        return "explain" if word == "next" else "skipped", at + 1
    if word == "back":
        return ("explain", at - 1) if at > 1 else ("first", at)
    return word, at
