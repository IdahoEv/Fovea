"""Render display templates from formatted values supplied by the caller."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from typing import Literal

_DELIMITER = re.compile(r"[{}()]")
_REFERENCE = re.compile(
    r"(?P<key>[a-zA-Z_][\w-]*(?:\.[a-zA-Z_][\w-]*)?)"
    r"(?P<arrow>[<>]?)(?P<optional>\?)?(?:\|(?P<fallback>[^{}]*))?",
    re.ASCII,
)
_ELLIPSIS = "…"


class TemplateSyntaxError(ValueError):
    """A malformed template with a one-based character position."""

    def __init__(self, message: str, offset: int) -> None:
        self.position = offset + 1
        super().__init__(f"{message} at position {self.position}")


@dataclass(frozen=True)
class TemplateValue:
    """Preformatted text and its quality, with None indicating unavailable."""

    text: str | None
    unavailable: str = ""
    quality: Literal["reported", "estimated", "lower_bound"] = "reported"
    stale: bool = False


@dataclass(frozen=True)
class _Field:
    index: int
    key: str
    arrow: str
    optional: bool
    fallback: str | None

    def render(self, value: TemplateValue) -> str:
        if value.text is None:
            if self.fallback is None:
                return value.unavailable
            return self.fallback or "NA"
        text = value.text
        if not text:
            return ""
        if value.quality == "estimated":
            text = f"~{text}"
        elif value.quality == "lower_bound":
            text = f"≥{text} (incomplete)"
        return f"{text} (stale)" if value.stale else text


class _Group(Enum):
    OPEN = auto()
    CLOSE = auto()


type _Part = str | _Field | _Group
type _Measure = Callable[[str], int]


def _parse_entry(template: str, fields: list[_Field]) -> list[_Part]:
    parts: list[_Part] = []
    groups: list[int] = []
    offset = 0
    while match := _DELIMITER.search(template, offset):
        start = match.start()
        if start > offset:
            parts.append(template[offset:start])
        offset = match.end()
        match match.group():
            case "{":
                end = template.find("}", offset)
                if end < 0:
                    raise TemplateSyntaxError("unclosed field", start)
                reference = _REFERENCE.fullmatch(template, offset, end)
                if reference is None:
                    raise TemplateSyntaxError("invalid field", start)
                field = _Field(
                    len(fields), reference["key"], reference["arrow"],
                    reference["optional"] is not None, reference["fallback"],
                )
                fields.append(field)
                parts.append(field)
                offset = end + 1
            case "(":
                groups.append(start)
                parts.append(_Group.OPEN)
            case ")":
                if not groups:
                    raise TemplateSyntaxError("unexpected closing parenthesis", start)
                groups.pop()
                parts.append(_Group.CLOSE)
            case "}":
                raise TemplateSyntaxError("unexpected closing brace", start)
    if groups:
        raise TemplateSyntaxError("unclosed group", groups[-1])
    parts.append(template[offset:])
    return parts


def _render_entry(parts: Sequence[_Part], texts: Sequence[str], *, grouped: bool) -> str:
    output: list[str] = []
    groups: list[tuple[int, int, int]] = []
    seen = visible = 0
    for part in parts:
        if isinstance(part, str):
            output.append(part)
        elif isinstance(part, _Field):
            text = texts[part.index]
            seen += 1
            visible += bool(text)
            output.append(text)
        elif part is _Group.OPEN:
            groups.append((len(output), seen, visible))
        else:
            start, prev_seen, prev_visible = groups.pop()
            if seen > prev_seen and visible == prev_visible:
                del output[start:]
    if grouped and seen and not visible:
        return ""
    return "".join(output)


def _shortened(text: str, kept: int, arrow: str) -> str:
    if arrow == "<":
        return text[:kept] + _ELLIPSIS
    return _ELLIPSIS + text[len(text) - kept:]


def _shorten_field(
    field: _Field,
    texts: list[str],
    render: Callable[[], str],
    width: int,
    measure: _Measure,
    current: str,
) -> str:
    original = texts[field.index]
    if not original:
        return current
    if measure is len:
        if len(original) == 1:
            return current
        kept = max(0, len(original) - (len(current) - width) - 1)
        texts[field.index] = _shortened(original, kept, field.arrow)
        return render()

    best_text = original
    best_line = current
    best_width = measure(current)
    for kept in range(len(original) - 1, -1, -1):
        texts[field.index] = _shortened(original, kept, field.arrow)
        candidate = render()
        candidate_width = measure(candidate)
        if candidate_width <= width:
            return candidate
        if candidate_width < best_width:
            best_text, best_line = texts[field.index], candidate
            best_width = candidate_width
    texts[field.index] = best_text
    return best_line


def render_line(
    template: str | Sequence[str],
    values: Mapping[str, TemplateValue],
    *,
    separator: str = " ",
    width: int | None = None,
    measure: _Measure = len,
) -> str:
    """Render a line with values keyed by item or item.format and an optional width budget."""
    if width is not None and width < 0:
        raise ValueError("width must be nonnegative")
    grouped = not isinstance(template, str)
    fields: list[_Field] = []
    templates = (template,) if isinstance(template, str) else template
    entries = [_parse_entry(entry, fields) for entry in templates]
    missing = TemplateValue(None)
    texts = [field.render(values.get(field.key, missing)) for field in fields]

    def render() -> str:
        return separator.join(filter(None, (_render_entry(entry, texts, grouped=grouped) for entry in entries)))

    line = render()
    if width is None or measure(line) <= width:
        return line

    for field in reversed(fields):
        if field.arrow:
            line = _shorten_field(field, texts, render, width, measure, line)
            if measure(line) <= width:
                return line
    for field in reversed(fields):
        if field.optional and texts[field.index]:
            texts[field.index] = ""
            line = render()
            if measure(line) <= width:
                return line
    if measure is len:
        return line[:width]
    return next((line[:end] for end in range(len(line) - 1, 0, -1) if measure(line[:end]) <= width), "")
