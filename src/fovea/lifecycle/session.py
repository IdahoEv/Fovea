"""Session record use cases: launch declaration, start/resume/clear/fork, end, reconcile, and release."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from fovea.contracts import AgentSessionFacts
from fovea.lifecycle import attention, subagent, throwaway
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import paths, query
from fovea.record import write as record_write
from fovea.record.schema import RecordError
from fovea.record.write import Record

RUNNING = "running"
NOT_RUNNING = "not_running"
REMOVED = "removed"
UNKNOWN = "unknown"

UNLINKING_PURPOSES = ("talk", "governor")
# What an unlinked session is for survives `/clear`; a walkthrough keeps its link, so it never unlinks.
CARRIED_PURPOSES = (*UNLINKING_PURPOSES, "walkthrough")
# An agent left behind by a finished or dropped workstream keeps the name of the folder it worked in,
# wherever it goes next.
CLOSE_REASONS = ("finished", "dropped")

END_REASONS_CLEARING_ATTENTION = {"exit": "session_exit", "clear": "session_clear", "removed": "session_removed"}


class AgentProbe(Protocol):
    """Same-host evidence about one agent tool's sessions (implemented by `adapters/agent/<tool>.py`)."""

    tool: str

    def env_native_id(self) -> str: ...

    def headless_run(self) -> bool:
        """Whether this CLI call runs inside a one-shot agent run (`claude -p`); such a caller is throwaway."""
        ...

    def listed_native_ids(self, cwd: str) -> list[str] | None:
        """Native IDs the agent lists for `cwd`, newest first; None when the tool keeps no such list."""
        ...

    def running_state(self, record: Record, caller_native_id: str = "") -> str: ...


class CallingSessionError(Exception):
    def __init__(self, message: str, candidates: tuple[str, ...] = ()) -> None:
        self.candidates = candidates
        super().__init__(message)


@dataclass(frozen=True)
class StartResult:
    record: Record
    created: bool
    linked: bool
    messages: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReconcileResult:
    record: Record
    reopened: bool
    demoted: bool
    cleared: tuple[dict[str, Any], ...] = ()
    messages: tuple[str, ...] = ()


@dataclass
class ReleaseReport:
    destroyed: list[str] = field(default_factory=list)
    unlinked: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)


def session_id_of(tool: str, native_id: str) -> str:
    return f"{tool}-{native_id}"


def split_session_id(session_id: str) -> tuple[str, str]:
    tool, sep, native = session_id.partition("-")
    if not sep or not tool or not native:
        raise ValueError(f"session id must be <tool>-<native_id>, got {session_id!r}")
    return tool, native


def session_context(record: Record) -> dict[str, Any]:
    ctx: dict[str, Any] = {"tool": record.get("tool", ""), "session_id": record.get("id", "")}
    if record.get("workstream_id"):
        ctx["workstream_id"] = record["workstream_id"]
    if record.get("repo"):
        ctx["repo"] = record["repo"]
    return ctx


def _repo_for(cwd: str) -> str:
    root = paths.find_worktree_root(cwd) if cwd else None
    gitdir = paths.git_dir(root) if root is not None else None
    return paths.repo_slug(gitdir) if gitdir is not None else (Path(cwd).name if cwd else "")


def _unrecorded_stub(facts: AgentSessionFacts) -> Record:
    """Never written: stands in for the record a throwaway run does not get."""
    stub: Record = {
        "id": session_id_of(facts.tool, facts.native_id),
        "tool": facts.tool,
        "native_id": facts.native_id,
        "state": "open",
        "unrecorded": True,
    }
    if facts.cwd:
        stub["cwd"] = facts.cwd
    return stub


def is_unrecorded(record: Record) -> bool:
    return bool(record.get("unrecorded"))


