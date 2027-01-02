"""Pure planning and run-lifecycle rules for manual review commands on a declared cycle (ADR-0017)."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Any

from fovea.lifecycle.cycle import engine


@dataclass(frozen=True)
class CommandSpec:
    name: str
    scope: str  # "all" | "local" | "github" | "comments"
    single_round: bool
    supports_unattended: bool


REVIEW_COMMANDS: dict[str, CommandSpec] = {
    "review-cycle": CommandSpec("review-cycle", "all", single_round=False, supports_unattended=True),
    "review-round": CommandSpec("review-round", "all", single_round=True, supports_unattended=False),
    "local-review-cycle": CommandSpec("local-review-cycle", "local", single_round=False, supports_unattended=True),
    "local-review-round": CommandSpec("local-review-round", "local", single_round=True, supports_unattended=False),
    "github-review-cycle": CommandSpec("github-review-cycle", "github", single_round=False, supports_unattended=True),
    "github-review-round": CommandSpec("github-review-round", "github", single_round=True, supports_unattended=False),
    "github-review-comments": CommandSpec(
        "github-review-comments", "comments", single_round=True, supports_unattended=False
    ),
}

DEFAULT_REPAIR: dict[str, str] = {"auto": "all", "else": "ask"}
_REVIEW_KINDS = frozenset({"review", "triage", "repair"})


@dataclass(frozen=True)
class ReviewLoop:
    loop_id: str
    reviews: tuple[str, ...]
    max_rounds: int
    repair: dict[str, str]
    steps: tuple[Any, ...]


@dataclass(frozen=True)
class PlanSegment:
    loop_id: str
    reviews: tuple[str, ...]
    start_round: int
    run_rounds: int
    declared_max_rounds: int
    repair: dict[str, str]
    steps: tuple[Any, ...]


@dataclass(frozen=True)
class CommandPlan:
    spec: CommandSpec
    matches_position: bool
    pending_steps: tuple[engine.Step, ...]
    segments: tuple[PlanSegment, ...]
    unattended: bool
    mode: str
    narrow: bool


def _default_steps(reviews: tuple[str, ...], repair: dict[str, str]) -> tuple[Any, ...]:
    review_step: Any = (
        {"parallel": [{"review": name} for name in reviews]}
        if len(reviews) > 1
        else {"review": reviews[0]}
    )
    return (review_step, "triage", {"repair": dict(repair)})


def _loop_repair(steps: list[Any]) -> dict[str, str]:
    for item in steps:
        key, value = engine.split_step(item)
        if key == "repair" and isinstance(value, dict):
            return {"auto": str(value["auto"]), "else": str(value["else"])}
    return dict(DEFAULT_REPAIR)


def _collect_loops(steps: list[Any], *, include_per_ticket: bool, prefix: str = "") -> list[ReviewLoop]:
    loops: list[ReviewLoop] = []
    bare_reviews: list[str] = []
    bare_items: list[Any] = []
    bare_id = ""

    def flush_bare() -> None:
        nonlocal bare_id
        if bare_reviews:
            loops.append(
                ReviewLoop(
                    loop_id=bare_id or "once",
                    reviews=tuple(dict.fromkeys(bare_reviews)),
                    max_rounds=1,
                    repair=_loop_repair(bare_items),
                    steps=tuple(bare_items),
                )
            )
            bare_reviews.clear()
            bare_items.clear()
            bare_id = ""

    for index, item in enumerate(steps, start=1):
        step_id = f"{prefix}{index}"
        key, value = engine.split_step(item)
        if key == "loop":
            flush_bare()
            found = tuple(dict.fromkeys(engine.reviews_in(item)))
            if found:
                loops.append(
                    ReviewLoop(
                        loop_id=step_id,
                        reviews=found,
                        max_rounds=int(value["max_rounds"]),
                        repair=_loop_repair(value["steps"]),
                        steps=tuple(value["steps"]),
                    )
                )
        elif key == "per_ticket":
            flush_bare()
            if include_per_ticket:
                loops.extend(_collect_loops(value, include_per_ticket=True, prefix=f"{step_id}.t1."))
        elif key in ("review", "parallel"):
            found_reviews = engine.reviews_in(item)
            if found_reviews:
                if not bare_reviews:
                    bare_id = step_id
                bare_reviews.extend(found_reviews)
                bare_items.append(item)
            else:
                flush_bare()
        elif key == "repair" and bare_reviews:
            bare_items.append(item)
            flush_bare()
        elif key in ("triage", "stop") and bare_reviews:
            bare_items.append(item)
        else:
            flush_bare()
    flush_bare()
    return loops


def _filter_loops(loops: list[ReviewLoop], source_of: Callable[[str], str], scope: str) -> list[ReviewLoop]:
    filtered: list[ReviewLoop] = []
    for loop in loops:
        if scope == "all":
            kept = loop.reviews
            scoped_steps = loop.steps
        else:
            kept = tuple(n for n in loop.reviews if source_of(n) == scope)
            excluded = {n for n in loop.reviews if source_of(n) != scope}
            scoped_steps = tuple(engine.prune(list(loop.steps), excluded)) if excluded else loop.steps
        if kept and scoped_steps:
            filtered.append(
                ReviewLoop(
                    loop_id=loop.loop_id,
                    reviews=kept,
                    max_rounds=loop.max_rounds,
                    repair=_loop_repair(list(scoped_steps)),
                    steps=scoped_steps,
                )
            )
    return filtered


def extract_loops(
    cycle_steps: list[Any],
    source_of: Callable[[str], str],
    scope: str,
    *,
    fallback_reviews: tuple[str, ...] = (),
) -> list[ReviewLoop]:
    """Return the declared review loops filtered to `scope`, anchored to their cycle loop ids."""
    top = _collect_loops(cycle_steps, include_per_ticket=False)
    with_pt = _collect_loops(cycle_steps, include_per_ticket=True)

    if scope == "comments":
        gh_loops = _filter_loops(top, source_of, "github") or _filter_loops(with_pt, source_of, "github")
        reviews = tuple(dict.fromkeys(n for loop in gh_loops for n in loop.reviews)) or fallback_reviews
        if not reviews:
            return []
        loop_id = gh_loops[0].loop_id if gh_loops else "manual-comments"
        repair = gh_loops[0].repair if gh_loops else dict(DEFAULT_REPAIR)
        return [
            ReviewLoop(
                loop_id=loop_id,
                reviews=reviews,
                max_rounds=1,
                repair=repair,
                steps=_default_steps(reviews, repair),
            )
        ]

    filtered = _filter_loops(top, source_of, scope)
    if scope == "all":
        top_sources = {source_of(n) for loop in filtered for n in loop.reviews}
        extra = [
            loop
            for loop in _filter_loops(with_pt, source_of, "all")
            if loop.loop_id not in {existing.loop_id for existing in filtered}
            and any(source_of(n) not in top_sources for n in loop.reviews)
        ]
        if extra:
            filtered = [*extra, *filtered]
    elif not filtered:
        filtered = _filter_loops(with_pt, source_of, scope)

    if not filtered and fallback_reviews:
        repair = dict(DEFAULT_REPAIR)
        filtered.append(
            ReviewLoop(
                loop_id=f"manual-{scope}",
                reviews=fallback_reviews,
                max_rounds=3,
                repair=repair,
                steps=_default_steps(fallback_reviews, repair),
            )
        )
    return filtered


def _step_sources(step: engine.Step, source_of: Callable[[str], str]) -> set[str]:
    if step.loop and step.reviews:
        return {source_of(name) for name in step.reviews}
    if step.kind == "review":
        return {source_of(str(step.arg))}
    return {source_of(name) for name in step.reviews}


def match_position(
    pending: Collection[engine.Step],
    spec: CommandSpec,
    source_of: Callable[[str], str],
) -> bool:
    """True only when `spec` matches the current pending cycle step(s)."""
    steps = list(pending)
    if not steps:
        return False
    if spec.scope == "comments":
        if not all(s.kind in ("triage", "repair") for s in steps):
            return False
        sources = {src for s in steps for src in _step_sources(s, source_of)}
        return sources == {"github"}
    if not all(s.kind in _REVIEW_KINDS for s in steps):
        return False
    sources = {src for s in steps for src in _step_sources(s, source_of)}
    if not sources:
        return False
    if spec.scope == "all":
        return True
    return sources == {spec.scope}


def recorded_rounds(record: Mapping[str, Any] | None, sources: Collection[str]) -> int:
    """Highest round recorded on the workstream for any source in `sources`."""
    if not record or not sources:
        return 0
    return max(
        (
            int(entry.get("round", 0))
            for entry in record.get("reviews", [])
            if isinstance(entry, Mapping) and str(entry.get("source", "")) in sources
        ),
        default=0,
    )


def build_run_override(
    plan: CommandPlan,
    *,
    session_id: str,
    rounds_override: int | None,
    base_override: str,
) -> dict[str, Any]:
    """Transient `cycle['run']` payload so `fovea next` honors the manual command's options."""
    first = plan.pending_steps[0]
    run: dict[str, Any] = {
        "command": plan.spec.name,
        "scope": plan.spec.scope,
        "session": session_id,
        "single_round": plan.spec.single_round,
        "target_loop": first.loop,
        "target_group": first.group_id,
        "target_round": first.round or 1,
        "mode": plan.mode,
        "unattended": plan.unattended,
        "narrow": plan.narrow,
        "allow_request": not plan.spec.single_round and plan.spec.scope != "comments",
    }
    if base_override:
        run["base"] = base_override
    if not plan.spec.single_round and rounds_override is not None:
        rounds = max(1, rounds_override)
        run["rounds"] = rounds
        if first.loop:
            run["limits"] = {first.loop: (first.round or 1) + rounds - 1}
    return run


