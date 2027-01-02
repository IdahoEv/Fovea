"""Instructions for the review, triage and repair steps of a review loop."""

from __future__ import annotations

from fovea.commands import review_bots
from fovea.commands.step_context import StepContext, fill
from fovea.install import assets
from fovea.lifecycle.cycle import engine
from fovea.record import paths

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
        "and record the others as dismissed or deferred; file each deferred one under the project's bookkeeping rule"
    ),
    "defer": (
        "do not ask: record them as deferred (have the agent mark them `deferred` before it plans GitHub actions), "
        "and file each under the project's bookkeeping rule"
    ),
}


def _base(step: engine.Step, ctx: StepContext) -> str:
    """The branch point, or for a chain ticket the commit the previous ticket ended on."""
    if ctx.run_base:
        return ctx.run_base
    if not step.ticket:
        return "origin/<default branch>"
    current = f".t{step.ticket}."
    previous = step.ticket_prefix.replace(current, f".t{step.ticket - 1}.")
    finished = [s for s in ctx.done if s.startswith(previous) and s in ctx.heads]
    return ctx.heads[finished[-1]] if step.ticket > 1 and finished else "origin/<default branch>"


def _fields(step: engine.Step, ctx: StepContext, *, base_override: str = "") -> dict[str, object]:
    return {
        "session": ctx.session,
        "ref": ctx.ref,
        "base": base_override or _base(step, ctx),
        "round": step.round or 1,
        "max_rounds": step.max_rounds or 1,
        # Non-loop review groups share one folder keyed by the group's first review step id.
        "dir": f"$(fovea state-dir)/{paths.review_dir_name(step.group_id or 'once')}",
        "CLAUDE_PLUGIN_ROOT": assets.clone_root(),
    }


def _sources(step: engine.Step, ctx: StepContext, source: str) -> list[str]:
    return [name for name in step.reviews if ctx.source_of(name) == source]


def _scope(step: engine.Step, ctx: StepContext, *, narrow: bool = False) -> str:
    use_narrow = narrow or ctx.run_narrow
    if step.ticket:
        scope = "Scope: this ticket's changes only."
        if use_narrow:
            scope += " Cover design/architecture and obvious correctness bugs only."
        elif step.max_rounds == 1 and not ctx.run:
            scope += " With one round, cover design/architecture and obvious correctness bugs only."
        return scope
    target = "the whole chain" if len(ctx.ticket_ids) > 1 else "the whole branch"
    if use_narrow:
        return f"Scope: {target}. Cover design/architecture and obvious correctness bugs only."
    return f"Scope: {target} (full review)."


def _requests(ctx: StepContext, name: str) -> bool:
    trigger = ctx.values.get(f"reviews.{name}.trigger", "request")
    if trigger != "request" or ctx.values.get(f"reviews.{name}.request", True) is False:
        return False
    reviewer = str(ctx.values.get(f"reviews.{name}.reviewer", "") or "")
    if reviewer:
        try:
            provider = review_bots.load_provider(reviewer)
        except review_bots.ProviderError:
            return False
        if provider is None or provider.request_method == "none":
            return False
    return True


def _comes_after_a_push(ctx: StepContext, name: str) -> bool:
    return ctx.values.get(f"reviews.{name}.trigger") == "push" or _requests(ctx, name)


def _expected_review(step: engine.Step, ctx: StepContext, name: str) -> str:
    # Request-triggered providers always check `--if-idle` so round 2+ after a single-round command still requests.
    if _requests(ctx, name):
        return (
            "Run `fovea request-review --if-idle` to request a review if none is waiting. If it fails, run "
            f'`fovea phase --attn --cause question --request "Review request failed" --session {ctx.session}`, '
            "ask, and do not run `--done`."
        )
    trigger = ctx.values.get(f"reviews.{name}.trigger", "request")
    if (step.round or 1) > 1:
        if trigger == "push":
            return "The last push brings the next review."
        return "No new GitHub review will come: write that to the findings file below, and skip steps 2 and 3."
    if trigger == "open":
        return (
            "The PR open triggers the review automatically; do not run `fovea request-review`. "
            "If the PR already existed before this step, check whether a review is actually pending; "
            "if none is coming, write that to the findings file below and skip steps 2 and 3."
        )
    if trigger == "push":
        return "The PR push triggers the review automatically; do not run `fovea request-review`."
    if trigger == "request" and ctx.values.get(f"reviews.{name}.request", True) is not False:
        return (
            f"No review request action is available for `{name}`. Run "
            f'`fovea phase --attn --cause question --request "No review is coming" --session {ctx.session}`, '
            "then pause and say so."
        )
    return (
        f"No review is coming (`reviews.{name}.request` is false). Run "
        f'`fovea phase --attn --cause question --request "No review is coming" --session {ctx.session}`, '
        "then pause and say so."
    )


def _kickoff(step: engine.Step, ctx: StepContext, mode: str, *, base_override: str = "") -> str:
    bots = [str(ctx.values.get(f"reviews.{n}.reviewer") or "") for n in _sources(step, ctx, "github")]
    return fill(
        "review-kickoff",
        mode=mode,
        sources=", ".join(step.reviews) or "none",
        bots=", ".join(dict.fromkeys(b for b in bots if b)) or "none",
        **_fields(step, ctx, base_override=base_override),
    )