def _new_record(facts: AgentSessionFacts, now: str) -> Record:
    rec: Record = {
        "schema_version": 0,
        "id": session_id_of(facts.tool, facts.native_id),
        "tool": facts.tool,
        "native_id": facts.native_id,
        "state": "open",
        "started_at": now,
    }
    repo = facts.repo or _repo_for(facts.cwd)
    if repo:
        rec["repo"] = repo
    if facts.cwd:
        rec["cwd"] = facts.cwd
    return rec


def _refresh_facts(rec: Record, facts: AgentSessionFacts) -> None:
    if facts.cwd:
        rec["cwd"] = facts.cwd
    if facts.transcript_path:
        rec["transcript_path"] = facts.transcript_path
    if facts.pid is not None:
        proc: dict[str, Any] = {"pid": facts.pid}
        if facts.process_started_at:
            proc["started_at"] = facts.process_started_at
        rec["process"] = proc


def _apply_declaration(rec: Record, declaration: Record) -> bool:
    linked = False
    if declaration.get("workstream_id"):
        rec["workstream_id"] = declaration["workstream_id"]
        rec["role"] = declaration.get("role") or "helper"
        linked = True
    if declaration.get("purpose"):
        rec["purpose"] = declaration["purpose"]
        rec["purpose_source"] = declaration.get("purpose_source") or "launcher"
    if declaration.get("goal"):
        rec["goal"] = declaration["goal"]
        rec["goal_source"] = declaration.get("goal_source") or "launcher"
    if declaration.get("herdr"):
        rec["herdr"] = declaration["herdr"]
    if declaration.get("launch_id"):
        rec["launch_id"] = declaration["launch_id"]
    if declaration.get("handoff_from"):
        rec["handoff_from"] = declaration["handoff_from"]
    if declaration.get("parent_id"):
        rec["parent_id"] = declaration["parent_id"]
    if declaration.get("parent_unresolved"):
        rec["parent_unresolved"] = True
    return linked


def _emit_linked(env: LifecycleEnv, rec: Record, reason: str, replaced: str = "") -> None:
    fields: dict[str, Any] = {"role": rec.get("role", "helper"), "reason": reason}
    if replaced:
        fields["replaced_session_id"] = replaced
    env.emitter.emit_best_effort("session.linked", fields, context=session_context(rec))


def demote_other_leads(workstream_id: str, keep_id: str, *, env: LifecycleEnv, reason: str) -> list[str]:
    """Make `keep_id` the only lead: every other lead record of the workstream becomes a helper."""
    demoted: list[str] = []
    for other in query.list_sessions(env.state_root):
        if other.get("workstream_id") != workstream_id or other.get("role") != "lead" or other["id"] == keep_id:
            continue

        def to_helper(rec: Record | None) -> Record | None:
            if rec is None or rec.get("workstream_id") != workstream_id or rec.get("role") != "lead":
                return None
            rec["role"] = "helper"
            return rec

        written = record_write.update_session(other["id"], to_helper, root=env.state_root, now=env.now())
        if written is not None:
            demoted.append(written["id"])
            _emit_linked(env, written, reason)
    return demoted


def prepare_launch(
    worktree: str | Path,
    *,
    tool: str,
    env: LifecycleEnv,
    workstream_id: str = "",
    role: str = "",
    purpose: str = "",
    goal: str = "",
    launch_id: str = "",
    handoff_from: str = "",
    herdr: dict[str, Any] | None = None,
) -> Path:
    """Declare a launch before the launcher spawns a session whose native ID is not yet known."""
    declaration: Record = {"tool": tool, "purpose_source": "launcher", "created_at": env.now()}
    if workstream_id:
        declaration["workstream_id"] = workstream_id
        declaration["role"] = role or "helper"
    if purpose:
        declaration["purpose"] = purpose
    if goal:
        declaration["goal"] = goal
        declaration["goal_source"] = "launcher"
    if launch_id:
        declaration["launch_id"] = launch_id
    if handoff_from:
        declaration["handoff_from"] = handoff_from
    if herdr:
        declaration["herdr"] = herdr
    return record_write.write_pending_launch(worktree, declaration, root=env.state_root)


