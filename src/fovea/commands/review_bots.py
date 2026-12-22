"""Review-bot provider modules: frontmatter data, enabled-selection, and the `review-bots` JSON command."""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from fovea.adapters.forge import github as forge
from fovea.adapters.worktree import git
from fovea.commands import runtime
from fovea.install import assets
from fovea.settings.resolve import resolve_all

PROVIDERS_DIR = ("assets", "prompts", "providers", "bot")
_REQUEST_METHODS = ("reviewer", "pr_comment", "none")
_IN_FLIGHT_MODES = ("request", "push", "none")
_PROVIDER_KEYS = frozenset(
    {
        "name",
        "label",
        "authors",
        "author_pattern",
        "signoff_patterns",
        "unavailable_patterns",
        "request",
        "rounds",
    }
)
_NAME_RE = re.compile(r"[A-Za-z0-9_-]+")
_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n?(.*)$", re.DOTALL)


class ProviderError(ValueError):
    pass


@dataclass(frozen=True)
class BotProvider:
    name: str
    label: str
    authors: tuple[str, ...]
    author_pattern: str
    signoff_patterns: tuple[str, ...]
    unavailable_patterns: tuple[str, ...]
    request_method: str
    request_handle: str
    request_body: str
    in_flight: str
    text: str

    def payload(self, trigger: str) -> dict[str, Any]:
        request: dict[str, str] = {"method": self.request_method}
        if self.request_handle:
            request["handle"] = self.request_handle
        if self.request_body:
            request["body"] = self.request_body
        return {
            "name": self.name,
            "label": self.label,
            "authors": list(self.authors),
            "author_pattern": self.author_pattern,
            "signoff_patterns": list(self.signoff_patterns),
            "unavailable_patterns": list(self.unavailable_patterns),
            "request": request,
            "rounds": {"unit": "review", "in_flight": self.in_flight},
            "trigger": trigger,
        }


@dataclass(frozen=True)
class ReviewConfig:
    name: str
    reviewer: str
    trigger: str
    request: bool
    provider: BotProvider | None


def _string_list(data: dict[str, Any], field: str, name: str) -> tuple[str, ...]:
    value = data.get(field)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ProviderError(f"{name}: {field} must be a list of strings")
    return tuple(value)


def _pattern_list(data: dict[str, Any], field: str, name: str) -> tuple[str, ...]:
    patterns = _string_list(data, field, name)
    for pattern in patterns:
        if not pattern:
            raise ProviderError(f"{name}: {field} must not contain empty strings")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ProviderError(f"{name}: invalid {field}: {exc}") from exc
    return patterns


def _nonempty_str(data: dict[str, Any], field: str, name: str) -> str:
    value = data.get(field)
    if not isinstance(value, str) or not value:
        raise ProviderError(f"{name}: {field} must be a non-empty string")
    return value


def parse_provider(name: str, text: str) -> BotProvider:
    match = _FRONTMATTER_RE.match(text)
    if match is None:
        raise ProviderError(f"{name}: missing YAML frontmatter")
    try:
        data = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        raise ProviderError(f"{name}: invalid frontmatter: {exc}") from exc
    if not isinstance(data, dict):
        raise ProviderError(f"{name}: frontmatter must be a mapping")
    keys = _PROVIDER_KEYS - set(data)
    extra = set(data) - _PROVIDER_KEYS
    if keys or extra:
        detail = f"missing {sorted(keys)}" if keys else f"unknown {sorted(extra)}"
        raise ProviderError(f"{name}: frontmatter {detail}")
    if data.get("name") != name:
        raise ProviderError(f"{name}: frontmatter name must be {name!r}")
    label = _nonempty_str(data, "label", name)
    authors = _string_list(data, "authors", name)
    if not authors:
        raise ProviderError(f"{name}: authors must not be empty")
    author_pattern = _nonempty_str(data, "author_pattern", name)
    try:
        re.compile(author_pattern)
    except re.error as exc:
        raise ProviderError(f"{name}: invalid author_pattern: {exc}") from exc
    signoff = _pattern_list(data, "signoff_patterns", name)
    unavailable = _pattern_list(data, "unavailable_patterns", name)
    request = data.get("request")
    if not isinstance(request, dict):
        raise ProviderError(f"{name}: request must be a mapping")
    method = request.get("method")
    if method not in _REQUEST_METHODS:
        raise ProviderError(f"{name}: request.method must be one of {list(_REQUEST_METHODS)}")
    handle = body = ""
    allowed_request = {"method"}
    if method == "reviewer":
        allowed_request.add("handle")
        handle = _nonempty_str(request, "handle", name)
    elif method == "pr_comment":
        allowed_request.add("body")
        body = _nonempty_str(request, "body", name)
    if set(request) - allowed_request:
        raise ProviderError(f"{name}: unexpected request keys {sorted(set(request) - allowed_request)}")
    rounds = data.get("rounds")
    if not isinstance(rounds, dict):
        raise ProviderError(f"{name}: rounds must be a mapping")
    if set(rounds) - {"unit", "in_flight"}:
        raise ProviderError(f"{name}: unexpected rounds keys {sorted(set(rounds) - {'unit', 'in_flight'})}")
    if rounds.get("unit") != "review":
        raise ProviderError(f"{name}: rounds.unit must be 'review'")
    in_flight = rounds.get("in_flight")
    if in_flight not in _IN_FLIGHT_MODES:
        raise ProviderError(f"{name}: rounds.in_flight must be one of {list(_IN_FLIGHT_MODES)}")
    return BotProvider(
        name=name,
        label=label,
        authors=authors,
        author_pattern=author_pattern,
        signoff_patterns=signoff,
        unavailable_patterns=unavailable,
        request_method=str(method),
        request_handle=handle,
        request_body=body,
        in_flight=str(in_flight),
        text=match.group(2).strip(),
    )