def run_finished(
    run: Mapping[str, Any],
    next_steps: list[engine.Step],
    *,
    completed: engine.Step,
    cycle_steps: list[Any],
) -> bool:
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
        if nxt.kind == "stop" and nxt.id == f"{target_loop}.ask":
            return False
        target_round = int(run.get("target_round") or completed.round or 0)
        return nxt.loop != target_loop or nxt.round != target_round
    if scope == "all":
        if target_loop and (nxt.loop == target_loop or (nxt.kind == "stop" and nxt.id == f"{target_loop}.ask")):
            return False
        if target_group and nxt.group_id == target_group:
            return False
        if nxt.kind in _REVIEW_KINDS:
            return False
        if nxt.kind == "open-pr":
            return not engine.has_review_after(cycle_steps, nxt.id)
        return not (nxt.kind == "stop" and nxt.arg == "findings")
    if target_loop:
        return nxt.loop != target_loop and not (nxt.kind == "stop" and nxt.id == f"{target_loop}.ask")
    if target_group:
        return nxt.group_id != target_group
    return nxt.kind not in _REVIEW_KINDS


def transition_run(
    run: Mapping[str, Any],
    nxt: engine.Step,
) -> dict[str, Any]:
    """Update `cycle['run']` when `/review-cycle` crosses from one review loop/group into the next."""
    updated = dict(run)
    updated["target_loop"] = nxt.loop
    updated["target_group"] = nxt.group_id
    updated["target_round"] = nxt.round or 1
    rounds = run.get("rounds")
    if nxt.loop and isinstance(rounds, int) and not isinstance(rounds, bool) and rounds >= 1:
        limits = dict(run.get("limits", {})) if isinstance(run.get("limits"), Mapping) else {}
        limits[nxt.loop] = (nxt.round or 1) + rounds - 1
        updated["limits"] = limits
    return updated


