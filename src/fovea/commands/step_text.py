"""The instructions `fovea next` prints for one step, filled from `assets/prompts/steps/`."""

from __future__ import annotations

from dataclasses import dataclass
from string import Template
from typing import Any

from fovea.install import assets
from fovea.lifecycle.cycle import engine


@dataclass(frozen=True)
class StepContext:
    session: str
    ref: str
    ticket_ids: tuple[str, ...]
    values: dict[str, Any]
    cycle: str
    done: tuple[str, ...]
    heads: dict[str, str]


def _fill(name: str, **fields: object) -> str:
    text = assets.read_prompt("steps", f"{name}.md").strip()
    return Template(text).safe_substitute({k: str(v) for k, v in fields.items()})


def _ticket_base(step: engine.Step, ctx: StepContext) -> str:
    """The commit the previous ticket of a chain ended on."""
    current = f".t{step.ticket}."
    previous = step.ticket_prefix.replace(current, f".t{step.ticket - 1}.")
    finished = [s for s in ctx.done if s.startswith(previous) and s in ctx.heads]
    return ctx.heads[finished[-1]] if step.ticket > 1 and finished else "origin/<default branch>"


def _review_loop(step: engine.Step, ctx: StepContext) -> str:
    name = str(step.arg["review"])
    source = str(ctx.values.get(f"reviews.{name}.source", name))
    rounds = step.arg["max_rounds"]
    if source == "github":
        variant = "review-github-unattended" if ctx.cycle == "unattended" else "review-github"
        return _fill(variant, rounds=rounds, session=ctx.session, CLAUDE_PLUGIN_ROOT=assets.clone_root())
    if source != "local":
        return _fill("review-human", review=name, session=ctx.session)
    chain = len(ctx.ticket_ids) > 1
    if chain and step.ticket:
        return _fill("review-local-ticket", base=_ticket_base(step, ctx), rounds=rounds)
    return _fill("review-local-chain" if chain else "review-local", rounds=rounds)


def _build(step: engine.Step, ctx: StepContext) -> str:
    if len(ctx.ticket_ids) > 1 and step.ticket:
        text = _fill(
            "build-ticket",
            ticket=ctx.ticket_ids[step.ticket - 1],
            position=step.ticket,
            count=len(ctx.ticket_ids),
        )
    else:
        text = _fill("build", ref=ctx.ref)
    criteria = str(ctx.values.get("workflow.design_gate") or "")
    if criteria:
        text += "\n\n" + _fill("design-gate", criteria=criteria, session=ctx.session)
    return text


def _stop(step: engine.Step, ctx: StepContext) -> str:
    if step.arg == "findings":
        return _fill("stop-findings", session=ctx.session)
    if step.after == "plan":
        return _fill("stop-plan", ref=ctx.ref, session=ctx.session)
    if step.last:
        return _fill("stop-final-unattended" if ctx.cycle == "unattended" else "stop-final")
    return _fill("stop", session=ctx.session)


def _body(step: engine.Step, ctx: StepContext) -> str:
    chain = len(ctx.ticket_ids) > 1
    if step.kind == engine.REVIEW_LOOP:
        repair = _fill("repair", auto=step.arg["auto"], other=step.arg["else"])
        return f"{_review_loop(step, ctx)}\n\n{repair}"
    if step.kind == "build":
        return _build(step, ctx)
    if step.kind == "stop":
        return _stop(step, ctx)
    if step.kind in ("plan", "open-pr"):
        return _fill(f"{step.kind}-chain" if chain else step.kind, ref=ctx.ref)
    if step.kind == "repair":
        return _fill("repair", auto=step.arg["auto"], other=step.arg["else"])
    if step.kind == "run":
        return _fill("run", command=step.arg)
    if step.kind == "prompt":
        return _fill("prompt", prompt=step.arg)
    source = str(ctx.values.get(f"reviews.{step.arg}.source", step.arg))
    if step.kind == "review" and source not in ("local", "github"):
        return _fill("review-human", review=step.arg, session=ctx.session)
    return _fill(step.kind, review=step.arg)


def _at_the_cap(step: engine.Step) -> str:
    if step.defers:
        return "After the last round, defer any significant findings that remain; do not ask."
    return (
        "Add `--significant` if significant findings remain after the last round and you have not "
        "already asked about them."
    )


def render(step: engine.Step, ctx: StepContext) -> str:
    done = f"fovea next --done {step.id} --session {ctx.session}"
    lines = [f"## step {step.id}: {step.kind}", ""]
    if ctx.cycle == "unattended" and step.kind != "stop":
        lines += [_fill("unattended"), ""]
    lines += [_body(step, ctx), "", f"When done: `{done}`"]
    if step.loop and step.kind != "review":
        lines.append("Add `--clean` if no actionable findings remain.")
    if step.kind == engine.REVIEW_LOOP or (step.loop and step.round == step.max_rounds):
        lines.append(_at_the_cap(step))
    return "\n".join(lines)
