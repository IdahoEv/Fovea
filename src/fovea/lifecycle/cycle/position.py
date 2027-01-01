"""The cycle snapshot and position stored in the workstream record."""

from __future__ import annotations

import shutil
from typing import Any

from fovea.lifecycle import reviews
from fovea.lifecycle.context import LifecycleEnv
from fovea.lifecycle.cycle import engine
from fovea.record import paths
from fovea.record import write as record_write
from fovea.record.write import Record

_REVIEW_KINDS = ("review", "triage", "repair")


def pending(record: Record) -> list[engine.Step]:
    cycle = record["cycle"]
    return engine.pending(
        cycle["steps"],
        cycle["done"],
        exited=cycle["exited"],
        ask=cycle["ask"],
        tickets=len(record.get("tickets", [])),
    )


def _stage_of(step: engine.Step) -> str:
    if step.kind == "plan" or (step.kind == "stop" and step.after == "plan"):
        return "plan"
    if step.kind == "build":
        return "wip"
    return "review" if step.kind in _REVIEW_KINDS else ""


def _sync_stage(worktree: str, record: Record, *, env: LifecycleEnv) -> Record:
    steps = pending(record)
    stage = _stage_of(steps[0]) if steps else ""
    if not stage or stage == record.get("stage"):
        return record
    return reviews.set_stage(worktree, stage, env=env)


def _drop_review_folders(worktree: str, env: LifecycleEnv) -> None:
    """A new cycle reuses step ids, so an old ledger would suppress its findings."""
    for folder in paths.worktree_state_dir(worktree, env.state_root).glob(paths.review_dir_name("*")):
        if folder.is_dir():
            shutil.rmtree(folder)


def start(worktree: str, name: str, steps: list[Any], *, env: LifecycleEnv, reset: bool = False) -> Record:
    """Snapshot `steps` as the workstream's cycle; an existing snapshot is kept unless `reset`."""

    def mutate(rec: Record) -> Record:
        if reset or "cycle" not in rec:
            _drop_review_folders(worktree, env)
            rec["cycle"] = {"name": name, "steps": steps, "done": [], "exited": [], "ask": [], "heads": {}}
        return rec

    written = record_write.update_workstream(worktree, mutate, root=env.state_root, now=env.now())
    assert written is not None
    return _sync_stage(worktree, written, env=env)


def advance(
    worktree: str,
    step_id: str,
    *,
    env: LifecycleEnv,
    head: str = "",
    clean: bool = False,
    significant: bool = False,
) -> Record:
    """Complete a pending step. Repeating a completed one changes nothing."""
    repeated: list[Record] = []

    def mutate(rec: Record) -> Record | None:
        cycle = rec["cycle"]
        if step_id in cycle["done"]:
            repeated.append(rec)
            return None
        found = {s.id: s for s in pending(rec)}
        step = found.get(step_id)
        if step is None:
            raise ValueError(f"step {step_id!r} is not pending; pending: {', '.join(found) or 'none'}")
        if clean and not step.loop:
            raise ValueError(f"--clean needs a step inside a loop; {step_id!r} is not")
        if clean and step.kind == "review":
            raise ValueError(f"--clean is not for a review step; finish the round's reviews first ({step_id!r})")
        if significant and not step.loop:
            raise ValueError(f"--significant needs a step inside a loop; {step_id!r} is not")
        cycle["done"].append(step_id)
        if head:
            cycle["heads"][step_id] = head
        if clean:
            cycle["exited"].append(step.loop)
        ends_loop = clean or step.round == step.max_rounds
        if significant and not step.defers and ends_loop and step.loop not in cycle["ask"]:
            cycle["ask"].append(step.loop)
        return rec

    written = record_write.update_workstream(worktree, mutate, root=env.state_root, now=env.now())
    if written is None:
        return repeated[0]
    return _sync_stage(worktree, written, env=env)
