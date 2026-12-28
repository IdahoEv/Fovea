"""Resolve `/walkthrough`'s arguments to exactly one target."""

from __future__ import annotations

import os.path
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

_PR_URL = re.compile(r"https?://[^/\s]+/([\w.-]+/[\w.-]+)/pull/(\d+)")
_PR_WORDS = re.compile(r"\bPR\s*#?(\d+)\b", re.IGNORECASE)
_TICKET = re.compile(r"(?:\b(?:ticket|issue)\s+#?|(?<!\S)#)((?:sc-)?\d+)\b|(?<!\S)(sc-\d+)\b", re.IGNORECASE)
_URL = re.compile(r"https?://\S+")
_ISSUE_URL = re.compile(r"https?://github\.com/[\w.-]+/[\w.-]+/issues/\d+")


class TargetError(Exception):
    pass


@dataclass(frozen=True)
class Target:
    """`kind` is pr, local, ticket, path, url or text; an empty PR value means the branch's PR."""

    kind: str
    value: str = ""
    repo: str = ""


def repo_from_url(url: str) -> str:
    """`owner/name` of a PR URL, or "" for anything else."""
    found = _PR_URL.search(url)
    return found[1] if found else ""


def _freeform(text: str, root: Path) -> Target:
    if found := _PR_URL.search(text):
        return Target("pr", found[2], repo=found[1])
    # Before the word match: a file may be named like a PR.
    if os.path.isfile(root / text):
        return Target("path", text)
    if found := _PR_WORDS.search(text):
        return Target("pr", found[1])
    if found := _ISSUE_URL.search(text):
        return Target("ticket", found[0])
    if _URL.fullmatch(text):
        return Target("url", text)
    if found := _TICKET.search(text):
        return Target("ticket", found[1] or found[2])
    return Target("text", text)


def resolve_target(words: Sequence[str], *, pr: int | None, local: bool, root: Path) -> Target:
    text = " ".join(words).strip()
    given = [name for name, used in (("freeform text", text), ("--pr", pr is not None), ("--local", local)) if used]
    if len(given) > 1:
        raise TargetError(f"give one target, not {' and '.join(given)}")
    if local:
        return Target("local")
    if pr is not None:
        return Target("pr", str(pr))
    return _freeform(text, root) if text else Target("pr")
