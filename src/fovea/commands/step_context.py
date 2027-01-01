"""What a step's instructions are filled from."""

from __future__ import annotations

from dataclasses import dataclass
from string import Template
from typing import Any

from fovea.install import assets


@dataclass(frozen=True)
class StepContext:
    session: str
    ref: str
    ticket_ids: tuple[str, ...]
    values: dict[str, Any]
    cycle: str
    done: tuple[str, ...]
    heads: dict[str, str]

    def source_of(self, review: str) -> str:
        return str(self.values.get(f"reviews.{review}.source", review))


def fill(name: str, **fields: object) -> str:
    text = assets.read_prompt("steps", f"{name}.md").strip()
    return Template(text).safe_substitute({k: str(v) for k, v in fields.items()})
