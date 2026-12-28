"""`fovea run-reviewer`: select and run a read-only multi-model reviewer (ADR-0017)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from fovea.commands import readings, runtime
from fovea.lifecycle import review_runners as rr
from fovea.record import query
from fovea.settings.resolve import resolve, resolve_all


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "run-reviewer",
        help="Select and run a read-only reviewer CLI against the branch diff",
    )
    parser.add_argument("--dir", default=".", help="Worktree directory")
    parser.add_argument("--review", default="local", help="Review entry name under reviews.<name>")
    parser.add_argument("--base", default="", help="Base ref for diff (defaults to origin/main or HEAD~1)")
    parser.add_argument("--runner", action="append", default=[], help="Explicit runner name override")
    parser.add_argument("--lenses", default="", help="Comma-separated lens names or paths")
    parser.add_argument("--criteria", default="", help="Ticket acceptance criteria text or @file")
    parser.add_argument("--triaged", default="", help="Already-triaged findings text or @file")
    parser.add_argument("--session", default="", help="Implementer session id for model/family lookup")
    parser.add_argument("--timeout", type=int, default=240, help="Subprocess timeout in seconds")
    parser.add_argument("--dry-run", action="store_true", help="Print selected runner(s) and command without running")


def _read_text_or_arg(value: str) -> str:
    if value.startswith("@"):
        return Path(value[1:]).read_text(encoding="utf-8")
    return value


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return done.stdout


def _snapshot(repo: Path) -> dict[str, str]:
    return {
        "status": _git(repo, "status", "--porcelain", "--untracked-files=all"),
        "refs": _git(repo, "for-each-ref") + _git(repo, "rev-parse", "HEAD"),
    }


def _model_from_transcript(tool: str, transcript_path: str) -> str:
    if not transcript_path:
        return ""
    path = Path(transcript_path)
    if not path.is_file():
        return ""
    model = ""
    try:
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line.strip().startswith("{"):
                continue
            data = json.loads(line)
            if not isinstance(data, dict):
                continue
            if tool == "claude":
                msg = data.get("message")
                if isinstance(msg, dict) and isinstance(msg.get("model"), str) and msg["model"]:
                    model = msg["model"]
            elif tool == "agy":
                if isinstance(data.get("model"), str) and data["model"]:
                    model = data["model"]
    except (OSError, ValueError):
        return model
    return model


def _implementer_info(session_id: str) -> tuple[str, str]:
    """Return (tool, model_id) for the implementing session."""
    if not session_id:
        return "", ""
    session = query.read_session(session_id)
    if not session:
        return "", ""
    tool = str(session.get("tool", ""))
    reading = query.list_readings().get(session_id)
    if not reading and tool in ("codex", "opencode"):
        reading = readings.pulled(session)
    model_id = ""
    if isinstance(reading, dict):
        model = reading.get("model")
        if isinstance(model, dict) and isinstance(model.get("id"), str):
            model_id = model["id"]
    if not model_id and tool in ("claude", "agy"):
        model_id = _model_from_transcript(tool, str(session.get("transcript_path", "")))
    return tool, model_id


def _load_lenses(repo: Path, spec: str) -> tuple[list[str], str, bool]:
    if not spec.strip():
        return [], "", False
    names: list[str] = []
    texts: list[str] = []
    pkg_agents = Path(__file__).resolve().parent.parent.parent.parent / "agents"
    for raw in spec.split(","):
        item = raw.strip()
        if not item:
            continue
        names.append(item)
        candidate = Path(item)
        if not candidate.is_file():
            for base in (repo / ".fovea" / "agents", pkg_agents):
                for stem in (item, f"pr-lens-{item}"):
                    p = base / f"{stem}.md"
                    if p.is_file():
                        candidate = p
                        break
                if candidate.is_file():
                    break
        if candidate.is_file():
            texts.append(candidate.read_text(encoding="utf-8"))
        else:
            texts.append(f"Lens: {item}")
    has_arch = any("architecture" in n.lower() for n in names)
    return names, "\n\n".join(texts), has_arch


def _default_base(repo: Path) -> str:
    for ref in ("origin/main", "origin/master", "main", "master"):
        done = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", ref],
            capture_output=True,
            text=True,
        )
        if done.returncode == 0:
            return ref
    return "HEAD~1"


def handle(args: argparse.Namespace) -> int:
    repo = Path(args.dir).resolve()
    ctx = runtime.settings_for(repo)
    resolved = resolve_all(ctx)
    runners = rr.runners_from_settings(resolved)
    pool = resolve(f"reviews.{args.review}.runners", ctx, []) or []
    pick_count = int(resolve(f"reviews.{args.review}.pick", ctx, 1) or 1)
    overrides = [r.strip() for r in args.runner if r.strip()] or None

    tool, model_id = _implementer_info(args.session)
    impl_family = rr.implementer_family(tool, model_id, runners)
    try:
        picked = rr.pick_runners(
            pool,
            runners,
            pick_count,
            impl_model=model_id,
            impl_family=impl_family,
            overrides=overrides,
        )
    except rr.RunnerUnavailableError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if not picked.selected:
        print(
            json.dumps(
                {
                    "selected": [],
                    "fallback_notes": list(picked.notes),
                    "impl_family": picked.impl_family,
                    "message": "no configured runners available",
                },
                indent=2,
            )
        )
        return 0

    base_ref = args.base or _default_base(repo)
    diff = _git(repo, "diff", f"{base_ref}...HEAD") if base_ref != "HEAD~1" else _git(repo, "diff", "HEAD~1")
    lens_names, lenses_text, has_arch = _load_lenses(repo, args.lenses)
    prompt = rr.build_prompt(
        diff=diff,
        lenses_text=lenses_text,
        criteria=_read_text_or_arg(args.criteria) if args.criteria else "",
        triaged=_read_text_or_arg(args.triaged) if args.triaged else "",
    )

    if args.dry_run:
        entries = []
        for spec in picked.selected:
            argv, extra = rr.build_launch(spec.launcher, "<prompt>", spec.model)
            entries.append({"runner": spec.name, "launcher": spec.launcher, "model": spec.model, "family": spec.family, "argv": argv, "extra_env_keys": sorted(extra)})
        print(json.dumps({"selected": entries, "lenses": lens_names, "impl_family": picked.impl_family, "fallback_notes": list(picked.notes)}, indent=2))
        return 0

    results: list[dict[str, Any]] = []
    exit_code = 0
    for spec in picked.selected:
        argv, extra = rr.build_launch(spec.launcher, prompt, spec.model)
        env = rr.runner_env(os.environ, repo, extra)
        before = _snapshot(repo)
        try:
            done = subprocess.run(
                argv,
                cwd=repo,
                env=env,
                capture_output=True,
                text=True,
                timeout=args.timeout,
                stdin=subprocess.DEVNULL,
            )
            code, out, err = done.returncode, done.stdout, done.stderr
        except (OSError, subprocess.TimeoutExpired) as exc:
            code, out, err = -1, "", str(exc)
        after = _snapshot(repo)
        changed = sorted(k for k in before if before[k] != after[k])
        entry: dict[str, Any] = {
            "runner": spec.name,
            "launcher": spec.launcher,
            "model": spec.model,
            "family": spec.family,
            "exit": code,
            "repo_changed": changed,
        }
        if changed:
            exit_code = 1
            entry["error"] = f"reviewer mutated repository: {changed}"
        else:
            raw_reply = rr.extract_reply(out)
            if raw_reply is None:
                exit_code = 1
                entry["error"] = f"no valid findings JSON in runner output (exit {code})"
                entry["stderr"] = err[-500:]
            else:
                try:
                    entry["result"] = rr.validate_findings(raw_reply, has_architecture_lens=has_arch)
                except rr.FindingsValidationError as exc:
                    exit_code = 1
                    entry["error"] = str(exc)
        results.append(entry)

    print(
        json.dumps(
            {
                "base": base_ref,
                "lenses": lens_names,
                "impl_family": picked.impl_family,
                "fallback_notes": list(picked.notes),
                "runs": results,
            },
            indent=2,
        )
    )
    return exit_code
