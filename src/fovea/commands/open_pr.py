"""`fovea open-pr` (`/open-pr`): push, open or reuse the PR, render its body, record `prs[]`/`reviews[]`."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from fovea.adapters.forge import github as forge
from fovea.adapters.worktree import git
from fovea.commands import review_bots, runtime
from fovea.commands.prompt import source_line
from fovea.contracts import NamingContext, TicketFact
from fovea.lifecycle import pr as pr_lc
from fovea.lifecycle import reviews as reviews_lc
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths
from fovea.record.files import atomic_write_text
from fovea.record.schema import RecordError
from fovea.settings.resolve import resolve_all
from fovea.telemetry import query as telemetry_query
from fovea.ui import documents
from fovea.ui.names import surface_name

AGENT_NAMES = {"claude": "Claude Code", "opencode": "OpenCode"}


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("open-pr", help="Push this branch and open (or update) its PR")
    p.add_argument("--draft", action="store_true", help="Open as a draft")
    p.add_argument("--review", default="", help="Enabled review-bot provider to request on a new PR, or none (default: settings)")
    p.add_argument("--issue", default="", help="Comma list of ticket ids this PR closes (default: all)")
    p.add_argument("--base", default="", help="Base branch (default: the repo's default branch)")
    p.add_argument("--no-push", action="store_true", help="Skip the push (the branch is already up to date)")
    runtime.add_session_args(p)


def _json_file(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _record(worktree: Path, env: LifecycleEnv) -> dict[str, Any]:
    record = workstream_lc.ensure_v0(worktree, env=env)
    if record is None:
        raise RecordError(f"no workstream record in {worktree}; run `fovea start` first")
    return record


def _telemetry_log_dir(values: dict[str, Any]) -> Path:
    custom = values.get("telemetry.log_path")
    return Path(os.path.expanduser(str(custom))) if custom else paths.telemetry_log_dir()


def build_body(
    record: dict[str, Any],
    *,
    worktree: Path,
    values: dict[str, Any],
    tool: str,
    issues: list[str],
    draft: bool,
    root: Path | None = None,
) -> str:
    pr_draft = _json_file(paths.pr_draft_path(worktree, root)) or {}
    report = _json_file(paths.review_report_path(worktree, root))
    summaries = telemetry_query.review_summaries(_telemetry_log_dir(values), str(record.get("id", "")))
    tickets = [t for t in record.get("tickets", []) if not issues or str(t.get("id")) in issues]
    disclosure = ""
    if values.get("attribution.ai_disclosure", True) is not False:
        disclosure = f"🤖 Generated with {AGENT_NAMES.get(tool, 'an AI coding agent')}"
    note = ""
    if draft and issues:
        unfinished = [str(t.get("id")) for t in record.get("tickets", []) if str(t.get("id")) not in issues]
        if unfinished:
            note = f"Draft: tickets {', '.join(unfinished)} are not finished in this PR."
    return documents.render_pr_body(
        documents.PrBodyInputs(
            tickets=tickets,
            summary=[str(s) for s in pr_draft.get("summary", [])],
            judgment=[str(j) for j in pr_draft.get("judgment", [])],
            reviews=documents.review_lines_from(record.get("reviews", []), report, summaries),
            source_line=f"Workflow source: {source_line().removeprefix('fovea: ').split(' (')[0]}",
            disclosure=disclosure,
            draft_note=note,
        )
    )


def handle(args: argparse.Namespace) -> int:
    cwd = Path(args.dir).resolve()
    worktree = runtime.worktree_of(cwd)
    if worktree is None:
        return runtime.fail(f"{cwd} is not inside a git worktree")
    env = runtime.lifecycle_env(worktree)
    tool = runtime.calling_tool(args)
    try:
        record = _record(worktree, env)
    except RecordError as exc:
        return runtime.fail(str(exc))
    gitdir = paths.git_dir(worktree)
    branch = paths.current_branch(gitdir) if gitdir is not None else ""
    if not branch:
        return runtime.fail("no branch is checked out")
    base = args.base or git.default_branch(worktree)
    if branch == base:
        return runtime.fail(f"refusing to open a PR from the base branch {base}")
    repo = git.repo_slug(worktree)
    try:
        ctx = runtime.settings_for(worktree, calling_tool=tool)
    except git.GitError as exc:
        return runtime.fail(str(exc))
    values = resolve_all(ctx)
    issues = [i.strip().removeprefix("#") for i in args.issue.split(",") if i.strip()]
    try:
        github_reviews = review_bots.github_reviews(values)
    except review_bots.ProviderError as exc:
        return runtime.fail(str(exc))
    override_provider = None
    if args.review and args.review != "none":
        try:
            override_provider = review_bots.load_provider(args.review)
        except review_bots.ProviderError as exc:
            return runtime.fail(str(exc))
        if override_provider is None:
            return runtime.fail(f"unknown review-bot provider {args.review!r}")
        if not any(config.provider is not None and config.provider.name == override_provider.name
                   for config in github_reviews):
            return runtime.fail(f"review-bot provider {args.review!r} is not enabled in reviews settings")
        if override_provider.request_method == "none":
            return runtime.fail(f"review-bot provider {args.review!r} has no request action")

    try:
        if not args.no_push:
            git.push(worktree, branch)
        head = git.head_sha(worktree)
        body_file = paths.worktree_state_dir(worktree, env.state_root) / "fovea-pr-body.md"
        atomic_write_text(
            body_file,
            build_body(record, worktree=worktree, values=values, tool=tool, issues=issues, draft=args.draft, root=env.state_root),
            root=env.state_root,
        )
        existing = forge.find_pr(repo, branch, cwd=str(worktree))
        created = existing is None or existing.state != "open"
        if created:
            tickets = tuple(TicketFact(provider=str(t.get("provider")), id=str(t.get("id"))) for t in record.get("tickets", []))
            slug = str(record.get("slug", ""))
            naming = NamingContext(tickets=tickets, slug=slug)
            if slug:
                title = surface_name("pr", naming, ctx)
            else:
                title = str(record.get("title") or "") or surface_name("pr", naming, ctx)
                if tickets and record.get("title"):
                    title = f"{surface_name('key', naming, ctx)}: {record['title']}"
            pr = forge.create_pr(repo, branch=branch, base=base, title=title, body_file=body_file,
                                 draft=args.draft, cwd=str(worktree))
        else:
            assert existing is not None
            forge.edit_body(repo, existing.number, body_file, cwd=str(worktree))
            pr = existing
    except (git.GitError, forge.ForgeError) as exc:
        return runtime.fail(str(exc))

    pr_lc.record_pr(worktree, number=pr.number, state=pr.state or "open", url=pr.url, title=pr.title,
                    head=head, head_source="push", env=env)
    if github_reviews:
        reviews_lc.plan(worktree, [("github", config.reviewer) for config in github_reviews], env=env)
    requested: list[str] = []
    requestable: list[review_bots.BotProvider] = []
    if args.review == "none":
        requestable = []
    elif override_provider is not None:
        requestable = [override_provider]
    else:
        for config in github_reviews:
            provider = config.provider
            if (
                config.request
                and config.trigger == "request"
                and provider is not None
                and provider.request_method != "none"
                and all(existing.name != provider.name for existing in requestable)
            ):
                requestable.append(provider)
    if created:
        for provider in requestable:
            try:
                if review_bots.request_provider(repo, pr.number, provider, cwd=str(worktree)):
                    requested.append(provider.name)
            except forge.ForgeError as exc:
                print(f"warning: {exc}")
    print(f"pr={pr.url}")
    print(f"number={pr.number}")
    print(f"action={'created' if created else 'updated'}")
    if requested:
        print(f"review_requested={','.join(requested)}")
    return 0
