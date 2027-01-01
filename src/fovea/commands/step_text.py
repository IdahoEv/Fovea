"""The instructions `fovea next` prints for one step, filled from `assets/prompts/steps/`."""

from __future__ import annotations

from fovea.commands import review_step_text
from fovea.commands.step_context import StepContext, fill
from fovea.install import assets
from fovea.lifecycle.cycle import engine

__all__ = ["StepContext", "render", "together"]

together = review_step_text.together


def _build(step: engine.Step, ctx: StepContext) -> str:
    if len(ctx.ticket_ids) > 1 and step.ticket:
        text = fill(
            "build-ticket",
            ticket=ctx.ticket_ids[step.ticket - 1],
            position=step.ticket,
            count=len(ctx.ticket_ids),
        )
    else:
        text = fill("build", ref=ctx.ref)
    criteria = str(ctx.values.get("workflow.design_gate") or "")
    if criteria:
        text += "\n\n" + fill("design-gate", criteria=criteria, session=ctx.session)
    return text


def _stop(step: engine.Step, ctx: StepContext) -> str:
    if step.arg == "findings":
        return fill("stop-findings", session=ctx.session)
    if step.after == "plan":
        return fill("stop-plan", ref=ctx.ref, session=ctx.session)
    if step.last:
        if ctx.cycle == "unattended":
            return fill("stop-final-unattended", session=ctx.session)
        return fill("stop-final")
    return fill("stop", session=ctx.session)


def _body(step: engine.Step, ctx: StepContext) -> str:
    chain = len(ctx.ticket_ids) > 1
    if step.kind == "review":
        return review_step_text.review(step, ctx)
    if step.kind == "triage":
        return review_step_text.triage(step, ctx)
    if step.kind == "repair":
        return review_step_text.repair(step, ctx)
    if step.kind == "build":
        return _build(step, ctx)
    if step.kind == "stop":
        return _stop(step, ctx)
    if step.kind in ("plan", "open-pr"):
        return fill(f"{step.kind}-chain" if chain else step.kind, ref=ctx.ref, CLAUDE_PLUGIN_ROOT=assets.clone_root())
    if step.kind == "run":
        return fill("run", command=step.arg)
    return fill("prompt", prompt=step.arg)


def render(step: engine.Step, ctx: StepContext) -> str:
    done = f"fovea next --done {step.id} --session {ctx.session}"
    lines = [f"## step {step.id}: {step.kind}", ""]
    if ctx.cycle == "unattended" and step.kind != "stop":
        lines += [fill("unattended"), ""]
    lines += [_body(step, ctx), "", f"When done: `{done}`"]
    if step.loop and step.kind != "review":
        lines.append(review_step_text.clean_hint(step, ctx))
        if step.kind in ("triage", "repair"):
            lines.append(review_step_text.cap_hint(step))
    return "\n".join(lines)