def provider_path(name: str) -> Path | None:
    if not _NAME_RE.fullmatch(name):
        return None
    path = assets.asset(*PROVIDERS_DIR, f"{name}.md")
    return path if path.is_file() else None


def load_provider(name: str) -> BotProvider | None:
    path = provider_path(name)
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProviderError(f"{name}: cannot read provider module: {exc}") from exc
    return parse_provider(name, text)


def github_reviews(values: dict[str, Any]) -> list[ReviewConfig]:
    names = sorted({k.split(".")[1] for k in values if k.startswith("reviews.") and k.count(".") == 2})
    reviews: list[ReviewConfig] = []
    for name in names:
        if values.get(f"reviews.{name}.source", name) != "github":
            continue
        if values.get(f"reviews.{name}.enabled", True) is False:
            continue
        reviewer = str(values.get(f"reviews.{name}.reviewer", "") or "")
        trigger = str(values.get(f"reviews.{name}.trigger", "request") or "request")
        request = values.get(f"reviews.{name}.request", True) is not False
        provider = None
        if reviewer:
            provider = load_provider(reviewer)
            if provider is None:
                raise ProviderError(f"{name}: unknown review-bot provider {reviewer!r}")
        reviews.append(ReviewConfig(name, reviewer, trigger, request, provider))
    return reviews


def enabled_reviews(values: dict[str, Any]) -> list[ReviewConfig]:
    selected: list[ReviewConfig] = []
    seen: set[str] = set()
    for config in github_reviews(values):
        provider = config.provider
        if provider is not None and provider.name not in seen:
            seen.add(provider.name)
            selected.append(config)
    return selected


def enabled_providers(values: dict[str, Any]) -> list[tuple[BotProvider, str]]:
    out: list[tuple[BotProvider, str]] = []
    for config in enabled_reviews(values):
        if config.provider is not None:
            out.append((config.provider, config.trigger))
    return out


def request_provider(repo: str, number: int, provider: BotProvider, *, cwd: str | None = None) -> bool:
    if provider.request_method == "reviewer":
        forge.request_reviewer(repo, number, provider.request_handle, cwd=cwd)
        return True
    if provider.request_method == "pr_comment":
        forge.post_pr_comment(repo, number, provider.request_body, cwd=cwd)
        return True
    return False


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("review-bots", help="Print enabled review-bot providers as JSON for scripts")
    p.add_argument("--dir", default=".", help="Working directory (default: current)")


def handle(args: argparse.Namespace) -> int:
    cwd = Path(args.dir).resolve()
    if runtime.worktree_of(cwd) is None:
        return runtime.fail(f"{cwd} is not inside a git worktree")
    try:
        values = resolve_all(runtime.settings_for(cwd))
        payload = [provider.payload(trigger) for provider, trigger in enabled_providers(values)]
    except (runtime.BaseRefError, git.GitError, ProviderError) as exc:
        return runtime.fail(str(exc))
    print(json.dumps(payload))
    return 0
