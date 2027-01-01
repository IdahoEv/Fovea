"""What a step's instructions are filled from."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from string import Template
from typing import Any

from fovea.adapters.tracker import TrackerError, for_provider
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
    run: Mapping[str, Any] = field(default_factory=dict)

    def source_of(self, review: str) -> str:
        return str(self.values.get(f"reviews.{review}.source", review))

    @property
    def run_mode(self) -> str:
        return str(self.run.get("mode") or "default")

    @property
    def run_unattended(self) -> bool:
        return bool(self.run.get("unattended", False))

    @property
    def run_narrow(self) -> bool:
        return bool(self.run.get("narrow", False))

    @property
    def run_base(self) -> str:
        return str(self.run.get("base") or "")

    @property
    def run_allow_request(self) -> bool:
        return bool(self.run.get("allow_request", True))


def describe_ref(record: Mapping[str, Any] | None) -> str:
    if not record:
        return "this branch's changes"
    tickets = record.get("tickets", [])
    if not tickets:
        return "this workstream's task"
    try:
        return str(for_provider(str(tickets[0]["provider"])).describe_refs([str(t["id"]) for t in tickets]))
    except TrackerError:
        return ", ".join(str(t["id"]) for t in tickets)


def fill(name: str, **fields: object) -> str:
    text = assets.read_prompt("steps", f"{name}.md").strip()
    return Template(text).safe_substitute({k: str(v) for k, v in fields.items()})
