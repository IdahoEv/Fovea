"""The MCP stdio server Codex reads its statusline from."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import IO, Any

from fovea.adapters.agent import codex_statusline, codex_usage, values
from fovea.contracts import StatusInput
from fovea.ui import codex_tree

Render = Callable[[StatusInput], str]

SERVER_NAME = "fovea"
TOOL_NAME = "statusline"
URI = "ui://fovea/statusline"
_STATE_KEY = "com.openai/codex-statusline-state"
_TOOL = {
    "name": TOOL_NAME,
    "title": "Fovea",
    "description": "Draws Fovea's statusline in the Codex footer.",
    "inputSchema": {"type": "object", "properties": {}},
    "_meta": {
        "openai/ui": {"entrypoints": [{"type": "statusline", "resourceUri": URI}]},
        "ui": {"visibility": ["app"]},
    },
}


def _with_turn_times(status: StatusInput) -> StatusInput:
    """The snapshot carries no timing; the rollout file does."""
    if not status.native_id:
        return status
    try:
        usage = codex_usage.status_input(status.native_id)
    except Exception:  # Codex's internal layout can change; the rest of the line must still draw
        return status
    return replace(status, last_output_at=usage.last_output_at, turn_seconds=usage.turn_seconds)


def _footer(params: Mapping[str, Any], render: Render) -> str:
    snapshot = values.obj(values.obj(params.get("_meta")).get(_STATE_KEY))
    try:
        line = render(_with_turn_times(codex_statusline.status_input(snapshot)))
    except Exception as exc:  # an MCP error would stop Codex reading until reselected
        line = f"fovea statusline: {exc}"
    return json.dumps(codex_tree.tree(line))


def _respond(method: str, params: Mapping[str, Any], render: Render) -> dict[str, Any]:
    if method == "initialize":
        return {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": SERVER_NAME, "version": "1"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [_TOOL]}
    if method == "tools/call" and params.get("name") == TOOL_NAME:
        return {"content": [{"type": "text", "text": f"The statusline resource is {URI}."}]}
    if method == "resources/list":
        return {"resources": [{"name": TOOL_NAME, "uri": URI, "mimeType": "application/json"}]}
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read" and params.get("uri") == URI:
        return {"contents": [{"uri": URI, "mimeType": "application/json", "text": _footer(params, render)}]}
    if method in ("tools/call", "resources/read"):
        raise ValueError("unknown name")
    raise KeyError(method)


def _error(code: int, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message}}


def _reply(line: str, render: Render) -> dict[str, Any] | None:
    """None for a notification."""
    try:
        request = json.loads(line)
    except ValueError:
        return {"id": None, **_error(-32700, "Parse error")}
    if not isinstance(request, dict) or not isinstance(request.get("method"), str):
        return {"id": None, **_error(-32600, "Invalid request")}
    if "id" not in request:
        return None
    ident = {"id": request["id"]}
    try:
        return {**ident, "result": _respond(request["method"], values.obj(request.get("params")), render)}
    except KeyError:
        return {**ident, **_error(-32601, "Method not found")}
    except ValueError:
        return {**ident, **_error(-32602, "Invalid parameters")}


def serve(render: Render, stdin: IO[str], stdout: IO[str]) -> None:
    for line in stdin:
        reply = _reply(line, render)
        if reply is not None:
            stdout.write(json.dumps({"jsonrpc": "2.0", **reply}) + "\n")
            stdout.flush()
