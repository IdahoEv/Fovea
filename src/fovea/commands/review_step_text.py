"""Instructions for the review, triage and repair steps of a review loop."""

from __future__ import annotations

from fovea.commands.step_context import StepContext, fill
from fovea.install import assets
from fovea.lifecycle.cycle import engine

_FIXES = {
    "all": "`critical`, `major` and `minor`",
    "major": "`critical` and `major`",
    "critical": "`critical`",
    "none": "no",
}
_REST = {
    "ask": (
        "ask which to fix: one self-contained question listing each, after `fovea phase --attn --cause question "
        '--request "Which findings should be fixed?" --session {session}`. Have the agent fix the chosen ones '
        "and record the others as dismissed or deferred"
    ),
    "defer": "do not ask: record them as deferred, and file each under the project's bookkeeping rule",
}


def _base(step: engine.Step, ctx: StepContext) -> str:
    """The branch point, or for a chain ticket the commit the previous ticket ended on."""
    if not step.ticket:
        return "origin/<default branch>"
    current = f".t{step.ticket}."
    previous = step.ticket_prefix.replace(current, f".t{step.ticket - 1}.")
    finished = [s for s in ctx.done if s.startswith(previous) and s in ctx.heads]
    return ctx.heads[finished[-1]] if step.ticket > 1 and finished else "origin/<default branch>"


def _fields(step: engine.Step, ctx: StepContext) -> dict[str, object]:
    return {
        "session": ctx.session,
        "ref": ctx.ref,
        "base": _base(step, ctx),
        "round": step.round or 1,
        "max_rounds": step.max_rounds or 1,
        # Steps outside a loop share one folder, so a later triage finds the review's findings.
        "dir": f"$(fovea state-dir)/review-{step.loop or 'once'}",
        "CLAUDE_PLUGIN_ROOT": assets.clone_root(),
    }


def _sources(step: engine.Step, ctx: StepContext, source: str) -> list[str]:
    return [name for name in step.reviews if ctx.source_of(name) == source]


def _scope(step: engine.Step, ctx: StepContext) -> str:
    if step.ticket:
        scope = "Scope: this ticket's changes only."
        if step.max_rounds == 1:
            scope += " With one round, cover design/architecture and obvious correctness bugs only."
        return scope
    return "Scope: the whole chain." if len(ctx.ticket_ids) > 1 else "Scope: the whole branch."


def review(step: engine.Step, ctx: StepContext) -> str:
    name = str(step.arg)
    source = ctx.source_of(name)
    if source not in ("local", "github"):
        return fill("review-human", review=name, session=ctx.session)
    return fill(f"review-{source}", review=name, scope=_scope(step, ctx), **_fields(step, ctx))


def triage(step: engine.Step, ctx: StepContext) -> str:
    text = fill("triage", sources=", ".join(step.reviews) or "none", **_fields(step, ctx))
    return _with_loop_end(text, step, ctx, "If you add `--clean`")


def repair(step: engine.Step, ctx: StepContext) -> str:
    fields = _fields(step, ctx)
    rest = _REST[step.arg["else"]].format(session=ctx.session)
    text = fill("repair", auto=step.arg["auto"], other=step.arg["else"], fixes=_FIXES[step.arg["auto"]], rest=rest, **fields)
    for name in _sources(step, ctx, "github"):
        text += "\n\n" + fill("repair-github", review=name, **fields)
    if step.round and step.round == step.max_rounds:
        return _with_loop_end(text, step, ctx, "This is the last round, so the loop ends here")
    return _with_loop_end(text, step, ctx, "If you add `--clean`")


def _with_loop_end(text: str, step: engine.Step, ctx: StepContext, when: str) -> str:
    if not step.loop:
        return text
    fields = _fields(step, ctx)
    ends = []
    if _sources(step, ctx, "local"):
        ends.append(fill("loop-end-local", **fields))
    if _sources(step, ctx, "github"):
        ends.append(fill("loop-end-github", **fields))
    return "\n\n".join([text, f"{when}:", "\n".join(ends)]) if ends else text


def clean_hint(step: engine.Step, ctx: StepContext) -> str:
    if step.kind == "repair":
        return "Add `--clean` only if this round changed no code."
    if _sources(step, ctx, "github"):
        return "Add `--clean` if no actionable findings remain and no replies are waiting to be posted."
    return "Add `--clean` if no actionable findings remain."


def cap_hint(step: engine.Step) -> str:
    if step.defers:
        return "When the loop ends, defer any significant findings (`critical` or `major`) that remain; do not ask."
    return (
        "Add `--significant` if `critical` or `major` findings are left unfixed when the loop ends and you "
        "have not already asked about them."
    )


def together(steps: list[engine.Step], ctx: StepContext) -> str:
    text = f"Run these {len(steps)} steps together, and complete each with its own `--done`."
    if any(s.kind == "review" and ctx.source_of(str(s.arg)) == "github" for s in steps):
        text += " Push and start the GitHub poll first."
    return text
