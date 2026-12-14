"""Parse git remote URLs into safe `owner/repo` project keys (pure stdlib)."""

from __future__ import annotations

import re

_REPO_KEY_RE = re.compile(r"[^/\\]+(?:/[^/\\]+)+")


def repo_key(url: str) -> str:
    """`owner/repo` (including nested groups) from a remote URL, or "" when unparseable or unsafe."""
    value = url.strip().removesuffix("/").removesuffix(".git")
    if "://" in value:
        rest = value.split("://", 1)[1]
        if "/" not in rest:
            return ""
        host, path = rest.split("/", 1)
    elif ":" in value:
        host, path = value.split(":", 1)
    else:
        return ""
    if not host or "/" in host or not _hostname(host):
        return ""
    if not _REPO_KEY_RE.fullmatch(path) or "." in path.split("/") or ".." in path.split("/"):
        return ""
    return path


def _hostname(authority: str) -> str:
    host = authority.rsplit("@", 1)[-1]
    if host.startswith("["):
        return host.split("]", 1)[0].removeprefix("[")
    return host.split(":", 1)[0]