def review(
    step: engine.Step, ctx: StepContext, *, narrow: bool = False, base_override: str = ""
) -> str:
    name = str(step.arg)
    source = ctx.source_of(name)
    fields = _fields(step, ctx, base_override=base_override)
    if source not in ("local", "github"):
        return fill("review-human", review=name, **fields)
    extra: dict[str, object] = {"scope": _scope(step, ctx, narrow=narrow)}
    if source == "github":
        # A loop accepts the round when it ends; a lone step has nothing later to do it.
        accept = "" if step.loop else f", then `fovea phase --review G ok --session {ctx.session}`"
        extra = {"expect": _expected_review(step, ctx, name), "accept": accept}
    return fill(f"review-{source}", review=name, **extra, **fields)


def comments(
    step: engine.Step, ctx: StepContext, *, base_override: str = "", matching_step_id: str = ""
) -> str:
    if matching_step_id:
        start_step = "Do not run `fovea phase --review G next` again; the GitHub round is already running."
        done_cmd = (
            f"`fovea next --done {matching_step_id} --clean --session {ctx.session}`"
            if step.loop
            else f"`fovea next --done {matching_step_id} --session {ctx.session}`"
        )
        empty_action = (
            f"run `fovea phase --review G ok --session {ctx.session}`, report no unresolved comments, "
            f"and advance with {done_cmd}"
        )
    else:
        start_step = f"Run `fovea phase --review G next --session {ctx.session}`."
        empty_action = (
            f"run `fovea phase --review G ok --session {ctx.session}`, report no unresolved comments, and stop"
        )
    return fill(
        "review-comments",
        start_step=start_step,
        empty_action=empty_action,
        **_fields(step, ctx, base_override=base_override),
    )


def triage(
    step: engine.Step, ctx: StepContext, *, base_override: str = "", standalone: bool = False
) -> str:
    fields = _fields(step, ctx, base_override=base_override)
    text = fill("triage", kickoff=_kickoff(step, ctx, "triage", base_override=base_override), **fields)
    when = "If no actionable findings remain (loop ends cleanly)" if standalone else "If you add `--clean`"
    return _with_loop_end(text, step, ctx, when, base_override=base_override)


def repair(
    step: engine.Step,
    ctx: StepContext,
    *,
    mode: str = "",
    allow_request: bool = True,
    base_override: str = "",
    standalone: bool = False,
    unattended: bool = False,
) -> str:
    fields = _fields(step, ctx, base_override=base_override)
    active_mode = mode or ctx.run_mode
    is_unattended = unattended or ctx.run_unattended
    can_request = allow_request and ctx.run_allow_request
    if not is_unattended and active_mode == "quick":
        text = fill("repair-quick", **fields)
    elif not is_unattended and active_mode == "slow":
        text = fill("repair-slow", **fields)
    else:
        else_action = "defer" if is_unattended else step.arg["else"]
        rest = _REST[else_action].format(session=ctx.session)
        text = fill(
            "repair",
            auto=step.arg["auto"],
            other=else_action,
            fixes=_FIXES[step.arg["auto"]],
            rest=rest,
            kickoff=_kickoff(step, ctx, "repair", base_override=base_override),
            **fields,
        )
    if github := _sources(step, ctx, "github"):
        request = "Do not run `fovea request-review`."
        if can_request and step.loop and any(_requests(ctx, name) for name in github):
            request = (
                "If you pushed and another round remains, run `fovea request-review`. If `fovea request-review` fails, "
                f'run `fovea phase --attn --cause question --request "Review request failed" --session {ctx.session}`, '
                "ask, and do not run `--done`."
            )
        names = ", ".join(f"`{name}`" for name in github)
        text += "\n\n" + fill("repair-github", names=names, request=request, **fields)
    if not step.loop:
        return _with_review_end(text, step, ctx, "When this review finishes", base_override=base_override)
    if step.round and step.round == step.max_rounds:
        when = "When this round finishes" if standalone else "This is the last round, so the loop ends here"
        return _with_loop_end(text, step, ctx, when, base_override=base_override)
    when = "If this round changed no code (loop ends cleanly)" if standalone else "If you add `--clean`"
    return _with_loop_end(text, step, ctx, when, base_override=base_override)


def _with_review_end(
    text: str, step: engine.Step, ctx: StepContext, when: str, *, base_override: str = ""
) -> str:
    fields = _fields(step, ctx, base_override=base_override)
    ends = []
    if _sources(step, ctx, "local"):
        ends.append(fill("loop-end-local", **fields))
    if _sources(step, ctx, "github"):
        if step.loop:
            ends.append(fill("loop-end-github", **fields))
        else:
            ends.append(
                f"- GitHub: if the GitHub round is still running (not already accepted on sign-off), run "
                f"`fovea phase --review G ok --session {ctx.session}`, unless you pushed code that no review will see."
            )
    return "\n\n".join([text, f"{when}:", "\n".join(ends)]) if ends else text


def _with_loop_end(
    text: str, step: engine.Step, ctx: StepContext, when: str, *, base_override: str = ""
) -> str:
    if not step.loop:
        return text
    return _with_review_end(text, step, ctx, when, base_override=base_override)


def clean_hint(step: engine.Step, ctx: StepContext) -> str:
    if step.kind == "repair":
        github = _sources(step, ctx, "github")
        unseen = github and not any(_comes_after_a_push(ctx, name) for name in github)
        if unseen and not _sources(step, ctx, "local"):
            return "Add `--clean` if this round changed no code, or if no new GitHub review will come."
        return "Add `--clean` if this round changed no code, and not otherwise."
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


def together(steps: list[engine.Step], ctx: StepContext, *, standalone: bool = False) -> str:
    text = (
        f"Run these {len(steps)} steps together."
        if standalone
        else f"Run these {len(steps)} steps together, and complete each with its own `--done`."
    )
    if any(s.kind == "review" and ctx.source_of(str(s.arg)) == "github" for s in steps):
        text += " Push and start the GitHub poll first."
    return text
