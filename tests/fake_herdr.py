"""A stand-in for `hc` and `herdr-app`, holding the shared layout document the apps read."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from fovea.adapters import exec as ex


@dataclass
class FakeHerdr:
    window: bool = False
    core: bool = True
    run_error: str = ""
    doc_error: str = ""
    conflicts: int = 0
    doc: Any = field(default_factory=lambda: {"spaces": []})
    version: int = 1
    calls: list[list[str]] = field(default_factory=list)

    def __call__(self, argv: list[str], **kwargs: Any) -> ex.CommandResult:
        self.calls.append(argv)
        if argv[0] == "herdr-app":
            return _result(0 if self.window else 1)
        if not self.core:
            raise FileNotFoundError("hc")
        if argv[1:3] == ["server", "status"]:
            return _result(0, json.dumps({"core": {"id": "core-1"}}))
        if argv[1] == "run":
            if self.run_error:
                return _result(1, stderr=self.run_error)
            return _result(0, json.dumps({"address": "t5"}))
        if argv[1] == "connect":
            return _result(0, json.dumps(self._rpc(json.loads(kwargs["input_text"]))) + "\n")
        return _result(0)

    def _rpc(self, request: dict[str, Any]) -> dict[str, Any]:
        if self.doc_error:
            return {"id": 1, "error": {"message": self.doc_error}}
        if request["method"] == "doc.get":
            return {"id": 1, "result": {"value": json.loads(json.dumps(self.doc)), "version": self.version}}
        if self.conflicts or request["params"]["version"] != self.version:
            self.conflicts = max(0, self.conflicts - 1)
            self.version += 1
            return {"id": 1, "error": {"message": "version_mismatch"}}
        self.doc = request["params"]["value"]
        self.version += 1
        return {"id": 1, "result": {"version": self.version}}

    def ran(self, *head: str) -> list[list[str]]:
        return [call for call in self.calls if call[: len(head)] == list(head)]


def _result(returncode: int, stdout: str = "", stderr: str = "") -> ex.CommandResult:
    return ex.CommandResult(returncode=returncode, stdout=stdout, stderr=stderr)
