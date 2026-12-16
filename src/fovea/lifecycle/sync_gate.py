"""The local-sync gate: is this worktree exactly what the PR would merge?

Pure verdict logic; `fovea merge` gathers the facts through adapters and refuses
before merging when the verdict is not `ready`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

REASONS = {
    "ready": "working tree clean, HEAD equals the PR head, PR open and mergeable",
    "dirty": "working tree has uncommitted changes",
    "unknown": "could not read the PR from GitHub",
    "status-unknown": "could not read the working tree status; retry",
    "in-progress": "a merge or rebase is already in progress; finish or abort it with git",
    "no-pr": "no pull request exists for this branch",
    "already-merged": "the PR is already merged",
    "closed": "the PR is closed without merging",
    "draft": "the PR is a draft; mark it ready for review first",
    "unpushed": "local commits are not on the PR; push them first",
    "behind-pr": "the PR has commits this checkout lacks; pull them first",
    "diverged": "local HEAD and the PR head have diverged; reconcile them first",
    "conflict": "the PR conflicts with its base; run /sync",
    "mergeable-unknown": "GitHub has not computed mergeability yet; retry shortly",
}


@dataclass
class Facts:
    dirty: list[str] = field(default_factory=list)
    head: str = ""
    pr_found: bool = False
    gh_ok: bool = True
    status_ok: bool = True
    operation: str = ""  # merge | rebase when a git operation is paused
    pr_number: str = ""
    pr_state: str = ""
    is_draft: bool = False
    mergeable: str = ""
    pr_head: str = ""
    head_vs_pr: str = ""  # equal | ahead | behind | diverged
    base: str = ""


INDICATOR_STATES = ("clean", "dirty", "ahead", "behind", "diverged")
LOCAL_VERDICTS = {
    "clean": "",
    "dirty": "dirty",
    "ahead": "unpushed",
    "behind": "behind-pr",
    "diverged": "diverged",
}


def indicator_state(f: Facts) -> str:
    """Local/PR sync state: clean, dirty, ahead, behind, diverged."""
    if f.dirty:
        return "dirty"
    if f.head_vs_pr == "ahead":
        return "ahead"
    if f.head_vs_pr == "behind":
        return "behind"
    if f.head_vs_pr == "diverged":
        return "diverged"
    if f.head_vs_pr == "equal":
        return "clean"
    return ""


def choose_verdict(f: Facts) -> tuple[str, str]:
    """First failing check wins; local state is judged before the PR's."""
    state = indicator_state(f)
    if not f.status_ok:
        v = "status-unknown"
    elif f.operation:
        v = "in-progress"
    elif state == "dirty":
        v = LOCAL_VERDICTS[state]
    elif not f.gh_ok:
        v = "unknown"
    elif not f.pr_found:
        v = "no-pr"
    elif f.pr_state == "MERGED":
        v = "already-merged"
    elif f.pr_state != "OPEN":
        v = "closed"
    elif f.is_draft:
        v = "draft"
    else:
        v = LOCAL_VERDICTS.get(state, "")
        if not v:
            if f.mergeable == "CONFLICTING":
                v = "conflict"
            elif f.mergeable != "MERGEABLE":
                v = "mergeable-unknown"
            else:
                v = "ready"
    return v, REASONS[v]


def render(f: Facts, verdict: str, reason: str) -> str:
    lines = [
        f"stopped={verdict}",
        f"reason={reason}",
        f"pr_number={f.pr_number}",
        f"pr_state={f.pr_state}",
        f"pr_head={f.pr_head}",
        f"head={f.head}",
        f"base={f.base}",
        f"mergeable={f.mergeable}",
    ]
    lines += [f"dirty={line}" for line in f.dirty]
    return "\n".join(lines)
