"""Render display templates from formatted values supplied by the caller."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from itertools import groupby
from typing import Literal

_DELIMITER = re.compile(r"[{}()]")
_LITERAL = re.compile(r"\s+|\S+")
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
class _DisplayValue:
    text: str = ""
    prefix: str = ""
    suffix: str = ""

    def decorate(self, text: str) -> str:
        return self.prefix + text + self.suffix


@dataclass(frozen=True)
class _Field:
    index: int
    key: str
    arrow: str
    optional: bool
    fallback: str | None

    def resolve(self, value: TemplateValue) -> _DisplayValue:
        if value.text is None:
            fallback = value.unavailable if self.fallback is None else self.fallback or "NA"
            return _DisplayValue(fallback)
        if not value.text:
            return _DisplayValue()
        prefix = suffix = ""
        if value.quality == "estimated":
            prefix = "~"
        elif value.quality == "lower_bound":
            prefix, suffix = "≥", " (incomplete)"
        if value.stale:
            suffix += " (stale)"
        return _DisplayValue(value.text, prefix, suffix)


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
            parts.extend(_LITERAL.findall(template, offset, start))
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
    parts.extend(_LITERAL.findall(template, offset))
    return parts


def _join_parts(parts: Sequence[str | None]) -> str:
    output: list[str] = []
    end = 0
    for whitespace, segments in groupby(parts, lambda part: part is None or part.isspace()):
        run = list(segments)
        end += len(run)
        text = [part for part in run if part is not None]
        if whitespace and len(text) < len(run):
            if output and end < len(parts):
                output.extend(text[:1])
        else:
            output.extend(text)
    return "".join(output)


def _render_entry(parts: Sequence[_Part], texts: Sequence[str], *, grouped: bool) -> str:
    output: list[str | None] = []
    groups: list[tuple[int, int, int]] = []
    seen = visible = 0
    for part in parts:
        if isinstance(part, str):
            output.append(part)
        elif isinstance(part, _Field):
            text = texts[part.index]
            seen += 1
            visible += bool(text)
            output.append(text or None)
        elif part is _Group.OPEN:
            groups.append((len(output), seen, visible))
        else:
            start, prev_seen, prev_visible = groups.pop()
            if seen > prev_seen and visible == prev_visible:
                del output[start:]
                output.append(None)
    if grouped and seen and not visible:
        return ""
    return _join_parts(output)


def _shortened(text: str, kept: int, arrow: str) -> str:
    if arrow == "<":
        return text[:kept] + _ELLIPSIS
    return _ELLIPSIS + text[len(text) - kept:]


def _longest_fit(upper: int, fits: Callable[[int], bool]) -> int:
    lower = 0
    while lower < upper:
        middle = (lower + upper + 1) // 2
        if fits(middle):
            lower = middle
        else:
            upper = middle - 1
    return lower


def _shorten_field(
    field: _Field,
    value: _DisplayValue,
    texts: list[str],
    render: Callable[[], str],
    width: int,
    measure: _Measure,
    current: str,
) -> str:
    original = value.text
    if not original:
        return current

    def render_shortened(kept: int) -> str:
        texts[field.index] = value.decorate(_shortened(original, kept, field.arrow))
        return render()

    if measure is len:
        if len(original) == 1:
            return current
        kept = max(0, len(original) - (len(current) - width) - 1)
        return render_shortened(kept)

    shortest = render_shortened(0)
    shortest_width = measure(shortest)
    if shortest_width <= width:
        kept = _longest_fit(len(original) - 1, lambda kept: measure(render_shortened(kept)) <= width)
        return render_shortened(kept)
    if shortest_width < measure(current):
        return shortest
    texts[field.index] = value.decorate(original)
    return current


def render_line(
    template: str | Sequence[str],
    values: Mapping[str, TemplateValue],
    *,
    separator: str = " ",
    width: int | None = None,
    measure: _Measure = len,
) -> str:
    """Render item or item.format values. A width measure should grow monotonically."""
    if width is not None and width < 0:
        raise ValueError("width must be nonnegative")
    grouped = not isinstance(template, str)
    fields: list[_Field] = []
    templates = (template,) if isinstance(template, str) else template
    entries = [_parse_entry(entry, fields) for entry in templates]
    missing = TemplateValue(None)
    display_values = [field.resolve(values.get(field.key, missing)) for field in fields]
    texts = [value.decorate(value.text) for value in display_values]

    def render() -> str:
        return separator.join(filter(None, (_render_entry(entry, texts, grouped=grouped) for entry in entries)))

    line = render()
    if width is None or measure(line) <= width:
        return line

    for field in reversed(fields):
        if field.arrow:
            line = _shorten_field(field, display_values[field.index], texts, render, width, measure, line)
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
    end = _longest_fit(len(line) - 1, lambda end: measure(line[:end]) <= width)
    return line[:end]