def discard_pending_launch(worktree: str | Path, *, tool: str, env: LifecycleEnv) -> None:
    """Remove this tool's pending launch after a failed spawn so no later session links by mistake."""
    record_write.take_pending_launch(worktree, tool, now=env.now(), root=env.state_root)


def _names_new_parent(declaration: Record | None, rec: Record) -> bool:
    return bool(declaration and declaration.get("parent_id") and not rec.get("parent_id"))


def start(
    facts: AgentSessionFacts,
    *,
    env: LifecycleEnv,
    declaration: Record | None = None,
    link_reason: str = "declared",
    apply_existing: bool = False,
) -> StartResult:
    """Create (or refresh) the record for a session, applying a launcher declaration on creation."""
    now = env.now()
    sid = session_id_of(facts.tool, facts.native_id)
    if query.read_session(sid, env.state_root) is None and not throwaway.should_record(facts, declaration):
        return StartResult(_unrecorded_stub(facts), False, False, ())
    outcome: dict[str, bool] = {"created": False, "linked": False}

    def mutate(rec: Record | None) -> Record:
        if rec is None:
            rec = _new_record(facts, now)
            outcome["created"] = True
            if declaration is not None:
                outcome["linked"] = _apply_declaration(rec, declaration)
        elif apply_existing and (rec.get("parent_unresolved") or _names_new_parent(declaration, rec)):
            rec.pop("parent_unresolved", None)
            if declaration is not None:
                outcome["linked"] = _apply_declaration(rec, _preserving_existing_link(declaration, rec))
        _refresh_facts(rec, facts)
        return rec

    written = record_write.update_session(sid, mutate, root=env.state_root, now=now)
    assert written is not None
    messages: list[str] = []
    if outcome["linked"]:
        _emit_linked(env, written, link_reason)
        if written.get("role") == "lead":
            demoted = demote_other_leads(written["workstream_id"], sid, env=env, reason="takeover")
            messages.extend(f"{d} is now a helper" for d in demoted)
    return StartResult(written, outcome["created"], outcome["linked"], tuple(messages))


def _take_pending_launch(cwd: str, tool: str, env: LifecycleEnv) -> Record | None:
    worktree = paths.find_worktree_root(cwd) if cwd else None
    if worktree is None:
        return None
    return record_write.take_pending_launch(worktree, tool, now=env.now(), root=env.state_root)


def _preserving_existing_link(declaration: Record, existing: Record) -> Record:
    preserved = dict(declaration)
    if existing.get("workstream_id") or existing.get("purpose") in UNLINKING_PURPOSES:
        preserved.pop("workstream_id", None)
        preserved.pop("role", None)
    if existing.get("purpose"):
        preserved.pop("purpose", None)
        preserved.pop("purpose_source", None)
    if existing.get("goal"):
        preserved.pop("goal", None)
        preserved.pop("goal_source", None)
    return preserved


def _recovered_declaration(existing: Record, pending: Record | None) -> Record | None:
    if pending is None:
        return None
    return _preserving_existing_link(pending, existing)


def start_from_pending(facts: AgentSessionFacts, *, env: LifecycleEnv, create: bool = True) -> StartResult:
    """First sight of a session: consume a matching pending launch for its worktree, else stay unlinked.

    With `create` off, an unseen session records only through a declaration, never on its own facts:
    agy's print-mode signal exists only on the SessionStart payload, so a later event cannot re-derive
    the headless decision its start was denied for.
    """
    existing = query.read_session(session_id_of(facts.tool, facts.native_id), env.state_root)
    if existing is not None:
        return start(facts, env=env)
    declaration = _take_pending_launch(facts.cwd, facts.tool, env)
    if declaration is None and not create:
        return StartResult(_unrecorded_stub(facts), False, False, ())
    return start(facts, env=env, declaration=declaration, link_reason="declared")


