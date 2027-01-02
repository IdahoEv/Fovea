"""The cycle snapshot and position stored in the workstream record."""

from __future__ import annotations

import shutil
from collections.abc import Callable, Mapping
from typing import Any

from fovea.lifecycle import reviews
from fovea.lifecycle.context import LifecycleEnv
from fovea.lifecycle.cycle import commands as cycle_cmds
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
    raw_limits = run.get("limits")
    if isinstance(raw_limits, Mapping):
        for loop_id, cap in raw_limits.items():
            if isinstance(loop_id, str) and isinstance(cap, int) and not isinstance(cap, bool) and cap >= 1:
                limits[loop_id] = cap
    return unattended, limits


def active_run(record: Mapping[str, Any], *, session_id: str = "") -> dict[str, Any] | None:
    cycle = record.get("cycle")
    if not isinstance(cycle, Mapping):
        return None
    run = cycle.get("run")
    if not isinstance(run, Mapping):
        return None
    owner = str(run.get("session") or "")
    if session_id and owner and owner != session_id:
        return None
    return dict(run)


def pending(record: Record, *, session_id: str = "") -> list[engine.Step]:
    cycle = record["cycle"]
    run = active_run(record, session_id=session_id)
    effective_cycle = cycle if run is not None else {k: v for k, v in cycle.items() if k != "run"}
    unattended, limits = _run_params(effective_cycle)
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


def _recorded_for_source(record: Mapping[str, Any], source: str) -> int:
    return max(
        (
            int(entry.get("round", 0))
            for entry in record.get("reviews", [])
            if isinstance(entry, Mapping) and str(entry.get("source", "")) == source
        ),
        default=0,
    )


def _update_baseline(rec: Record, step: engine.Step, source_of: Callable[[str], str] | None) -> None:
    """Record rounds consumed by an in-cycle review loop/group so later loops don't deduct them."""
    if source_of is None or not step.reviews:
        return
    baseline = rec["cycle"].setdefault("baseline", {})
    for src in {source_of(name) for name in step.reviews}:
        recorded = _recorded_for_source(rec, src)
        baseline[src] = max(int(baseline.get(src, 0)), recorded)


def _freeze_entered_loop_offsets(rec: Record, source_of: Callable[[str], str] | None) -> bool:
    """Freeze unconsumed prior manual rounds into `cycle['offsets']` once when entering an unstarted loop."""
    if source_of is None or "cycle" not in rec:
        return False
    cycle = rec["cycle"]
    offsets = cycle.setdefault("offsets", {})
    baseline = cycle.setdefault("baseline", {})
    run = cycle.get("run") if isinstance(cycle.get("run"), Mapping) else None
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
        sources = {source_of(name) for name in step.reviews}
        unconsumed = max(
            (max(0, _recorded_for_source(rec, src) - int(baseline.get(src, 0))) for src in sources),
            default=0,
        )
        offsets[step.loop] = unconsumed
        for src in sources:
            baseline[src] = max(int(baseline.get(src, 0)), _recorded_for_source(rec, src))
        changed = True
        # Under an active `/review-cycle`, never let prior manual rounds skip an entered loop completely.
        if (
            run is not None
            and run.get("scope") == "all"
            and not run.get("single_round")
        ):
            rounds = run.get("rounds")
            limits = dict(run.get("limits", {})) if isinstance(run.get("limits"), Mapping) else {}
            if isinstance(rounds, int) and not isinstance(rounds, bool) and rounds >= 1:
                limits[step.loop] = unconsumed + rounds
                updated = dict(run)
                updated["target_loop"] = step.loop
                updated["target_group"] = step.group_id
                updated["target_round"] = unconsumed + 1
                updated["limits"] = limits
                cycle["run"] = updated
                run = updated
            elif unconsumed >= step.declared_max_rounds:
                limits[step.loop] = unconsumed + 1
                updated = dict(run)
                updated["target_loop"] = step.loop
                updated["target_group"] = step.group_id
                updated["target_round"] = unconsumed + 1
                updated["limits"] = limits
                cycle["run"] = updated
                run = updated
        if unconsumed < step.declared_max_rounds:
            break
    return changed


