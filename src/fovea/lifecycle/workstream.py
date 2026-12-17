"""Workstream record use cases: create, convert-on-write update, and close (finish or drop)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.record import write as record_write
from fovea.record.write import Record

ORIGINS = ("ticket", "iterate", "talk", "request")
SUMMARY_FIT_CHARS = 80


def repo_of(worktree: str | Path) -> str:
    gitdir = paths.git_dir(worktree)
    return paths.repo_slug(gitdir) if gitdir is not None else Path(worktree).name


def ticket_refs(record: Record) -> list[dict[str, str]]:
    return [
        {"provider": str(t["provider"]), "id": str(t["id"])}
        for t in record.get("tickets", [])
        if isinstance(t, dict) and t.get("provider") and t.get("id")
    ]


def described_tickets(record: Record) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for ticket in record.get("tickets", []):
        if not (isinstance(ticket, dict) and ticket.get("provider") and ticket.get("id")):
            continue
        entry: dict[str, Any] = {"provider": str(ticket["provider"]), "id": str(ticket["id"])}
        if ticket.get("title"):
            entry["title"] = ticket["title"]
        out.append(entry)
    return out


def one_line(text: str) -> str:
    return " ".join(text.split())


def default_summary(tickets: list[dict[str, Any]]) -> str:
    """The sole ticket's title when it fits a line; a chain needs a summary written for it."""
    if len(tickets) != 1:
        return ""
    title = one_line(str(tickets[0].get("title") or ""))
    return title if len(title) <= SUMMARY_FIT_CHARS else ""


def may_replace_summary(record: Record, source: str) -> bool:
    return source == "user" or record.get("summary_source") != "user"


def telemetry_context(record: Record, repo: str, **extra: str) -> dict[str, Any]:
    ctx: dict[str, Any] = {"workstream_id": record.get("id", ""), "repo": repo, "tickets": ticket_refs(record)}
    ctx.update({k: v for k, v in extra.items() if v})
    return ctx


def _description_fields(record: Record, repo: str) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "slug": record["slug"],
        "repo": repo,
        "branch": record.get("branch", ""),
        "tickets": described_tickets(record),
    }
    if record.get("title"):
        fields["title"] = record["title"]
    if record.get("type"):
        fields["workstream_type"] = record["type"]
    if record.get("group"):
        fields["group"] = record["group"]
    return fields


def create(
    worktree: str | Path,
    *,
    slug: str,
    tickets: list[dict[str, Any]],
    branch: str,
    origin: str,
    env: LifecycleEnv,
    title: str = "",
    summary: str = "",
    summary_source: str = "",
    workstream_type: str = "",
    reviews: list[dict[str, Any]] | None = None,
    settings: dict[str, Any] | None = None,
    from_session_id: str = "",
    workstream_id: str = "",
) -> Record:
    if origin not in ORIGINS:
        raise ValueError(f"origin must be one of {ORIGINS}")
    now = env.now()
    record: Record = {
        "schema_version": 0,
        "id": workstream_id or record_write.new_workstream_id(),
        "created_at": now,
        "slug": slug,
        "tickets": tickets,
        "branch": branch,
        "prs": [],
        "stage": "plan",
        "stage_updated_at": now,
        "reviews": reviews or [],
        "attention": [],
    }
    if title:
        record["title"] = title
    if summary:
        record["summary"] = summary
        record["summary_source"] = summary_source or "agent"
    elif fitting := default_summary(tickets):
        record["summary"] = fitting
        record["summary_source"] = "ticket"
    if workstream_type:
        record["type"] = workstream_type
    if settings:
        record["settings"] = settings
    written = record_write.create_workstream(worktree, record, root=env.state_root, now=now)
    repo = repo_of(worktree)
    fields = {"origin": origin, **_description_fields(written, repo)}
    if from_session_id:
        fields["from_session_id"] = from_session_id
    env.emitter.emit_best_effort(
        "workstream.created", fields, context=telemetry_context(written, repo, session_id=from_session_id)
    )
    return written


def update(
    worktree: str | Path,
    fn: Callable[[Record], Record | None],
    *,
    env: LifecycleEnv,
) -> Record | None:
    """Apply `fn` to the record; a legacy record is converted to v0 by this write."""
    return record_write.update_workstream(worktree, fn, root=env.state_root, now=env.now())


def ensure_v0(worktree: str | Path, *, env: LifecycleEnv) -> Record | None:
    """Return the worktree's v0 workstream record, converting a legacy record or chain file on disk."""
    read = query.read_workstream(worktree, now=env.now(), root=env.state_root)
    if read is None:
        return None
    if read.legacy:
        return update(worktree, lambda rec: rec, env=env)
    return read.record


