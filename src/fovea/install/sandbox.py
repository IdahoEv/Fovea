"""Sandbox write allowlisting: Codex `writable_roots` (TOML) and agy permission grants (JSON lists).

Edits preserve the user's other content; rollback removes only the values install added.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections import Counter
from typing import Any

CODEX_SECTION = "sandbox_workspace_write"
CODEX_KEY = "writable_roots"


class UnusableAllowlistFile(Exception):
    pass


def _get(data: dict[str, Any], dotted: str) -> Any:
    node: Any = data
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _set(data: dict[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    node = data
    for part in parts[:-1]:
        node = node.setdefault(part, {})
        if not isinstance(node, dict):
            raise UnusableAllowlistFile("unexpected structure")
    node[parts[-1]] = value


def json_list_add(text: str, dotted: str, values: list[str]) -> tuple[str, list[str], list[str]]:
    """Append absent values at `dotted`; return (new text, values added, parents created)."""
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as exc:
        raise UnusableAllowlistFile("not plain JSON") from exc
    if not isinstance(data, dict):
        raise UnusableAllowlistFile("not a JSON object")
    current = _get(data, dotted)
    if current is not None and not isinstance(current, list):
        raise UnusableAllowlistFile("unexpected structure")
    if any(not isinstance(v, str) for v in current or []):
        raise UnusableAllowlistFile("existing entries are not strings; edit by hand")
    existing = list(current or [])
    added = [v for v in values if v not in existing]
    if not added:
        return text, [], []
    parts = dotted.split(".")
    created = [".".join(parts[:i]) for i in range(1, len(parts)) if _get(data, ".".join(parts[:i])) is None]
    try:
        _set(data, dotted, [*existing, *added])
    except UnusableAllowlistFile:
        raise
    except (AttributeError, TypeError) as exc:
        raise UnusableAllowlistFile("unexpected structure") from exc
    return json.dumps(data, indent=2) + "\n", added, created


def _without_one_each(current: list[Any], values: list[str]) -> list[Any]:
    """`current` minus one occurrence per entry in `values`, so user duplicates survive rollback."""
    counts = Counter(values)
    remaining: list[Any] = []
    for value in current:
        if counts[value] > 0:
            counts[value] -= 1
        else:
            remaining.append(value)
    return remaining


def json_list_remove(text: str, dotted: str, values: list[str], created_parents: list[str]) -> str:
    """Remove one occurrence per recorded value at `dotted`; drop parents install created when it empties."""
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as exc:
        raise UnusableAllowlistFile("not plain JSON") from exc
    if not isinstance(data, dict):
        raise UnusableAllowlistFile("not a JSON object")
    current = _get(data, dotted)
    if not isinstance(current, list):
        return text
    remaining = _without_one_each(current, values)
    if remaining == current:
        return text
    if remaining:
        _set(data, dotted, remaining)
    else:
        _pop(data, dotted)
        for parent in reversed(created_parents):
            if _get(data, parent) == {}:
                _pop(data, parent)
    return json.dumps(data, indent=2) + "\n"


def _pop(data: dict[str, Any], dotted: str) -> None:
    parts = dotted.split(".")
    node: Any = data
    for part in parts[:-1]:
        if not isinstance(node, dict) or part not in node:
            return
        node = node[part]
    if isinstance(node, dict):
        node.pop(parts[-1], None)


def _toml_data(text: str) -> dict[str, Any]:
    try:
        data = tomllib.loads(text) if text.strip() else {}
    except tomllib.TOMLDecodeError as exc:
        raise UnusableAllowlistFile("not valid TOML") from exc
    if not isinstance(data.get(CODEX_SECTION, {}), dict):
        raise UnusableAllowlistFile("unexpected structure")
    roots = data.get(CODEX_SECTION, {}).get(CODEX_KEY)
    if roots is not None and not isinstance(roots, list):
        raise UnusableAllowlistFile("unexpected structure")
    if roots is not None and any(not isinstance(v, str) for v in roots):
        raise UnusableAllowlistFile("existing entries are not strings; edit by hand")
    return data


def codex_roots(text: str) -> list[str]:
    return [str(v) for v in _toml_data(text).get(CODEX_SECTION, {}).get(CODEX_KEY, [])]


def _toml_array(values: list[str]) -> str:
    return "writable_roots = [" + ", ".join(json.dumps(v) for v in values) + "]"


_SECTION_RE = re.compile(r"^\s*\[\s*[\"']?" + re.escape(CODEX_SECTION) + r"[\"']?\s*\]\s*(#.*)?$", re.M)
_NEXT_SECTION_RE = re.compile(r"^\s*\[", re.M)
_KEY_RE = re.compile(r"^\s*[\"']?" + CODEX_KEY + r"[\"']?\s*=", re.M)


def _array_span(text: str, start: int) -> int:
    """Index just past the `]` closing the array whose `[` is at/after `start`."""
    i = text.index("[", start)
    depth = 0
    quote = ""
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\" and quote == '"':
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "#" :
            end = text.find("\n", i)
            i = len(text) if end == -1 else end
            continue
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise UnusableAllowlistFile("unterminated array")


def _locate(text: str) -> tuple[re.Match[str] | None, re.Match[str] | None, int, int]:
    """(section header, key assignment, section body end, assignment span end)."""
    section = _SECTION_RE.search(text)
    if section is None:
        return None, None, len(text), -1
    nxt = _NEXT_SECTION_RE.search(text, section.end())
    body_end = nxt.start() if nxt else len(text)
    key = _KEY_RE.search(text, section.end(), body_end)
    return section, key, body_end, (_array_span(text, key.start()) if key else -1)


def _strip_comments(text: str) -> str:
    """`text` with `#` comments removed, respecting quoted strings."""
    out: list[str] = []
    quote = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            out.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < len(text):
                out.append(text[i + 1])
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
            out.append(ch)
        elif ch == "#":
            end = text.find("\n", i)
            i = len(text) if end == -1 else end
            continue
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _comments_in(text: str) -> list[str]:
    """`#` comments in `text`, respecting quoted strings."""
    out: list[str] = []
    quote = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\" and quote == '"' and i + 1 < len(text):
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "#":
            end = text.find("\n", i)
            end = len(text) if end == -1 else end
            out.append(text[i:end].rstrip("\r"))
            i = end
            continue
        i += 1
    return out


def _insert_roots(text: str, bracket: int, span_end: int, added: list[str]) -> str:
    """Insert `added` just before the array's closing `]`, preserving comments inside the array."""
    inner = text[bracket + 1 : span_end - 1]
    core = _strip_comments(inner).strip()
    close = span_end - 1
    tokens = ", ".join(json.dumps(v) for v in added)
    if not core:
        insertion = tokens
    elif core.endswith(","):
        insertion = f" {tokens},"
    else:
        insertion = f", {tokens}"
    return text[:close] + insertion + text[close:]


