"""`fovea template preview`: render a display template and say why each missing value is missing."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from fovea.commands import pr_cache, runtime, targets
from fovea.lifecycle import session as session_lc
from fovea.record import query
from fovea.record.query import HostState, WorkstreamEntry
from fovea.record.schema import RecordError, utc_now
from fovea.settings.layers import SettingsContext
from fovea.settings.resolve import resolve, resolve_all
from fovea.ui import templates, values, view

DEFAULT_SCREEN = "simple_list"

Line = str | Sequence[str]


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("template", help="Display templates")
    sub = p.add_subparsers(dest="template_cmd", required=True)
    preview = sub.add_parser("preview", help="Render a template and explain each missing value")
    preview.add_argument(
        "template", nargs="?", default=DEFAULT_SCREEN,
        help=f"A screen name under ui.templates, or a template containing {{items}} (default: {DEFAULT_SCREEN})",
    )
    preview.add_argument("id", nargs="?", default="", help="Entry to preview (default: where you are)")
    preview.add_argument("--sample", action="store_true", help="Use sample data")
    preview.add_argument("--width", type=int, default=None, help="Fit each line to this width")
    runtime.add_session_args(preview)


def _layout(name: str, ctx: SettingsContext) -> tuple[list[Line], str]:
    """A template's lines and the separator between a line's entries."""
    if "{" in name:
        return [name], " "
    spec: Any = resolve(f"ui.templates.{name}", ctx)
    if spec is None:
        prefix = "ui.templates."
        known = sorted(k.removeprefix(prefix) for k in resolve_all(ctx) if k.startswith(prefix))
        raise ValueError(f"no template named {name!r}; configured: {', '.join(known) or 'none'}")
    if isinstance(spec, str | list):
        return [spec], " "
    lines = spec.get("lines")
    if not isinstance(lines, list):
        raise ValueError(f"ui.templates.{name} needs a 'lines' list")
    return lines, str(spec.get("separator", " "))


def _workstream_items(entry: WorkstreamEntry, host: HostState, now: str) -> values.Items:
    if entry.record is None or entry.status != "ok":
        raise ValueError(f"{entry.id} is {entry.status}: {entry.reason}")
    linked = [s for s in host.sessions if s.get("workstream_id") == entry.id]
    check = runtime.running_check()
    running = {str(s.get("id")): check(s) for s in linked}
    ctx = runtime.settings_for(entry.path)
    pr_entry = pr_cache.entries(pr_cache.targets(HostState(sessions=(), workstreams=(entry,)))).get(entry.id)
    row = view.workstream_row(
        entry, linked, running, ctx, now, pr_entry, pr_cache.repo_slug_of(entry.path),
        readings=host.readings, settings_fallback=ctx,
    )
    return values.workstream_items(row, entry.record, ctx, pr_entry, now)


def _session_items(
    session: dict[str, Any], now: str, reading: dict[str, Any] | None = None,
    ctx: SettingsContext | None = None,
) -> values.Items:
    row = view.helper_row(session, runtime.running_check()(session), now, reading=reading, ctx=ctx)
    if session.get("role") != "helper":
        row = replace(row, kind="standalone", glyph=view.GLYPHS["standalone"])
    return values.session_items(row, session, now)


def _live_items(args: argparse.Namespace) -> tuple[values.Items, str] | None:
    """The entry's items and the folder whose settings name its screen templates."""
    host = query.load_host()
    target = targets.resolve(args.id, host, targets.settings_by_workstream(host), args)
    if target is None:
        if args.id:
            raise ValueError(f"no workstream or session found for {args.id}")
        return None
    kind, obj = target
    if kind == "session" and obj.get("role") == "lead":
        entry = next((w for w in host.workstreams if w.id == obj.get("workstream_id")), None)
        if entry is not None:
            kind, obj = "workstream", entry
    now = utc_now()
    if kind == "workstream":
        return _workstream_items(obj, host, now), obj.path
    folder = str(obj.get("cwd") or args.dir)
    return (
        _session_items(obj, now, host.readings.get(str(obj.get("id", ""))), runtime.settings_for(folder)),
        folder,
    )


def _missing(lines: list[Line], items: values.Items) -> list[str]:
    out: dict[str, str] = {}
    for field in (f for line in lines for f in templates.template_fields(line)):
        item = items.get(field.key)
        if item is None:
            reason, value = "no such item or format", templates.TemplateValue(None)
        else:
            reason, value = item.reason, item.value
        if value.text:
            continue
        if value.text == "":
            shown = "hidden"
        else:
            text = value.unavailable if field.fallback is None else field.fallback or "NA"
            shown = f"shows {text or 'nothing'}"
        out.setdefault(field.key, f"  {field.key}: {reason} ({shown})")
    return list(out.values())


def handle(args: argparse.Namespace) -> int:
    try:
        live = None if args.sample else _live_items(args)
        if live is None and not args.sample:
            print("no workstream or session here; using sample data", file=sys.stderr)
        items, folder = live or (values.sample_items(), args.dir)
        lines, separator = _layout(args.template, runtime.settings_for(folder))
        supplied = {key: item.value for key, item in items.items()}
        for line in lines:
            print(templates.render_line(line, supplied, separator=separator, width=args.width))
        missing = _missing(lines, items)
    except (RecordError, ValueError, TypeError, session_lc.CallingSessionError) as exc:
        return runtime.fail(str(exc))
    if missing:
        print("\n".join(["missing:", *missing]))
    return 0