def sync_offsets(
    worktree: str,
    *,
    env: LifecycleEnv,
    source_of: Callable[[str], str],
    session_id: str = "",
) -> Record:
    """Freeze prior manual rounds when entering an unstarted loop, and clear foreign abandoned runs."""
    unchanged: list[Record] = []

    def mutate(rec: Record) -> Record | None:
        mutated = False
        run = rec.get("cycle", {}).get("run")
        if session_id and isinstance(run, Mapping):
            owner = str(run.get("session") or "")
            if owner and owner != session_id:
                del rec["cycle"]["run"]
                mutated = True
        if _freeze_entered_loop_offsets(rec, source_of):
            mutated = True
        if not mutated:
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
                "baseline": {},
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


def advance(
    worktree: str,
    step_id: str,
    *,
    env: LifecycleEnv,
    head: str = "",
    clean: bool = False,
    significant: bool = False,
    source_of: Callable[[str], str] | None = None,
    session_id: str = "",
) -> tuple[Record, bool]:
    """Complete a pending step. Returns (record, manual_run_ended)."""
    repeated: list[Record] = []
    ended: list[bool] = [False]

    def mutate(rec: Record) -> Record | None:
        cycle = rec["cycle"]
        if step_id in cycle["done"]:
            repeated.append(rec)
            return None
        # Clear any abandoned run override owned by a different session before evaluating pending.
        existing_run = cycle.get("run")
        if session_id and isinstance(existing_run, Mapping):
            owner = str(existing_run.get("session") or "")
            if owner and owner != session_id:
                del cycle["run"]
        found = {s.id: s for s in pending(rec, session_id=session_id)}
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
        declared_cap = step.declared_max_rounds or step.max_rounds
        effective_cap = max(declared_cap, step.max_rounds)
        ends_loop = clean or (bool(effective_cap) and step.round >= effective_cap)
        if significant and not step.defers and ends_loop and step.loop not in cycle["ask"]:
            cycle["ask"].append(step.loop)

        run = cycle.get("run")
        if isinstance(run, Mapping):
            nxt_with_run = pending(rec, session_id=session_id)
            # Record any in-loop `stop` steps bypassed by `--unattended` so clearing `run` never resurrects them.
            if run.get("unattended") and step.loop:
                prefix = f"{step.loop}.r{step.round}."
                left_round = (
                    not nxt_with_run
                    or nxt_with_run[0].loop != step.loop
                    or nxt_with_run[0].round != step.round
                )
                nxt_idx = (
                    0
                    if left_round
                    else int(nxt_with_run[0].id.removeprefix(prefix).split(".", 1)[0])
                )
                for stop_id in engine.loop_stops(cycle["steps"], step.loop, step.round):
                    stop_idx = int(stop_id.removeprefix(prefix).split(".", 1)[0])
                    if stop_id not in cycle["done"] and (left_round or stop_idx < nxt_idx):
                        cycle["done"].append(stop_id)
            if cycle_cmds.run_finished(run, nxt_with_run, completed=step, cycle_steps=cycle["steps"]):
                del cycle["run"]
                ended[0] = True
            else:
                # If `/review-cycle` leaves an earlier capped loop to advance past it, exit that loop permanently.
                if (
                    run.get("scope") == "all"
                    and step.loop
                    and (not nxt_with_run or nxt_with_run[0].loop != step.loop)
                    and step.loop not in cycle["exited"]
                ):
                    cycle["exited"].append(step.loop)
                    if significant and not step.defers and step.loop not in cycle["ask"]:
                        cycle["ask"].append(step.loop)

        after_step = pending(rec, session_id=session_id)
        left_group = bool(step.group_id) and (not after_step or after_step[0].group_id != step.group_id)
        if left_group:
            _update_baseline(rec, step, source_of)

        _freeze_entered_loop_offsets(rec, source_of)
        run = cycle.get("run")
        if isinstance(run, Mapping):
            nxt = pending(rec, session_id=session_id)
            if cycle_cmds.run_finished(run, nxt, completed=step, cycle_steps=cycle["steps"]):
                del cycle["run"]
                ended[0] = True
            elif run.get("scope") == "all" and nxt and nxt[0].group_id and nxt[0].group_id != run.get("target_group"):
                cycle["run"] = cycle_cmds.transition_run(run, nxt[0])
        return rec

    written = record_write.update_workstream(worktree, mutate, root=env.state_root, now=env.now())
    if written is None:
        return repeated[0], False
    return _sync_stage(worktree, written, env=env), ended[0]
