"""Workstream stage and per-reviewer review state transitions, with `workstream.stage`/`review.state` events."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fovea.lifecycle import attention
from fovea.lifecycle import workstream as workstream_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query
from fovea.record import write as record_write
from fovea.record.schema import RecordError
from fovea.record.write import Record

SOURCE_LETTERS = {"L": "local", "G": "github", "H": "human"}


def normalize_source(source: str) -> str:
    return SOURCE_LETTERS.get(source.upper(), source) if len(source) == 1 else source


def _find(record: Record, source: str, reviewer: str) -> dict[str, Any] | None:
    for entry in record.get("reviews", []):
        if entry.get("source") == source and entry.get("reviewer", "") == reviewer:
            return entry  # type: ignore[no-any-return]
    return None


def _entries_for(record: Record, source: str, reviewer: str, now: str) -> list[dict[str, Any]]:
    entry = _find(record, source, reviewer)
    if entry is not None:
        return [entry]
    if reviewer:
        placeholder = _find(record, source, "")
        if placeholder is not None:
            placeholder["reviewer"] = reviewer
            return [placeholder]
    else:
        # One review command round covers every reviewer of the source, including ones open-pr named.
        same_source = [e for e in record.get("reviews", []) if e.get("source") == source]
        if same_source:
            return same_source
    created: dict[str, Any] = {"source": source, "status": "planned", "round": 0, "updated_at": now}
    if reviewer:
        created["reviewer"] = reviewer
    record.setdefault("reviews", []).append(created)
    return [created]


def _review_event(entry: dict[str, Any], change: str) -> dict[str, Any]:
    fields: dict[str, Any] = {"source": entry["source"], "change": change}
    if change != "summary":
        fields["status"] = entry["status"]
        fields["round"] = entry["round"]
    if entry.get("reviewer"):
        fields["reviewer"] = entry["reviewer"]
    return fields


def _context(record: Record, worktree: str | Path) -> dict[str, Any]:
    return workstream_lc.telemetry_context(record, workstream_lc.repo_of(worktree))


def _apply_stage(record: Record, stage: str, now: str) -> tuple[bool, list[dict[str, Any]], list[dict[str, Any]]]:
    """Set stage in place. Returns (changed, reset review entries, cleared workstream alerts)."""
    changed = record.get("stage") != stage
    record["stage"] = stage
    record["stage_updated_at"] = now
    reset: list[dict[str, Any]] = []
    if stage in ("plan", "wip"):
        for entry in record.get("reviews", []):
            if entry.get("status") != "planned":
                entry["status"] = "planned"
                entry["updated_at"] = now
                reset.append(entry)
    cleared = attention.clear_entries(record, now=now) if changed else []
    return changed, reset, cleared


def set_stage(worktree: str | Path, stage: str, *, env: LifecycleEnv) -> Record:
    if stage not in ("plan", "wip", "review"):
        raise ValueError(f"stage must be plan, wip, or review, got {stage!r}")
    return _transition(worktree, stage, env=env)


def finish_stage(worktree: str | Path, *, env: LifecycleEnv) -> Record | None:
    """Advance to `done` when the latest PR is merged and none is open; otherwise leave the stage as it is."""
    read = query.read_workstream(worktree, now=env.now(), root=env.state_root)
    if read is None:
        return None
    prs = [p for p in read.record.get("prs", []) if isinstance(p, dict)]
    if not prs or prs[-1].get("state") != "merged" or any(p.get("state") == "open" for p in prs):
        return read.record
    return _transition(worktree, "done", env=env)


def _transition(worktree: str | Path, stage: str, *, env: LifecycleEnv) -> Record:
    now = env.now()
    outcome: dict[str, Any] = {}

    def mutate(rec: Record) -> Record:
        outcome["changed"], outcome["reset"], outcome["cleared"] = _apply_stage(rec, stage, now)
        return rec

    written = record_write.update_workstream(worktree, mutate, root=env.state_root, now=now)
    assert written is not None
    ctx = _context(written, worktree)
    env.emitter.emit_best_effort("workstream.stage", {"stage": stage}, context=ctx)
    for entry in outcome["reset"]:
        env.emitter.emit_best_effort("review.state", _review_event(entry, "reset"), context=ctx)
    attention.emit_closed(env, outcome["cleared"], cleared_by="stage", resolution="unknown", context=ctx)
    return written


def plan(worktree: str | Path, reviewers: list[tuple[str, str]], *, env: LifecycleEnv) -> Record:
    """List planned reviews without starting them (does not move `stage`)."""
    now = env.now()
    added: list[dict[str, Any]] = []

    def mutate(rec: Record) -> Record | None:
        for source, reviewer in reviewers:
            if _find(rec, source, reviewer) is None and not (reviewer == "" and any(
                e.get("source") == source for e in rec.get("reviews", [])
            )):
                entry: dict[str, Any] = {"source": source, "status": "planned", "round": 0, "updated_at": now}
                if reviewer:
                    entry["reviewer"] = reviewer
                rec.setdefault("reviews", []).append(entry)
                added.append(entry)
        return rec if added else None

    written = record_write.update_workstream(worktree, mutate, root=env.state_root, now=now)
    if written is None:
        read = query.read_workstream(worktree, root=env.state_root)
        if read is None:
            raise RecordError(f"no workstream record in {worktree}")
        return read.record
    ctx = _context(written, worktree)
    for entry in added:
        env.emitter.emit_best_effort("review.state", _review_event(entry, "planned"), context=ctx)
    return written


def transition(
    worktree: str | Path,
    source: str,
    action: str,
    *,
    env: LifecycleEnv,
    reviewer: str = "",
    round_number: int | None = None,
    head_sha: str = "",
) -> Record:
    """Apply `start` (round N or next), `accept`, `reset` (back to planned), or `remove` to the matching reviews."""
    source = normalize_source(source)
    now = env.now()
    outcome: dict[str, Any] = {"stage_changed": False, "cleared": []}

    def mutate(rec: Record) -> Record:
        entries = _entries_for(rec, source, reviewer, now)
        if action == "start":
            if round_number is not None and round_number < 1:
                raise ValueError(f"--review round must be 1 or more, got {round_number}")
            if rec.get("stage") != "review":
                outcome["stage_changed"], _, cleared = _apply_stage(rec, "review", now)
                outcome["cleared"].extend(cleared)
        elif action == "accept":
            if any(e.get("status") != "running" or not int(e.get("round", 0)) for e in entries):
                raise ValueError(f"no {source} round started; run --review {source} <n> first")
        elif action not in ("reset", "remove"):
            raise ValueError(f"unknown review action {action!r}")
        changed: list[tuple[dict[str, Any], str]] = []
        for entry in entries:
            if action == "start":
                entry["round"] = round_number if round_number is not None else int(entry.get("round", 0)) + 1
                entry["status"] = "running"
                change = "round_started"
            elif action == "accept":
                entry["status"] = "accepted"
                change = "accepted"
            elif action == "reset":
                entry["status"] = "planned"
                change = "reset"
            else:
                rec["reviews"] = [e for e in rec.get("reviews", []) if e is not entry]
                entry = {**entry, "status": "removed"}
                change = "removed"
            entry["updated_at"] = now
            subject = {"source": source, "reviewer": entry["reviewer"]} if entry.get("reviewer") else {"source": source}
            outcome["cleared"].extend(attention.clear_entries(rec, now=now, subject=subject))
            changed.append((entry, change))
        outcome["changed"] = changed
        return rec

    written = record_write.update_workstream(worktree, mutate, root=env.state_root, now=now)
    assert written is not None
    ctx = _context(written, worktree)
    if outcome["stage_changed"]:
        env.emitter.emit_best_effort("workstream.stage", {"stage": "review"}, context=ctx)
    for entry, change in outcome["changed"]:
        fields = _review_event(entry, change)
        if head_sha:
            fields["head_sha"] = head_sha
        env.emitter.emit_best_effort("review.state", fields, context=ctx)
    attention.emit_closed(env, outcome["cleared"], cleared_by="subject_changed", resolution="unknown", context=ctx)
    return written


def summary(
    worktree: str | Path,
    source: str,
    *,
    env: LifecycleEnv,
    reviewer: str = "",
    counts: dict[str, int] | None = None,
) -> None:
    """Log a cycle summary (`fixed`, `dismissed`, `deferred`, `findings_count`) without touching the record."""
    read = query.read_workstream(worktree, root=env.state_root)
    if read is None:
        raise RecordError(f"no workstream record in {worktree}")
    fields: dict[str, Any] = {"source": normalize_source(source), "change": "summary"}
    if reviewer:
        fields["reviewer"] = reviewer
    fields.update(counts or {})
    env.emitter.emit_best_effort("review.state", fields, context=_context(read.record, worktree))