def _carry_over(old: Record, new: Record, *, linked_reason: str) -> bool:
    """Copy link, role, purpose and goal from a predecessor (`/clear`) or original (fork) record."""
    if old.get("goal"):
        new["goal"] = old["goal"]
        new["goal_source"] = old.get("goal_source", "launcher")
    if old.get("workstream_id"):
        new["workstream_id"] = old["workstream_id"]
        new["role"] = "lead" if linked_reason == "clear" and old.get("role") == "lead" else "helper"
        if old.get("purpose"):
            new["purpose"] = old["purpose"]
            new["purpose_source"] = old.get("purpose_source", "launcher")
        return True
    if old.get("purpose") in CARRIED_PURPOSES:
        new["purpose"] = old["purpose"]
        new["purpose_source"] = old.get("purpose_source", "user")
    return False


def _find_clear_predecessor(facts: AgentSessionFacts, root: Path | None) -> Record | None:
    if facts.previous_native_id:
        return query.read_session(session_id_of(facts.tool, facts.previous_native_id), root)
    if facts.pid is None:
        return None
    new_id = session_id_of(facts.tool, facts.native_id)
    candidates = [
        rec
        for rec in query.list_sessions(root)
        if rec.get("tool") == facts.tool
        and rec.get("id") != new_id
        and isinstance(rec.get("process"), dict)
        and rec["process"].get("pid") == facts.pid
        and (rec.get("state") == "open" or rec.get("end_reason") == "clear")
    ]
    candidates.sort(key=lambda r: str(r.get("updated_at", "")))
    return candidates[-1] if candidates else None


def start_after_clear(facts: AgentSessionFacts, *, env: LifecycleEnv) -> StartResult:
    """`/clear` with a new ID: end the predecessor (`clear`) and carry its link/role/purpose over."""
    now = env.now()
    new_id = session_id_of(facts.tool, facts.native_id)
    if query.read_session(new_id, env.state_root) is not None:
        return start(facts, env=env)
    old = _find_clear_predecessor(facts, env.state_root)
    if old is None:
        return start(facts, env=env)
    if not throwaway.should_record(facts, None):
        # The cleared record still ends; a throwaway successor just gets no record of its own.
        end(old["id"], reason="clear", env=env, destroy_unlinked=False)
        latest = query.read_session(old["id"], env.state_root)
        # A linked predecessor keeps its ended record, as in an interactive `/clear` that carries nothing.
        if latest is not None and not latest.get("workstream_id") and not attention.open_entries(latest):
            destroy(old["id"], env=env)
        return StartResult(_unrecorded_stub(facts), False, False, ())

    end(old["id"], reason="clear", env=env, destroy_unlinked=False)
    carried: dict[str, bool] = {"linked": False}

    def mutate(rec: Record | None) -> Record:
        rec = rec or _new_record(facts, now)
        rec["previous_id"] = old["id"]
        carried["linked"] = _carry_over(old, rec, linked_reason="clear")
        _refresh_facts(rec, facts)
        return rec

    written = record_write.update_session(new_id, mutate, root=env.state_root, now=now)
    assert written is not None
    messages: list[str] = []
    if carried["linked"]:
        _emit_linked(env, written, "clear")
        if written.get("role") == "lead":
            demote_other_leads(written["workstream_id"], new_id, env=env, reason="clear")
    else:
        latest = query.read_session(old["id"], env.state_root)
        if latest is not None and not attention.open_entries(latest):
            destroy(old["id"], env=env)
    return StartResult(written, True, carried["linked"], tuple(messages))