def update_description(worktree: str | Path, changes: dict[str, Any], *, env: LifecycleEnv) -> Record | None:
    allowed = {"slug", "title", "summary", "summary_source", "tickets", "type", "group"}
    unknown = set(changes) - allowed
    if unknown:
        raise ValueError(f"not description fields: {sorted(unknown)}")
    def apply(rec: Record) -> Record:
        allowed_changes = dict(changes)
        if not may_replace_summary(rec, str(changes.get("summary_source", ""))):
            allowed_changes.pop("summary", None)
            allowed_changes.pop("summary_source", None)
        return {**rec, **allowed_changes}

    written = update(worktree, apply, env=env)
    if written is not None:
        _emit_updated(worktree, written, env)
    return written


def _emit_updated(worktree: str | Path, record: Record, env: LifecycleEnv) -> None:
    repo = repo_of(worktree)
    env.emitter.emit_best_effort(
        "workstream.updated", _description_fields(record, repo), context=telemetry_context(record, repo)
    )


def rename(worktree: str | Path, slug: str, *, env: LifecycleEnv) -> Record | None:
    """Change the displayed slug only; the branch and folder keep their names."""
    name = one_line(slug)
    if not name:
        raise ValueError("the new name is empty")
    return update_description(worktree, {"slug": name}, env=env)


def set_summary(worktree: str | Path, text: str, *, source: str, env: LifecycleEnv) -> Record | None:
    """Returns None, writing nothing, when `source` may not replace the user's own summary."""
    summary = one_line(text)
    if not summary:
        raise ValueError("the summary is empty")

    def apply(rec: Record) -> Record | None:
        if not may_replace_summary(rec, source):
            return None
        return {**rec, "summary": summary, "summary_source": source}

    written = update(worktree, apply, env=env)
    if written is not None:
        _emit_updated(worktree, written, env)
    return written


def closed_title(record: Record) -> str:
    ticket_titles = [str(t["title"]) for t in described_tickets(record) if t.get("title")]
    return str(record.get("title") or (ticket_titles[0] if ticket_titles else "") or record.get("slug", ""))


def _log_closed(
    record: Record, *, repo: str, outcome: str, drop_reason: str, pr_state: str, env: LifecycleEnv
) -> object:
    fields: dict[str, Any] = {
        "outcome": outcome,
        "stage": record.get("stage", "wip"),
        "repo": repo,
        "slug": record.get("slug", ""),
        "title": closed_title(record),
        "tickets": described_tickets(record),
        "prs": [
            {k: p[k] for k in ("number", "state", "merged_at") if k in p}
            for p in record.get("prs", [])
            if isinstance(p, dict)
        ],
        "pr_state": pr_state,
    }
    if record.get("type"):
        fields["workstream_type"] = record["type"]
    if outcome == "dropped" and drop_reason:
        fields["drop_reason"] = drop_reason
    return env.emitter.emit("workstream.closed", fields, context=telemetry_context(record, repo))


def close(
    worktree: str | Path,
    *,
    outcome: str,
    env: LifecycleEnv,
    drop_reason: str = "",
    pr_state: str = "stale",
) -> Record | None:
    """Destroy the workstream record and index entry after `workstream.closed` is logged.

    `pr_state` says whether `prs` was refreshed from the forge just before closing or is the stale cached copy.

    With telemetry enabled, a failed `workstream.closed` write raises and leaves the record on disk.
    """
    if outcome not in ("finished", "dropped"):
        raise ValueError("outcome must be 'finished' or 'dropped'")
    repo = repo_of(worktree)

    def log_closed(record: Record) -> object:
        return _log_closed(
            record, repo=repo, outcome=outcome, drop_reason=drop_reason, pr_state=pr_state, env=env
        )

    gate = log_closed if env.emitter.enabled else None
    return record_write.destroy_workstream(worktree, before_delete=gate, root=env.state_root)


def close_removed(
    workstream_id: str,
    record: Record | None,
    *,
    repo: str,
    env: LifecycleEnv,
    drop_reason: str = "",
    pr_state: str = "stale",
    outcome: str = "dropped",
) -> None:
    """Close a workstream whose worktree, and so its record file, is already gone: log
    `workstream.closed` from `record` when one was readable, then remove the index entry.
    A failed log leaves the entry."""
    if record is not None and env.emitter.enabled:
        _log_closed(
            record, repo=repo, outcome=outcome, drop_reason=drop_reason, pr_state=pr_state, env=env
        )
    record_write.remove_index(workstream_id, root=env.state_root)
