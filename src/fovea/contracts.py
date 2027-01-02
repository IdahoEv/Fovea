"""Frozen fact and use-case dataclasses shared across layers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class HerdrMachine:
    name: str
    core_id: str


@dataclass(frozen=True)
class TerminalFacts:
    """A live terminal on this host's herdr core, and what runs in it now."""

    terminal: str
    tool: str = ""
    pid: int = 0
    argv: tuple[str, ...] = ()
    started_at: str = ""
    labels: Mapping[str, str] = field(default_factory=dict)
    status: str = ""
    status_at: str = ""
    children: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    title: str = ""


@dataclass(frozen=True)
class TicketFact:
    provider: str
    id: str
    url: str = ""
    title: str = ""
    body: str = ""
    state: str = ""
    type: str = ""
    labels: tuple[str, ...] = ()
    estimate: str = ""
    parent: str = ""


@dataclass(frozen=True)
class RepoFacts:
    root: str
    common_dir: str
    git_dir: str
    repo: str
    branch: str
    default_branch: str = "main"
    dirty: bool = False
    ahead: int = 0
    behind: int = 0


@dataclass(frozen=True)
class TreeState:
    """A checkout's local state. `ahead` and `behind` are against `compared_with`, empty when there's nothing to."""

    readable: bool = True
    branch: str = ""
    changed: int = 0
    untracked: int = 0
    ahead: int = 0
    behind: int = 0
    compared_with: str = ""


@dataclass(frozen=True)
class PrFacts:
    number: int
    state: str
    url: str = ""
    title: str = ""
    head: str = ""
    head_source: str = ""
    merged_at: str = ""
    checks_passed: bool | None = None
    approved: bool | None = None
    mergeable_clean: bool | None = None
    base: str = ""
    merge_commit: str = ""


@dataclass(frozen=True)
class CommitCheck:
    """One check run or commit status reported for a commit."""

    name: str
    status: str  # passing | failing | pending | unknown
    url: str = ""


@dataclass(frozen=True)
class PrStatus:
    """One read of a PR's merge inputs. `unknown` means GitHub did not say, never that it passed."""

    number: int
    state: str  # open | merged | closed
    head: str = ""
    checks: str = "unknown"  # passing | failing | pending | none | unknown
    approval: str = "unknown"  # approved | changes_requested | review_required | none | unknown
    conflicts: str = "unknown"  # clean | conflicting | unknown
    draft: bool = False
    merged_at: str = ""
    url: str = ""


@dataclass(frozen=True)
class AgentSessionFacts:
    tool: str
    native_id: str
    cwd: str = ""
    repo: str = ""
    transcript_path: str = ""
    pid: int | None = None
    process_started_at: str = ""
    running_state: str = "unknown"  # "running" | "not_running" | "removed" | "unknown"
    herdr_terminal: str = ""
    herdr_core_id: str = ""
    entry: str = "startup"
    end_reason: str = ""
    previous_native_id: str = ""
    # A one-shot run nobody answers (`claude -p`, agy print mode); such a session is never recorded.
    headless: bool = False


DISPLAY_HEADLESS = "headless"
DISPLAY_TERMINAL = "terminal"
DISPLAY_HERDR = "herdr"
DISPLAY_NONE = "none"
DISPLAY_CORE = "herdr-core"
# Targets a person can type into, so the agent runs its TUI there.
INTERACTIVE_DISPLAYS = (DISPLAY_TERMINAL, DISPLAY_HERDR, DISPLAY_CORE)


@dataclass(frozen=True)
class LaunchSpec:
    tool: str
    worktree: str
    kickoff_path: str
    label: str = ""
    workstream_id: str = ""
    role: str = ""
    purpose: str = ""
    permission_mode: str = "plan"
    launch_id: str = ""
    herdr_terminal: str = ""
    native_id: str = ""
    log_path: str = ""
    display: str = DISPLAY_HEADLESS
    fovea_command: str = "fovea"
    space_name: str = ""
    space_folders: tuple[str, ...] = ()


@dataclass(frozen=True)
class DisplayResult:
    launched: bool
    pid: int | None = None
    message: str = ""
    artifacts: tuple[str, ...] = ()
    terminal: str = ""
    created_space: str = ""


@dataclass(frozen=True)
class LaunchResult:
    tool: str
    launched: bool
    launcher_name: str
    native_id: str = ""
    pid: int | None = None
    process_started_at: str = ""
    message: str = ""
    artifacts: tuple[str, ...] = ()
    terminal: str = ""
    created_space: str = ""


@dataclass(frozen=True)
class StopResult:
    stopped: bool
    method: str = ""
    detail: str = ""


@dataclass(frozen=True)
class WorktreeFacts:
    path: str
    branch: str
    git_dir: str
    common_dir: str
    is_main: bool = False
    dirty: bool = False


@dataclass(frozen=True)
class MemorySample:
    pressure_state: str
    available_mb: int
    total_agent_rss_mb: int
    per_session_rss_mb: dict[str, int | None] = field(default_factory=dict)
    blocked: bool = False


@dataclass(frozen=True)
class ReviewFacts:
    source: str
    status: str
    round: int = 0
    reviewer: str = ""
    updated_at: str = ""
    head_sha: str = ""
    fixed: int = 0
    dismissed: int = 0
    deferred: int = 0
    findings_count: int = 0


@dataclass(frozen=True)
class FinishVerdict:
    can_finish: bool
    merged: bool
    reason: str = ""
    blockers: tuple[str, ...] = ()


@dataclass(frozen=True)
class SettingProvenance:
    key: str
    value: Any
    layer: str  # "flag" | "W" | "P" | "R" | "R (base branch)" | "U" | "D"
    file: str
    line: int


@dataclass(frozen=True)
class ConfigIssue:
    severity: str  # "error" | "warning"
    layer: str
    file: str
    line: int
    key: str
    message: str


@dataclass(frozen=True)
class CheckRequirement:
    check_key: str
    kind: str  # "review" | "condition"
    name: str
    required: bool
    enabled: bool
    source_layer: str
    source_file: str
    source_line: int
    base_branch_enforced: bool = False
    waived_by_layer: str = ""
    waived_by_file: str = ""
    waived_by_line: int = 0


@dataclass(frozen=True)
class NamingContext:
    tickets: tuple[TicketFact, ...] = ()
    slug: str = ""
    type: str = ""
    tags: str = ""
    provider: str = ""


@dataclass(frozen=True)
class QuotaWindow:
    used_percent: float
    resets_at: int | None = None


@dataclass(frozen=True)
class StatusInput:
    """One agent statusline payload. None or "" means the agent did not say."""

    tool: str
    native_id: str
    cwd: str = ""
    project: str = ""
    session_name: str = ""
    model_id: str = ""
    model: str = ""
    effort: str = ""
    context_percent: float | None = None
    context_tokens: int | None = None
    cost_usd: float | None = None
    quota_5h: QuotaWindow | None = None
    quota_7d: QuotaWindow | None = None
    pr_number: int | None = None
    pr_url: str = ""
    pr_review_state: str = ""
    last_output_at: float | None = None
    turn_seconds: float | None = None


@dataclass(frozen=True)
class TreeSync:
    """A working tree against its upstream. `readable` is False when git could not say.
    `tracked` is False when there is no upstream to compare with."""

    readable: bool
    dirty: bool = False
    ahead: int = 0
    behind: int = 0
    tracked: bool = False


@dataclass(frozen=True)
class FileChange:
    """One file of a diff; `additions` and `deletions` are -1 for a binary file."""

    path: str
    status: str
    additions: int = 0
    deletions: int = 0
    previous: str = ""
    patch: str = ""