def start_fork(facts: AgentSessionFacts, *, env: LifecycleEnv) -> StartResult:
    """Fork: the original is unchanged; the fork is a helper if the original is linked."""
    now = env.now()
    new_id = session_id_of(facts.tool, facts.native_id)
    original = (
        query.read_session(session_id_of(facts.tool, facts.previous_native_id), env.state_root)
        if facts.previous_native_id
        else None
    )
    if original is None or query.read_session(new_id, env.state_root) is not None:
        return start(facts, env=env)
    if not throwaway.should_record(facts, None):
        return StartResult(_unrecorded_stub(facts), False, False, ())
    carried: dict[str, bool] = {"linked": False}

    def mutate(rec: Record | None) -> Record:
        rec = rec or _new_record(facts, now)
        carried["linked"] = _carry_over(original, rec, linked_reason="fork")
        _refresh_facts(rec, facts)
        return rec

    written = record_write.update_session(new_id, mutate, root=env.state_root, now=now)
    assert written is not None
    if carried["linked"]:
        _emit_linked(env, written, "fork")
    return StartResult(written, True, carried["linked"])


def adopt_parked(job_id: str, parked_id: str, *, env: LifecycleEnv) -> None:
    """A parked session goes on in a background job, which takes over its link and purpose."""
    parked = query.read_session(parked_id, env.state_root)
    if parked is None:
        return
    carried: dict[str, bool] = {"linked": False}

    def mutate(rec: Record | None) -> Record | None:
        if rec is None or not query.takes_over(rec, parked_id):
            return None
        carried["linked"] = _carry_over(parked, rec, linked_reason="clear")
        rec["previous_id"] = parked_id
        return rec

    written = record_write.update_session(job_id, mutate, root=env.state_root, now=env.now())
    if written is not None and carried["linked"]:
        _emit_linked(env, written, "fork")
        if written.get("role") == "lead":
            demote_other_leads(written["workstream_id"], job_id, env=env, reason="fork")


def end(session_id: str, *, reason: str, env: LifecycleEnv, destroy_unlinked: bool = True) -> Record | None:
    """Mark a session ended. Exit/clear/removal clear its alerts; an unknown end keeps them.

    An unlinked session with no open alert is destroyed once it ends (removal isn't detectable).
    """
    now = env.now()
    cleared: list[dict[str, Any]] = []

    def mutate(rec: Record | None) -> Record | None:
        if rec is None:
            return None
        rec["state"] = "ended"
        rec["end_reason"] = reason
        if reason in END_REASONS_CLEARING_ATTENTION:
            cleared.extend(attention.clear_entries(rec, now=now))
        return rec

    written = record_write.update_session(session_id, mutate, root=env.state_root, now=now)
    if written is None:
        return None
    if cleared:
        attention.emit_closed(
            env,
            cleared,
            cleared_by=END_REASONS_CLEARING_ATTENTION[reason],
            resolution="cancelled",
            context=session_context(written),
        )
    if (
        destroy_unlinked
        and reason in ("exit", "removed")
        and not written.get("workstream_id")
        and not attention.open_entries(written)
    ):
        destroy(session_id, env=env)
    return written


def set_activity(session_id: str, value: str, *, env: LifecycleEnv) -> Record | None:
    now = env.now()

    def mutate(rec: Record | None) -> Record | None:
        if rec is None:
            return None
        rec["activity"] = {"value": value, "updated_at": now}
        return rec

    return record_write.update_session(session_id, mutate, root=env.state_root, now=now)


def capture_terminal(session_id: str, terminal: str, core_id: str, *, env: LifecycleEnv) -> Record | None:
    """The session's own report of where it runs. The time tells a later program in the same terminal apart."""
    now = env.now()

    def mutate(rec: Record | None) -> Record | None:
        if rec is None:
            return None
        rec["herdr"] = {"terminal": terminal, "core_id": core_id, "captured_at": now}
        return rec

    return record_write.update_session(session_id, mutate, root=env.state_root, now=now)


