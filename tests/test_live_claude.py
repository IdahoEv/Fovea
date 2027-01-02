"""Live contract: what `tests/fakes.py` and `adapters/agent/claude.py` assume of the real `claude`.

One `claude --bg` launch on the cheapest model serves every test here."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from conftest import make_repo
from fovea.adapters.agent import claude
from live_env import Runner, claude_env, require_binary, require_claude_auth, runner

pytestmark = pytest.mark.live

MODEL = "haiku"
WAIT_SECONDS = 90


@dataclass
class BgLaunch:
    run: Runner
    env: dict[str, str]
    worktree: Path
    requested_id: str
    agents: list[dict[str, Any]]
    payloads: list[dict[str, Any]]


def _wait_for(probe: Any, timeout: float = WAIT_SECONDS) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if found := probe():
            return found
        time.sleep(1)
    return probe()


def _payloads(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _agents_at(run: Runner, worktree: Path) -> list[dict[str, Any]]:
    res = run(["claude", "agents", "--json", "--all", "--cwd", str(worktree)], timeout=30)
    if res.returncode != 0:
        return []
    try:
        listed = json.loads(res.stdout or "[]")
    except ValueError:
        return []
    return [a for a in listed if Path(str(a.get("cwd", ""))).resolve() == worktree]


@pytest.fixture(scope="module")
def bg(tmp_path_factory: pytest.TempPathFactory) -> Iterator[BgLaunch]:
    require_binary("claude")
    root = tmp_path_factory.mktemp("live-claude")
    worktree = make_repo(root / "wt").resolve()
    env = claude_env(root / "config", [worktree])
    require_claude_auth(env)
    run = runner(env)
    hook_log = root / "session-start.jsonl"
    hook = {"type": "command", "command": f"cat >> '{hook_log}'; echo >> '{hook_log}'"}
    settings = {"hooks": {"SessionStart": [{"hooks": [hook]}]}}
    requested = str(uuid.uuid4())
    try:
        res = run(["claude", "--bg", "--model", MODEL, "--session-id", requested, "--settings", json.dumps(settings),
                   "Reply with the single word OK."], cwd=str(worktree), timeout=120)
        assert res.returncode == 0, res.stderr
        payloads = _wait_for(lambda: _payloads(hook_log))
        agents = _wait_for(lambda: _agents_at(run, worktree))
        yield BgLaunch(run=run, env=env, worktree=worktree, requested_id=requested, agents=agents, payloads=payloads)
    finally:
        for agent in _agents_at(run, worktree):
            short = str(agent.get("id") or agent.get("sessionId"))
            run(["claude", "stop", short], timeout=60)
            run(["claude", "rm", short], timeout=60)
        run(["claude", "daemon", "stop", "--any"], timeout=60)


def test_bg_ignores_a_requested_session_id(bg: BgLaunch) -> None:
    assert len(bg.agents) == 1
    assert bg.agents[0]["sessionId"] != bg.requested_id


def test_agents_json_lists_the_background_session(bg: BgLaunch) -> None:
    sid = bg.agents[0]["sessionId"]

    assert uuid.UUID(sid)
    assert sid in (claude.background_session_ids(bg.run) or set())


def test_session_start_payload_carries_the_fields_fovea_reads(bg: BgLaunch) -> None:
    sid = bg.agents[0]["sessionId"]
    [payload] = [p for p in bg.payloads if p.get("hook_event_name") == "SessionStart"]

    facts = claude.facts_from_payload(payload, env=bg.env)

    assert facts.native_id == sid
    assert Path(facts.cwd).resolve() == bg.worktree
    assert facts.entry == "startup" == payload["source"]
    assert facts.transcript_path.endswith(f"{sid}.jsonl")
    # The background job is not print mode: it keeps the `cli` entrypoint and is recorded.
    assert facts.headless is False


@pytest.fixture(scope="module")
def print_mode(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    require_binary("claude")
    root = tmp_path_factory.mktemp("live-claude-p")
    worktree = make_repo(root / "wt").resolve()
    env = claude_env(root / "config", [worktree])
    require_claude_auth(env)
    run = runner(env)
    hook_log = root / "session-start.jsonl"
    env_log = root / "hook-env.txt"
    hook = {"type": "command", "command": f"cat >> '{hook_log}'; echo >> '{hook_log}'; env > '{env_log}'"}
    settings = {"hooks": {"SessionStart": [{"hooks": [hook]}]}}
    res = run(
        ["claude", "-p", "--model", MODEL, "--settings", json.dumps(settings), "Reply with the single word OK."],
        cwd=str(worktree), timeout=120,
    )
    assert res.returncode == 0, res.stderr
    payloads = _wait_for(lambda: _payloads(hook_log))
    env_text = env_log.read_text(encoding="utf-8") if env_log.exists() else ""
    yield {"payloads": payloads, "env": env_text}


def test_print_mode_runs_headless_so_it_is_never_recorded(print_mode: dict[str, Any]) -> None:
    [payload] = [p for p in print_mode["payloads"] if p.get("hook_event_name") == "SessionStart"]
    hook_env = dict(
        line.split("=", 1)
        for line in print_mode["env"].splitlines()
        if "=" in line and line.startswith("CLAUDE_CODE_")
    )

    assert hook_env.get("CLAUDE_CODE_ENTRYPOINT") == claude.HEADLESS_ENTRYPOINT
    assert claude.headless_run(hook_env) is True
    assert claude.facts_from_payload(payload, env=hook_env).headless is True