def _prior_rounds(
    record: Mapping[str, Any] | None,
    loop_id: str,
    sources: Collection[str],
) -> int:
    if not record or not sources:
        return 0
    cycle = record.get("cycle")
    if not isinstance(cycle, Mapping):
        return recorded_rounds(record, sources)
    raw_baseline = cycle.get("baseline")
    raw_offsets = cycle.get("offsets")
    baseline: Mapping[str, Any] = raw_baseline if isinstance(raw_baseline, Mapping) else {}
    offsets: Mapping[str, Any] = raw_offsets if isinstance(raw_offsets, Mapping) else {}
    unconsumed = max(
        (max(0, recorded_rounds(record, (src,)) - int(baseline.get(src, 0))) for src in sources),
        default=0,
    )
    if loop_id in offsets:
        return max(0, int(offsets[loop_id])) + unconsumed
    return unconsumed


def plan_command(
    spec: CommandSpec,
    cycle_steps: list[Any],
    *,
    pending: list[engine.Step],
    record: Mapping[str, Any] | None,
    source_of: Callable[[str], str],
    fallback_reviews: tuple[str, ...] = (),
    rounds_override: int | None = None,
    unattended: bool = False,
    mode: str = "default",
    narrow: bool = False,
) -> CommandPlan:
    """Compute whether a manual review command moves cycle position and how many rounds to run."""
    effective_unattended = unattended and spec.supports_unattended
    matches = match_position(pending, spec, source_of)
    loops = extract_loops(cycle_steps, source_of, spec.scope, fallback_reviews=fallback_reviews)
    segments: list[PlanSegment] = []
    for loop in loops:
        loop_sources = {source_of(name) for name in loop.reviews}
        prior = _prior_rounds(record, loop.loop_id, loop_sources)
        if spec.single_round:
            run_rounds = 1
        elif rounds_override is not None:
            run_rounds = max(1, rounds_override)
        else:
            run_rounds = max(1, loop.max_rounds - prior)
        repair = (
            {"auto": loop.repair["auto"], "else": "defer"}
            if effective_unattended
            else dict(loop.repair)
        )
        segments.append(
            PlanSegment(
                loop_id=loop.loop_id,
                reviews=loop.reviews,
                start_round=prior + 1,
                run_rounds=run_rounds,
                declared_max_rounds=loop.max_rounds,
                repair=repair,
                steps=loop.steps,
            )
        )
    return CommandPlan(
        spec=spec,
        matches_position=matches,
        pending_steps=tuple(pending),
        segments=tuple(segments),
        unattended=effective_unattended,
        mode=mode,
        narrow=narrow,
    )
