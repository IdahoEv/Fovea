"""Shortcut stories through the REST API v3."""

from __future__ import annotations

import http.client
import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any, NoReturn

from fovea.adapters.tracker import TrackerError, Unsupported
from fovea.contracts import TicketFact

PROVIDER = "shortcut"
API_ROOT = "https://api.app.shortcut.com/api/v3"
TOKEN_VAR = "SHORTCUT_API_TOKEN"
STATE_SETTING = "tracker.shortcut.in_progress_state"
_REF_RE = re.compile(r"(?:sc-?)?([0-9]+)", re.IGNORECASE)

Sender = Callable[..., tuple[int, str]]


def _send(method: str, path: str, token: str, body: Any = None) -> tuple[int, str]:
    request = urllib.request.Request(
        API_ROOT + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Shortcut-Token": token, "Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def _call(method: str, path: str, *, send: Sender | None, body: Any = None) -> dict[str, Any]:
    token = os.environ.get(TOKEN_VAR, "").strip()
    if not token:
        raise TrackerError(f"set {TOKEN_VAR} to a Shortcut API token")
    try:
        status, text = (send or _send)(method, path, token, body)
    except (OSError, http.client.HTTPException) as exc:
        raise TrackerError(f"cannot reach Shortcut: {exc}") from exc
    if status in (401, 403):
        raise TrackerError(f"Shortcut rejected {TOKEN_VAR} (HTTP {status})")
    if status == 404:
        raise TrackerError(f"Shortcut {path} not found")
    if not 200 <= status < 300:
        raise TrackerError(f"Shortcut {method} {path} failed: HTTP {status} {text.strip()[:200]}")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise TrackerError(f"Shortcut {path} returned malformed output: {exc}") from exc
    if not isinstance(data, dict):
        raise TrackerError(f"Shortcut {path} returned malformed output")
    return data


def _story_id(ref: str) -> str:
    match = _REF_RE.fullmatch(ref)
    if not match:
        raise TrackerError(f"{ref!r} is not a Shortcut story id (74618, sc74618 or sc-74618)")
    return match.group(1)


def _story_and_states(number: str, send: Sender | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    story = _call("GET", f"/stories/{number}", send=send)
    try:
        workflow = _call("GET", f"/workflows/{int(story['workflow_id'])}", send=send)
        states = [
            {"id": int(s["id"]), "name": str(s["name"]), "position": int(s["position"])} for s in workflow["states"]
        ]
    except (KeyError, TypeError, ValueError) as exc:
        raise TrackerError(f"Shortcut story {number} returned malformed output: {exc!r}") from exc
    return story, states


def fetch(repo: str, ref: str, *, send: Sender | None = None, cwd: str | None = None) -> TicketFact:
    number = _story_id(ref)
    story, states = _story_and_states(number, send)
    estimate = story.get("estimate")
    return TicketFact(
        provider=PROVIDER,
        id=number,
        url=str(story.get("app_url") or ""),
        title=str(story.get("name") or ""),
        body=str(story.get("description") or ""),
        state=next((s["name"] for s in states if s["id"] == story.get("workflow_state_id")), ""),
        type=str(story.get("story_type") or ""),
        labels=tuple(str(label.get("name", "")) for label in story.get("labels") or [] if isinstance(label, dict)),
        estimate="" if estimate is None else str(estimate),
    )


def mark_in_progress(
    repo: str, number: str, branch: str, *, state: str = "", send: Sender | None = None, cwd: str | None = None
) -> None:
    if not state:
        raise TrackerError(f"{STATE_SETTING} is not set")
    story, states = _story_and_states(number, send)
    target = next((s for s in states if s["name"].casefold() == state.casefold()), None)
    if target is None:
        raise TrackerError(f"{STATE_SETTING}: the story's workflow has no state {state!r}")
    current = next((s for s in states if s["id"] == story.get("workflow_state_id")), None)
    if current == target:
        return
    # A relaunch must not drag a story back out of review or done.
    if current and current["position"] > target["position"]:
        raise TrackerError(f"already in {current['name']!r}; not moved back to {target['name']!r}")
    _call("PUT", f"/stories/{number}", send=send, body={"workflow_state_id": target["id"]})


def describe_refs(ids: Sequence[str]) -> str:
    noun = "stories" if len(ids) > 1 else "story"
    return f"Shortcut {noun} {', '.join('sc' + i for i in ids)}"


def _no_listing() -> NoReturn:
    raise Unsupported(f"provider '{PROVIDER}' cannot list or create issues")


def list_issues(state: str, limit: int, *, cwd: str | None = None) -> dict[str, Any]:
    _no_listing()


def create_issue(title: str, body: str, labels: Sequence[str] = (), *, cwd: str | None = None) -> dict[str, Any]:
    _no_listing()