def _remove_root_token(span: str, root: str) -> str:
    """Remove one `"root"` token and an adjacent comma from an array span, keeping comments."""
    token = json.dumps(root)
    idx = span.find(token)
    if idx == -1:
        raise UnusableAllowlistFile("writable_roots entry not found verbatim; edit by hand")
    end = idx + len(token)
    j = end
    while j < len(span) and span[j] in " \t":
        j += 1
    if j < len(span) and span[j] == ",":
        return span[:idx] + span[j + 1 :]
    i = idx - 1
    while i >= 0 and span[i] in " \t":
        i -= 1
    if i >= 0 and span[i] == ",":
        return span[:i] + span[end:]
    return span[:idx] + span[end:]


def codex_roots_add(text: str, roots: list[str]) -> tuple[str, list[str], bool]:
    """Union `roots` into `[sandbox_workspace_write].writable_roots`; return (text, added, created_section)."""
    current = codex_roots(text)
    added = [r for r in roots if r not in current]
    if not added:
        return text, [], False
    merged = [*current, *added]
    section, key, _body_end, span_end = _locate(text)
    if key is not None:
        bracket = text.index("[", key.start())
        new = _insert_roots(text, bracket, span_end, added)
    elif section is not None:
        new = text[: section.end()] + "\n" + _toml_array(merged) + text[section.end() :]
    else:
        sep = "" if not text or text.endswith("\n") else "\n"
        new = text + sep + f"\n[{CODEX_SECTION}]\n" + _toml_array(merged) + "\n"
    if codex_roots(new) != merged:
        raise UnusableAllowlistFile("writable_roots edit did not apply cleanly; edit by hand")
    return new, added, section is None


def codex_roots_remove(text: str, roots: list[str], created_section: bool) -> str:
    """Remove one occurrence per recorded root; drop the assignment (and a created section) when it empties."""
    current = codex_roots(text)
    remaining = [str(r) for r in _without_one_each(current, roots)]
    if remaining == current:
        return text
    section, key, body_end, span_end = _locate(text)
    if key is None or section is None:
        raise UnusableAllowlistFile("writable_roots is defined in a form Fovea cannot edit; remove by hand")
    if remaining:
        bracket = text.index("[", key.start())
        span = text[bracket:span_end]
        present = Counter(current)
        for root, recorded in Counter(roots).items():
            for _ in range(min(recorded, present[root])):
                span = _remove_root_token(span, root)
        new = text[:bracket] + span + text[span_end:]
    else:
        line_end = text.find("\n", span_end)
        line_end = len(text) if line_end == -1 else line_end + 1
        # The (possibly multiline) assignment occupies the lines from key to span end; anything else stays.
        rest = text[section.end() : key.start()] + text[span_end:body_end]
        non_key = [ln for ln in rest.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        span_comments = _comments_in(text[key.start() : span_end])
        has_comments = bool(section.group(1)) or span_comments or any(
            ln.strip().startswith("#") for ln in rest.splitlines()
        )
        if created_section and not non_key and not has_comments:
            new = text[: section.start()] + text[body_end:]
        else:
            tail = text[span_end:line_end]
            trailing_comment = tail.lstrip() if "#" in tail else ""
            kept = "".join(comment + "\n" for comment in span_comments) + trailing_comment
            new = text[: key.start()] + kept + text[line_end:]
    if codex_roots(new) != remaining:
        raise UnusableAllowlistFile("writable_roots edit did not apply cleanly; edit by hand")
    return new
