"""GitHub pull requests through the `gh` CLI."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from fovea.adapters import exec as ex
from fovea.contracts import PrFacts

Runner = Callable[..., ex.CommandResult]
FIELDS = "number,state,url,title,headRefOid,mergedAt"


class ForgeError(Exception):
    pass


def _facts(data: dict[str, object]) -> PrFacts:
    state = str(data.get("state", "")).lower()
    return PrFacts(
        number=int(str(data.get("number", 0))),
        state={"open": "open", "merged": "merged", "closed": "closed"}.get(state, state),
        url=str(data.get("url", "")),
        title=str(data.get("title", "")),
        head=str(data.get("headRefOid", "") or ""),
        head_source="remote",
        merged_at=str(data.get("mergedAt", "") or ""),
    )


def _repo_args(repo: str) -> list[str]:
    return ["--repo", repo] if repo else []


def find_pr(repo: str, branch: str, *, run: Runner = ex.run, cwd: str | None = None) -> PrFacts | None:
    res = run(
        ["gh", "pr", "list", *_repo_args(repo), "--head", branch, "--state", "all", "--json", FIELDS],
        cwd=cwd,
        timeout=60,
    )
    if res.returncode != 0:
        raise ForgeError(f"gh pr list failed: {res.stderr.strip()}")
    items = [i for i in json.loads(res.stdout or "[]") if isinstance(i, dict)]
    open_items = [i for i in items if str(i.get("state", "")).lower() == "open"]
    chosen = (open_items or items)[:1]
    return _facts(chosen[0]) if chosen else None


def create_pr(
    repo: str,
    *,
    branch: str,
    base: str,
    title: str,
    body_file: Path,
    draft: bool = False,
    run: Runner = ex.run,
    cwd: str | None = None,
) -> PrFacts:
    args = ["gh", "pr", "create", *_repo_args(repo), "--head", branch, "--base", base, "--title", title,
            "--body-file", str(body_file)]
    if draft:
        args.append("--draft")
    res = run(args, cwd=cwd, timeout=120)
    if res.returncode != 0:
        raise ForgeError(f"gh pr create failed: {res.stderr.strip() or res.stdout.strip()}")
    found = find_pr(repo, branch, run=run, cwd=cwd)
    if found is None:
        raise ForgeError("gh pr create succeeded but the PR could not be read back")
    return found


def edit_body(repo: str, number: int, body_file: Path, *, run: Runner = ex.run, cwd: str | None = None) -> None:
    res = run(["gh", "pr", "edit", str(number), *_repo_args(repo), "--body-file", str(body_file)], cwd=cwd, timeout=60)
    if res.returncode != 0:
        raise ForgeError(f"gh pr edit failed: {res.stderr.strip()}")


def request_review(repo: str, number: int, reviewer: str, *, run: Runner = ex.run, cwd: str | None = None) -> bool:
    handle = "@copilot" if reviewer == "copilot" else reviewer
    res = run(["gh", "pr", "edit", str(number), *_repo_args(repo), "--add-reviewer", handle], cwd=cwd, timeout=60)
    return res.returncode == 0