def reconcile(
    session_id: str,
    *,
    env: LifecycleEnv,
    clear_attention: bool,
    activity: str = "working",
    preserve_ended: bool = False,
) -> ReconcileResult:
    """The `fovea prompt` / `fovea phase` reconciliation: reopen, report role, clear stale alerts."""
    now = env.now()
    state: dict[str, Any] = {"reopened": False, "demoted": False, "cleared": []}

    def mutate(rec: Record | None) -> Record:
        if rec is None:
            raise RecordError(f"no session record {session_id}")
        if clear_attention:
            state["cleared"] = attention.clear_entries(rec, now=now)
        if rec.get("state") == "ended":
            if preserve_ended:
                return rec
            state["demoted"] = rec.get("end_reason") == "replaced" and rec.get("role") == "helper"
            rec["state"] = "open"
            rec.pop("end_reason", None)
            state["reopened"] = True
        if activity:
            rec["activity"] = {"value": activity, "updated_at": now}
        return rec

    written = record_write.update_session(session_id, mutate, root=env.state_root, now=now)
    assert written is not None
    if state["cleared"]:
        attention.emit_closed(
            env, state["cleared"], cleared_by="reply", resolution="answered", context=session_context(written)
        )
    if state["reopened"] and written.get("workstream_id"):
        _emit_linked(env, written, "resume")
    messages = [role_line(written)]
    if state["demoted"]:
        messages.append(
            "warning: another session took over as lead while this one was inactive; "
            "this session is now a helper. Do not move the workstream forward without asking."
        )
    return ReconcileResult(
        written, state["reopened"], state["demoted"], tuple(state["cleared"]), tuple(messages)
    )


def role_line(record: Record) -> str:
    if record.get("workstream_id"):
        return f"role: {record.get('role', 'helper')} (workstream {record['workstream_id']})"
    return "role: unlinked"


def link(session_id: str, workstream_id: str, role: str, *, reason: str, env: LifecycleEnv) -> Record:
    now = env.now()

    def mutate(rec: Record | None) -> Record:
        if rec is None:
            raise RecordError(f"no session record {session_id}")
        rec["workstream_id"] = workstream_id
        rec["role"] = role
        rec.pop("finished_cwd", None)
        return rec

    written = record_write.update_session(session_id, mutate, root=env.state_root, now=now)
    assert written is not None
    _emit_linked(env, written, reason)
    if role == "lead":
        demote_other_leads(workstream_id, session_id, env=env, reason=reason)
    return written


def unlink(session_id: str, *, reason: str, env: LifecycleEnv) -> Record | None:
    now = env.now()
    before: dict[str, Any] = {}

    def mutate(rec: Record | None) -> Record | None:
        if rec is None or not rec.get("workstream_id"):
            return None
        before.update(rec)
        rec.pop("workstream_id", None)
        rec.pop("role", None)
        if reason in CLOSE_REASONS and rec.get("cwd"):
            rec["finished_cwd"] = rec["cwd"]
        return rec

    written = record_write.update_session(session_id, mutate, root=env.state_root, now=now)
    if written is not None:
        env.emitter.emit_best_effort("session.unlinked", {"reason": reason}, context=session_context(before))
    return written


def set_purpose(session_id: str, purpose: str, *, source: str, env: LifecycleEnv) -> Record:
    """Set purpose; talk/governor removes the link. An agent's guess never overrides a user's purpose."""
    now = env.now()

    def mutate(rec: Record | None) -> Record | None:
        if rec is None:
            raise RecordError(f"no session record {session_id}")
        if source == "agent" and rec.get("purpose_source") == "user":
            return None
        rec["purpose"] = purpose
        rec["purpose_source"] = source
        if purpose == "governor":
            rec.pop("goal", None)
            rec.pop("goal_source", None)
        return rec

    written = record_write.update_session(session_id, mutate, root=env.state_root, now=now)
    current = written or query.read_session(session_id, env.state_root)
    assert current is not None
    if written is not None and purpose in UNLINKING_PURPOSES:
        return unlink(session_id, reason="purpose", env=env) or current
    return current


def set_goal(session_id: str, goal: str, *, source: str, env: LifecycleEnv) -> None:
    """Record what an existing session is about; an empty goal changes nothing."""
    text = " ".join(goal.split())
    if not text:
        return

    def mutate(rec: Record | None) -> Record:
        if rec is None:
            raise RecordError(f"no session record {session_id}")
        rec["goal"] = text
        rec["goal_source"] = source
        return rec

    record_write.update_session(session_id, mutate, root=env.state_root, now=env.now())


