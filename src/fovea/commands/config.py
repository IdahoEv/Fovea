"""fovea config validate and fovea config explain [--checks | <key>] command handler."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from fovea.adapters.agent import detect
from fovea.adapters.worktree import git
from fovea.settings.layers import SettingsContext, load_context
from fovea.settings.resolve import explain_checks, explain_key, resolve_all, validate_context

_LAYER_NAMES: dict[str, str] = {
    "D": "defaults",
    "U": "user",
    "R": "repo",
    "R (base branch)": "repo",
    "P": "project",
    "W": "workstream",
    "flag": "flag",
}


def _load_workstream_settings(worktree: Path) -> tuple[dict[str, Any] | None, str, str]:
    ws_path = worktree / ".workstream.json"
    if not ws_path.is_file():
        return None, "", str(ws_path)
    try:
        data = json.loads(ws_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"cannot read workstream file: {exc}", str(ws_path)
    if not isinstance(data, dict):
        return None, "workstream file must be a JSON object", str(ws_path)
    settings = data.get("settings")
    if settings is None:
        return None, "", str(ws_path)
    if not isinstance(settings, dict):
        return None, "workstream 'settings' must be a JSON object", str(ws_path)
    return settings, "", str(ws_path)


def build_settings_context(
    *,
    worktree: str | Path = ".",
    repo_slug: str = "",
    base_config_path: str | None = None,
    xdg_config_home: str | Path | None = None,
    calling_tool: str = "",
) -> SettingsContext:
    wt_path = Path(worktree).resolve()
    top = git.toplevel(wt_path)
    if top:
        wt_path = Path(top)
    ws_settings, ws_error, ws_file = _load_workstream_settings(wt_path)
    if not repo_slug and top:
        repo_slug = git.repo_slug(wt_path)
    base_yaml: str | None = None
    base_file = ".fovea/config.yaml (base branch)"
    if base_config_path:
        bp = Path(base_config_path)
        if not bp.is_file():
            raise FileNotFoundError(f"--base-config file not found: {bp}")
        base_yaml = bp.read_text(encoding="utf-8")
        base_file = f"{bp} (base branch)"
    elif top:
        ref = git.base_ref(wt_path)
        base_yaml = git.show_file(wt_path, ref, ".fovea/config.yaml")
        base_file = f"{ref}:.fovea/config.yaml (base branch)"
    return load_context(
        worktree=wt_path,
        repo_slug=repo_slug,
        workstream_settings=ws_settings,
        workstream_file=ws_file,
        workstream_error=ws_error,
        base_repo_yaml=base_yaml,
        base_repo_file=base_file,
        xdg_config_home=xdg_config_home,
        calling_tool=calling_tool,
    )


def _location(file: str, line: int) -> str:
    return f"{file}:{line}" if line > 0 else file


def _format_value(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (dict, list)):
        return json.dumps(val)
    return str(val)


def run_validate(ctx: SettingsContext, *, as_json: bool = False) -> int:
    issues = validate_context(ctx)
    errors = [i for i in issues if i.severity == "error"]
    if as_json:
        payload = [
            {
                "severity": i.severity,
                "layer": i.layer,
                "file": i.file,
                "line": i.line,
                "key": i.key,
                "message": i.message,
            }
            for i in issues
        ]
        print(json.dumps(payload, indent=2))
        return 1 if errors else 0

    for issue in issues:
        stream = sys.stderr if issue.severity == "error" else sys.stdout
        print(
            f"{issue.severity}: {issue.file}:{issue.line} [{issue.layer}] {issue.key}: {issue.message}",
            file=stream,
        )
    if not issues:
        print("OK")
    return 1 if errors else 0


def run_explain(
    ctx: SettingsContext,
    *,
    key: str | None = None,
    checks: bool = False,
    as_json: bool = False,
) -> int:
    for issue in validate_context(ctx):
        if issue.severity == "warning":
            print(
                f"warning: {issue.file}:{issue.line} [{issue.layer}] {issue.key}: {issue.message}",
                file=sys.stderr,
            )

    if checks:
        reqs = explain_checks(ctx)
        if as_json:
            print(
                json.dumps(
                    [
                        {
                            "check_key": r.check_key,
                            "kind": r.kind,
                            "name": r.name,
                            "required": r.required,
                            "enabled": r.enabled,
                            "source_layer": r.source_layer,
                            "source_file": r.source_file,
                            "source_line": r.source_line,
                            "base_branch_enforced": r.base_branch_enforced,
                            "waived_by_layer": r.waived_by_layer,
                            "waived_by_file": r.waived_by_file,
                            "waived_by_line": r.waived_by_line,
                        }
                        for r in reqs
                    ],
                    indent=2,
                )
            )
            return 0
        if not reqs:
            print("No required checks configured.")
            return 0
        for r in reqs:
            base_note = " (base branch)" if r.base_branch_enforced and "(base branch)" not in r.source_file else ""
            status = "required" if r.required else "waived"
            print(f"{r.check_key}: {status}")
            print(
                f"  from  {_LAYER_NAMES.get(r.source_layer, r.source_layer)}  {_location(r.source_file, r.source_line)}{base_note}"
            )
            if r.waived_by_layer:
                print(
                    f"  waived by  {_LAYER_NAMES.get(r.waived_by_layer, r.waived_by_layer)}  {_location(r.waived_by_file, r.waived_by_line)}"
                )
        return 0

    if not key:
        all_vals = resolve_all(ctx)
        if as_json:
            print(json.dumps(all_vals, indent=2, sort_keys=True))
            return 0
        for k in sorted(all_vals):
            print(f"{k}={_format_value(all_vals[k])}")
        return 0

    winner, overridden = explain_key(key, ctx)
    if winner is None:
        print(f"error: unknown or unset key: {key}", file=sys.stderr)
        return 1

    if as_json:
        print(
            json.dumps(
                {
                    "key": winner.key,
                    "value": winner.value,
                    "layer": winner.layer,
                    "file": winner.file,
                    "line": winner.line,
                    "overridden": [
                        {
                            "value": o.value,
                            "layer": o.layer,
                            "file": o.file,
                            "line": o.line,
                        }
                        for o in overridden
                    ],
                },
                indent=2,
            )
        )
        return 0

    base_note = " (base branch)" if winner.layer == "R (base branch)" and "(base branch)" not in winner.file else ""
    print(_format_value(winner.value))
    print(f"  from  {_LAYER_NAMES.get(winner.layer, winner.layer)}  {_location(winner.file, winner.line)}{base_note}")
    for ov in overridden:
        ov_name = _LAYER_NAMES.get(ov.layer, ov.layer)
        if ov.layer == "D":
            print(f"  over  {ov_name}: {_format_value(ov.value)}")
        else:
            print(f"  over  {ov_name} ({_location(ov.file, ov.line)}): {_format_value(ov.value)}")
    return 0


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("config", help="Validate or explain layered configuration")
    sub = p.add_subparsers(dest="config_cmd", required=True)

    p_val = sub.add_parser("validate", help="Validate all active config layers")
    p_val.add_argument("--dir", default=".", help="Worktree directory")
    p_val.add_argument("--repo", default="", help="Owner/repo slug for project layer P")
    p_val.add_argument("--base-config", default=None, help="Base-branch .fovea/config.yaml path")
    p_val.add_argument("--tool", default="", help="Calling agent tool name")
    p_val.add_argument("--json", action="store_true", help="Output JSON")

    p_exp = sub.add_parser("explain", help="Explain effective setting value or required checks")
    p_exp.add_argument("key", nargs="?", default=None, help="Setting key to explain")
    p_exp.add_argument("--checks", action="store_true", help="Explain all required checks and waivers")
    p_exp.add_argument("--dir", default=".", help="Worktree directory")
    p_exp.add_argument("--repo", default="", help="Owner/repo slug for project layer P")
    p_exp.add_argument("--base-config", default=None, help="Base-branch .fovea/config.yaml path")
    p_exp.add_argument("--tool", default="", help="Calling agent tool name")
    p_exp.add_argument("--json", action="store_true", help="Output JSON")


def handle(args: argparse.Namespace) -> int:
    try:
        ctx = build_settings_context(
            worktree=args.dir,
            repo_slug=args.repo,
            base_config_path=args.base_config,
            calling_tool=args.tool or detect.calling_tool(os.environ),
        )
    except (OSError, UnicodeDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.config_cmd == "validate":
        return run_validate(ctx, as_json=bool(args.json))
    return run_explain(
        ctx,
        key=args.key,
        checks=bool(args.checks),
        as_json=bool(args.json),
    )
