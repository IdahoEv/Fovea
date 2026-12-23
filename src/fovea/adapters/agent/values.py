"""Type checks for data read from an agent: anything of the wrong shape counts as not said."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def obj(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def number(value: Any) -> float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def integer(value: Any) -> int | None:
    found = number(value)
    return None if found is None else int(found)