def set_summary(session_id: str, text: str, *, source: str, env: LifecycleEnv) -> Record | None:
    """Returns None, writing nothing, when `source` may not replace the user's own summary."""
    summary = " ".join(text.split())
    if not summary:
        raise ValueError("the summary is empty")

    def mutate(rec: Record | None) -> Record | None:
        if rec is None:
            raise RecordError(f"no session record {session_id}")
        if source != "user" and rec.get("summary_source") == "user":
            return None
        rec["summary"] = summary
        rec["summary_source"] = source
        return rec

    return record_write.update_session(session_id, mutate, root=env.state_root, now=env.now())


def destroy(
    session_id: str,
    *,
    env: LifecycleEnv,
    tickets: list[dict[str, str]] | None = None,
    workstream_id: str = "",
) -> Record | None:
    """Delete a session record after `session.destroyed` is logged (kept on disk if logging fails)."""

    def log_destroyed(record: Record) -> object:
        fields: dict[str, Any] = {"tool": record.get("tool", ""), "native_id": record.get("native_id", "")}
        if record.get("transcript_path"):
            fields["transcript_path"] = record["transcript_path"]
        else:
            fields["transcript_gap"] = "unsupported"
        context = session_context(record)
        if workstream_id and not context.get("workstream_id"):
            context["workstream_id"] = workstream_id
        if tickets:
            context["tickets"] = tickets
        return env.emitter.emit("session.destroyed", fields, context=context)

    gate = log_destroyed if env.emitter.enabled else None
    return record_write.destroy_session(session_id, before_delete=gate, root=env.state_root)


def _open_for(tool: str, cwd: str, root: Path | None) -> list[Record]:
    target = str(Path(cwd).resolve())
    return [
        rec
        for rec in query.list_sessions(root)
        if rec.get("tool") == tool
        and rec.get("state") == "open"
        and isinstance(rec.get("cwd"), str)
        and str(Path(rec["cwd"]).resolve()) == target
    ]


@dataclass(frozen=True)
class Resolution:
    record: Record
    created: bool
    via: str  # "flag" | "env" | "pending" | "agent-list" | "cwd"
    messages: tuple[str, ...] = ()


