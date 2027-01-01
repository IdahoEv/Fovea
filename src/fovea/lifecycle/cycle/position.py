"""The cycle snapshot and position stored in the workstream record."""

from __future__ import annotations

import shutil
from collections.abc import Callable, Mapping
from typing import Any

from fovea.lifecycle import reviews
from fovea.lifecycle.context import LifecycleEnv
from fovea.lifecycle.cycle import engine
from fovea.record import paths
from fovea.record import write as record_write
from fovea.record.write import Record

_REVIEW_KINDS = ("review", "triage", "repair")


def _run_params(cycle: Mapping[str, Any]) -> tuple[bool, dict[str, int]]:
    run = cycle.get("run")
    if not isinstance(run, Mapping):
        return False, {}
    unattended = bool(run.get("unattended", False))
    limits: dict[str, int] = {}
    target_loop = str(run.get("target_loop") or "")
    max_round = run.get("max_round")
    if target_loop and isinstance(max_round, int) and not isinstance(max_round, bool) and max_round >= 1:
        limits[target_loop] = max_round
    return unattended, limits


def active_run(record: Mapping[str, Any]) -> dict[str, Any] | None:
    cycle = record.get("cycle")
    if not isinstance(cycle, Mapping):
        return None
    run = cycle.get("run")
    return dict(run) if isinstance(run, Mapping) else None


def pending(record: Record) -> list[engine.Step]:
    cycle = record["cycle"]
    unattended, limits = _run_params(cycle)
    offsets = cycle.get("offsets") if isinstance(cycle.get("offsets"), Mapping) else {}
    return engine.pending(
        cycle["steps"],
        cycle["done"],
        exited=cycle["exited"],
        ask=cycle["ask"],
        tickets=len(record.get("tickets", [])),
        unattended=unattended,
        round_offsets=offsets,
        round_limits=limits,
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


def _recorded_for_sources(record: Mapping[str, Any], sources: set[str]) -> int:
    if not sources:
        return 0
    return max(
        (
            int(entry.get("round", 0))
            for entry in record.get("reviews", [])
            if isinstance(entry, Mapping) and str(entry.get("source", "")) in sources
        ),
        default=0,
    )


def _freeze_entered_loop_offsets(rec: Record, source_of: Callable[[str], str] | None) -> bool:
    """Record prior manual rounds into `cycle['offsets']` once when entering an unstarted review loop."""
    if source_of is None or "cycle" not in rec:
        return False
    cycle = rec["cycle"]
    offsets = cycle.setdefault("offsets", {})
    changed = False
    while True:
        steps = pending(rec)
        if not steps:
            break
        step = steps[0]
        if not step.loop or step.loop in offsets or not step.reviews:
            break
        loop_prefix = f"{step.loop}.r"
        if any(s.startswith(loop_prefix) for s in cycle["done"]):
            offsets[step.loop] = 0
            changed = True
            break
        prior = _recorded_for_sources(rec, {source_of(name) for name in step.reviews})
        if prior <= 0:
            break
        offsets[step.loop] = prior
        changed = True
    return changed


def sync_offsets(
    worktree: str,
    *,
    env: LifecycleEnv,
    source_of: Callable[[str], str],
) -> Record:
    """Freeze prior manual rounds when entering an unstarted review loop."""
    unchanged: list[Record] = []

    def mutate(rec: Record) -> Record | None:
        if not _freeze_entered_loop_offsets(rec, source_of):
            unchanged.append(rec)
            return None
        return rec

    written = record_write.update_workstream(worktree, mutate, root=env.state_root, now=env.now())
    if written is None:
        return unchanged[0]
    return _sync_stage(worktree, written, env=env)


def start(
    worktree: str,
    name: str,
    steps: list[Any],
    *,
    env: LifecycleEnv,
    reset: bool = False,
    source_of: Callable[[str], str] | None = None,
) -> Record:
    """Snapshot `steps` as the workstream's cycle; an existing snapshot is kept unless `reset`."""

    def mutate(rec: Record) -> Record:
        if reset or "cycle" not in rec:
            _drop_review_folders(worktree, env)
            rec["cycle"] = {
                "name": name,
                "steps": steps,
                "done": [],
                "exited": [],
                "ask": [],
                "heads": {},
                "offsets": {},
            }
        _freeze_entered_loop_offsets(rec, source_of)
        return rec

    written = record_write.update_workstream(worktree, mutate, root=env.state_root, now=env.now())
    assert written is not None
    return _sync_stage(worktree, written, env=env)


def set_run(worktree: str, run: dict[str, Any], *, env: LifecycleEnv) -> Record:
    """Attach a transient manual-command run override to the active cycle."""

    def mutate(rec: Record) -> Record:
        rec["cycle"]["run"] = dict(run)
        return rec

    written = record_write.update_workstream(worktree, mutate, root=env.state_root, now=env.now())
    assert written is not None
    return written


def clear_run(worktree: str, *, env: LifecycleEnv) -> Record:
    """Remove any transient manual-command run override from the active cycle."""
    unchanged: list[Record] = []

    def mutate(rec: Record) -> Record | None:
        if "cycle" not in rec or "run" not in rec["cycle"]:
            unchanged.append(rec)
            return None
        del rec["cycle"]["run"]
        return rec

    written = record_write.update_workstream(worktree, mutate, root=env.state_root, now=env.now())
    return unchanged[0] if written is None else written


def _run_finished(run: Mapping[str, Any], next_steps: list[engine.Step], *, completed: engine.Step) -> bool:
    """True when the active manual-command override has reached its boundary and should clear."""
    if not next_steps:
        return True
    target_loop = str(run.get("target_loop") or "")
    target_group = str(run.get("target_group") or target_loop)
    single_round = bool(run.get("single_round", False))
    scope = str(run.get("scope") or "")
    nxt = next_steps[0]
    if single_round:
        if not target_loop:
            return completed.kind == "repair" or nxt.group_id != target_group
        target_round = int(run.get("target_round") or completed.round or 0)
        return nxt.loop != target_loop or nxt.round != target_round
    if scope == "all":
        return nxt.kind not in (*_REVIEW_KINDS, "open-pr") and not (nxt.kind == "stop" and nxt.arg == "findings")
    if target_loop:
        return nxt.loop != target_loop and not (nxt.kind == "stop" and nxt.id == f"{target_loop}.ask")
    if target_group:
        return nxt.group_id != target_group
    return nxt.kind not in _REVIEW_KINDS


def advance(
    worktree: str,
    step_id: str,
    *,
    env: LifecycleEnv,
    head: str = "",
    clean: bool = False,
    significant: bool = False,
    source_of: Callable[[str], str] | None = None,
) -> tuple[Record, bool]:
    """Complete a pending step. Returns (record, manual_run_ended)."""
    repeated: list[Record] = []
    ended: list[bool] = [False]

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
        _freeze_entered_loop_offsets(rec, source_of)
        run = cycle.get("run")
        if isinstance(run, Mapping):
            nxt = pending(rec)
            if _run_finished(run, nxt, completed=step):
                del cycle["run"]
                ended[0] = True
            elif run.get("scope") == "all" and nxt and nxt[0].loop and nxt[0].loop != run.get("target_loop"):
                # Moving from one review loop to the next in `/review-cycle`: update target_loop.
                updated = dict(run)
                updated["target_loop"] = nxt[0].loop
                updated.pop("max_round", None)
                cycle["run"] = updated
        return rec

    written = record_write.update_workstream(worktree, mutate, root=env.state_root, now=env.now())
    if written is None:
        return repeated[0], False
    return _sync_stage(worktree, written, env=env), ended[0]
