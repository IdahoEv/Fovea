"""`fovea prompt <command|kickoff>`: step 1 of every command and kickoff — identify and reconcile the
calling session, enforce the command's agent features, and print the rules, providers and settings."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from fovea.adapters.worktree import git
from fovea.commands import review_bots, runtime
from fovea.install import assets
from fovea.install import opencode as oc
from fovea.lifecycle import handoff as handoff_lc
from fovea.lifecycle import lead
from fovea.lifecycle import session as session_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.record import query
from fovea.record.schema import RecordError
from fovea.settings.resolve import resolve_all

DELIVERY_COMMANDS = frozenset(
    {
        "review-cycle",
        "review-round",
        "local-review-cycle",
        "local-review-round",
        "github-review-cycle",
        "github-review-round",
        "open-pr",
        "github-review-comments",
        "sync",
        "merge",
        "finalize",
        "land",
    }
)
EXIT_MISSING_FEATURE = 2


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("prompt", help="Step 1 of every command: session, rules, providers, settings")
    p.add_argument("command_name", metavar="command", help="Command name (e.g. start, open-pr) or kickoff")
    runtime.add_session_args(p)


def available_features(tool: str) -> tuple[set[str], dict[str, str]]:
    """(features the tool has now, reasons for configurable features it lacks)."""
    have: set[str] = set()
    missing_reason: dict[str, str] = {}
    for name, spec in assets.features().items():
        if tool in spec.get("agents", []):
            have.add(name)
            continue
        configurable = spec.get("configurable", {})
        if tool == "opencode" and "opencode" in configurable:
            gaps = oc.delegation_gaps(oc.read_config(oc.config_dir()))
            if gaps:
                missing_reason[name] = "OpenCode needs " + " and ".join(gaps) + " (run `fovea install`)"
            else:
                have.add(name)
    return have, missing_reason


def capability_report(name: str, spec: dict[str, Any], tool: str) -> tuple[list[str], list[str]]:
    """(errors that stop the command, notices for optional fallbacks)."""
    supported = [*spec.get("agents", []), *spec.get("agents_m1b", [])]
    if tool not in supported:
        return [f"/{name} is not available on {tool} (supported: {', '.join(supported)})"], []
    have, reasons = available_features(tool)
    features = assets.features()
    errors = [
        f"/{name} requires `{feature}`, which {tool} lacks" + (f": {reasons[feature]}" if feature in reasons else "")
        for feature in spec.get("required", [])
        if feature not in have
    ]
    notices = [
        f"notice: `{feature}` is unavailable on {tool}; fallback: {features.get(feature, {}).get('fallback', 'none')}"
        for feature in spec.get("optional", [])
        if feature not in have
    ]
    return errors, notices


def _matches(key: str, prefixes: list[str]) -> bool:
    return any(key == p or key.startswith(p + ".") for p in prefixes)


def _format(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return str(value)


_SAFE_NAME = re.compile(r"[A-Za-z0-9_-]+")
_REVIEW_KEY = re.compile(r"^reviews\.([A-Za-z0-9_-]+)\.")


def _review_source(name: str, values: dict[str, Any]) -> str:
    key = f"reviews.{name}.source"
    if key in values:
        return str(values[key])
    return name if name in ("local", "github", "human") else ""


def provider_sections(spec: dict[str, Any], values: dict[str, Any]) -> list[str]:
    sections: list[str] = []
    providers = spec.get("providers", [])
    if "tracker" in providers:
        tracker = str(values.get("tracker.provider") or "github")
        if not _SAFE_NAME.fullmatch(tracker):
            tracker = "github"
        path = assets.asset("assets", "prompts", "providers", "tracker", f"{tracker}.md")
        if path.is_file():
            sections.append(path.read_text(encoding="utf-8").strip())
    if "bot" in providers:
        for bot, _trigger in review_bots.enabled_providers(values):
            sections.append(bot.text)
    return sections


def source_line() -> str:
    clone = assets.clone_root()
    facts = git.repo_facts(clone)
    if facts is None:
        return f"fovea: {clone} (not a git checkout)"
    sha = git.head_sha(clone)
    return f"fovea: {facts.repo or clone.name}@{sha} ({'dirty' if facts.dirty else 'clean'})"


def _workstream_lines(directory: Path) -> list[str]:
    worktree = runtime.worktree_of(directory)
    if worktree is None:
        return []
    try:
        read = query.read_workstream(worktree)
    except query.UnreadableRecord as exc:
        return [f"workstream: unreadable ({exc.reason})"]
    if read is None:
        return []
    rec = read.record
    tickets = ", ".join(f"{t.get('provider')}#{t.get('id')}" for t in rec.get("tickets", []))
    return [
        f"workstream: {rec.get('id') or '(legacy, converts on first write)'} — {rec.get('slug', '')}",
        f"stage: {rec.get('stage', '')}; branch: {rec.get('branch', '')}" + (f"; tickets: {tickets}" if tickets else ""),
    ]


def handle(args: argparse.Namespace) -> int:
    name = str(args.command_name)
    registry = assets.commands()
    spec = registry.get(name)
    if spec is None:
        return runtime.fail(f"unknown command {name!r}; known: {', '.join(sorted(registry))}")
    directory = Path(args.dir).resolve()
    env = runtime.lifecycle_env(directory)
    try:
        resolution = runtime.resolve_session(args, env)
        result = session_lc.reconcile(resolution.record["id"], env=env, clear_attention=True)
    except session_lc.CallingSessionError as exc:
        return runtime.fail(str(exc))
    except RecordError as exc:
        return runtime.fail(str(exc))
    record = result.record
    tool = str(record.get("tool", ""))
    out: list[str] = [f"session_id: {record['id']}", *result.messages]
    if name == "kickoff" and (accepted := handoff_lc.accept(str(record["id"]), env=env)):
        record = query.read_session(str(record["id"]), env.state_root) or record
        out[1] = session_lc.role_line(record)
        out.append(accepted)

    worktree = runtime.worktree_of(directory)
    if name in DELIVERY_COMMANDS and not record.get("workstream_id") and worktree is not None:
        try:
            ws_record = workstream_lc.ensure_v0(worktree, env=env)
        except (query.UnreadableRecord, RecordError) as exc:
            reason = exc.reason if isinstance(exc, query.UnreadableRecord) else str(exc)
            out.append(f"lead-check: unreadable ({reason})")
            ws_record = None
        if ws_record is not None and ws_record.get("id"):
            check = lead.check(
                ws_record["id"],
                caller_session_id=record["id"],
                running_check=runtime.running_check(record["id"]),
                env=env,
            )
            if check.outcome == "took":
                refreshed = query.read_session(record["id"], env.state_root)
                if refreshed is not None:
                    record = refreshed
                    out[1] = session_lc.role_line(record)
            out.append(f"lead-check: {check.outcome}" + (f" — {check.message}" if check.message else ""))

    errors, notices = capability_report(name, spec, tool)
    if errors:
        print("\n".join(out))
        for error in errors:
            runtime.fail(error, EXIT_MISSING_FEATURE)
        return EXIT_MISSING_FEATURE

    ctx = runtime.settings_for(directory, calling_tool=tool)
    values = resolve_all(ctx)
    claims = {
        "governor": record.get("purpose_source") != "user",
        # Run inside other work, a walkthrough leaves that session's purpose alone.
        "walkthrough": not record.get("purpose"),
    }
    if claims.get(name):
        try:
            record = session_lc.set_purpose(str(record["id"]), name, source="agent", env=env)
        except (RecordError, query.UnreadableRecord) as exc:
            return runtime.fail(str(exc))
        out[1] = session_lc.role_line(record)
    out.append(source_line())
    if name == "kickoff":
        out.extend(_workstream_lines(directory))
        if not record.get("workstream_id") and worktree is not None:
            try:
                ws = query.read_workstream(worktree)
            except query.UnreadableRecord:
                ws = None
            if ws is not None:
                out.append(
                    f"action required: link as lead with `fovea takeover --here --session {record['id']}` "
                    "before requesting plan approval"
                )
    out.extend(notices)
    out += ["", assets.read_prompt("session-rules.md").strip()]
    try:
        sections = provider_sections(spec, values)
    except review_bots.ProviderError as exc:
        return runtime.fail(str(exc))
    for section in sections:
        out += ["", section]
    for fragment in spec.get("defaults", []):
        out += ["", assets.read_prompt("defaults", f"{fragment}.md").strip()]
    prefixes = [str(p) for p in spec.get("settings", [])]
    shown = {k: v for k, v in sorted(values.items()) if _matches(k, prefixes)}
    if "bot" in spec.get("providers", []):
        for key, value in values.items():
            match = _REVIEW_KEY.match(key)
            if match is not None and _review_source(match.group(1), values) == "github":
                shown[key] = value
        shown = dict(sorted(shown.items()))
    if shown:
        out += ["", f"## Settings for /{name}", ""]
        out += [f"- `{k}`: {_format(v)}" for k, v in shown.items()]
    if tool != "claude":
        adapter = assets.asset("assets", "prompts", "backends", f"{tool}.md")
        if adapter.is_file():
            out += ["", f"Backend adapter: `{adapter}` — apply its run protocol and construct map to every Claude construct."]
    print("\n".join(out))
    return 0