def resolve_calling(
    *,
    cwd: str,
    probe: AgentProbe,
    env: LifecycleEnv,
    explicit_id: str = "",
    process: tuple[int, str] | None = None,
) -> Resolution:
    """Identify the session running a CLI command with no hook payload (ADR-0004 E1 cascade)."""
    tool = probe.tool
    pid, started = process if process is not None else (None, "")

    def facts_for(native_id: str) -> AgentSessionFacts:
        return AgentSessionFacts(
            tool=tool, native_id=native_id, cwd=cwd, pid=pid, process_started_at=started,
            headless=probe.headless_run(),
        )

    def throwaway_error(record: Record) -> CallingSessionError:
        return CallingSessionError(
            f"the calling {tool} session {record['id']} is a throwaway run (headless or a scratch folder); "
            "it gets no record"
        )

    def ensure(native_id: str, via: str) -> Resolution:
        existing = query.read_session(session_id_of(tool, native_id), env.state_root)
        if existing is None or existing.get("parent_unresolved"):
            lookup = subagent.declaration_for(probe, tool, native_id, env.state_root)
            if lookup.unresolved:
                declaration: Record = {**(lookup.declaration or {}), "parent_unresolved": True}
            else:
                declaration = lookup.declaration or {}
            if lookup.unresolved or lookup.declaration is not None:
                # A child never consumes a pending launch: that one is waiting for a launched session.
                result = start(
                    facts_for(native_id), env=env, declaration=declaration,
                    link_reason="subagent", apply_existing=True,
                )
            elif existing is not None:
                pending = _take_pending_launch(cwd, tool, env)
                result = start(
                    facts_for(native_id), env=env,
                    declaration=_recovered_declaration(existing, pending),
                    link_reason="declared", apply_existing=True,
                )
            else:
                result = start_from_pending(facts_for(native_id), env=env)
        else:
            result = start_from_pending(facts_for(native_id), env=env)
        if is_unrecorded(result.record):
            raise throwaway_error(result.record)
        return Resolution(result.record, result.created, via, result.messages)

    if explicit_id:
        flag_tool, native = split_session_id(explicit_id)
        if flag_tool != tool:
            probe_tool_mismatch = f"--session {explicit_id} is a {flag_tool} session, but this is {tool}"
            raise CallingSessionError(probe_tool_mismatch)
        return ensure(native, "flag")

    env_native = probe.env_native_id()
    if env_native:
        return ensure(env_native, "env")

    worktree = paths.find_worktree_root(cwd)
    listed = probe.listed_native_ids(cwd)
    recorded = {rec.get("native_id") for rec in query.list_sessions(env.state_root) if rec.get("tool") == tool}
    unrecorded = [n for n in (listed or []) if n not in recorded]

    if worktree is not None and unrecorded:
        pending = record_write.peek_pending_launch(worktree, tool, now=env.now(), root=env.state_root)
        if pending is not None:
            return ensure(unrecorded[0], "pending")
    if unrecorded:
        result = start(facts_for(unrecorded[0]), env=env)
        if is_unrecorded(result.record):
            raise throwaway_error(result.record)
        return Resolution(result.record, result.created, "agent-list", result.messages)

    candidates = _open_for(tool, cwd, env.state_root)
    if len(candidates) == 1:
        return Resolution(candidates[0], False, "cwd")
    if candidates:
        ids = tuple(sorted(c["id"] for c in candidates))
        raise CallingSessionError(
            f"several open {tool} sessions in {cwd}; pass --session <id>: " + ", ".join(ids), ids
        )
    raise CallingSessionError(
        f"cannot identify the calling {tool} session in {cwd}; pass --session <tool>-<native_id>"
    )


RunningCheck = Callable[[Record], str]


def destroy_for_close(
    session_id: str,
    *,
    reason: str,
    env: LifecycleEnv,
    tickets: list[dict[str, str]] | None = None,
    workstream_id: str = "",
) -> list[dict[str, Any]]:
    """Clear alerts, unlink from a workstream, and destroy a session record during close."""
    current = query.read_session(session_id, env.state_root)
    if current is None:
        return []
    cleared = attention.clear_session(session_id, cleared_by="destroyed", resolution="cancelled", env=env)
    linked = bool(current.get("workstream_id"))
    effective = workstream_id or (str(current.get("workstream_id") or "") if linked else "")
    if linked:
        unlink(session_id, reason=reason, env=env)
    destroy(session_id, env=env, tickets=tickets, workstream_id=effective)
    return cleared


def release_for_close(
    workstream_id: str,
    *,
    outcome: str,
    running_check: RunningCheck,
    env: LifecycleEnv,
    tickets: list[dict[str, str]] | None = None,
    caller_id: str = "",
) -> ReleaseReport:
    """Before `/finalize` or drop destroys a workstream: destroy linked sessions not known to be running,
    since some agents can never confirm a stop. The caller, running sessions and open alerts are unlinked."""
    report = ReleaseReport()
    reason = "finished" if outcome == "finished" else "dropped"
    for rec in query.list_sessions(env.state_root):
        if rec.get("workstream_id") != workstream_id:
            continue
        state = running_check(rec)
        if state == RUNNING or rec["id"] == caller_id:
            unlink(rec["id"], reason=reason, env=env)
            report.unlinked.append(rec["id"])
        elif attention.open_entries(rec) and state != REMOVED:
            unlink(rec["id"], reason=reason, env=env)
            report.kept.append(rec["id"])
        else:
            destroy(rec["id"], env=env, tickets=tickets)
            report.destroyed.append(rec["id"])
    return report
