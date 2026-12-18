"""Live contract: what `tests/fakes.py` and `adapters/agent/opencode.py` assume of the real `opencode`."""

from __future__ import annotations

import json
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from conftest import git, make_repo
from fovea.adapters.agent import opencode
from live_env import Runner, opencode_env, require_binary, runner

pytestmark = pytest.mark.live

# An unknown provider/model fails before any model call, yet `run` has already created the session.
NO_MODEL = "fovea-live/no-such-model"


@dataclass
class OpenCode:
    run: Runner
    root: Path
    created: list[str]

    def new_id(self) -> str:
        sid = f"ses_fovealive{secrets.token_hex(6)}"
        self.created.append(sid)
        return sid

    def import_session(self, directory: Path) -> str:
        """Create a session in `directory` without a model turn: import a minimal export."""
        sid = self.new_id()
        tokens = {"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}}
        info = {"id": sid, "projectID": "fovea-live", "cost": 0, "tokens": tokens,
                "time": {"created": 1, "updated": 1}, "location": {"directory": str(directory)}}
        export = self.root / f"{sid}.json"
        export.write_text(json.dumps({"info": info, "messages": []}), encoding="utf-8")
        res = self.run(["opencode", "session", "import", str(export)], cwd=str(directory), timeout=60)
        assert res.returncode == 0, res.stderr
        return sid


@pytest.fixture
def oc(tmp_path: Path) -> Iterator[OpenCode]:
    require_binary("opencode")
    harness = OpenCode(run=runner(opencode_env(tmp_path / "oc"), ("--standalone",)), root=tmp_path, created=[])
    yield harness
    for sid in harness.created:
        harness.run(["opencode", "session", "delete", sid], cwd=str(tmp_path), timeout=60)


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    return make_repo(tmp_path / "a").resolve(), make_repo(tmp_path / "b").resolve()


def test_session_list_is_scoped_to_the_working_directory(oc: OpenCode, dirs: tuple[Path, Path]) -> None:
    a, b = dirs
    sid = oc.import_session(a)

    assert sid in (opencode.listed_native_ids(str(a), oc.run) or [])
    assert sid not in (opencode.listed_native_ids(str(b), oc.run) or [])


def test_session_list_covers_every_worktree_of_the_repository(oc: OpenCode, dirs: tuple[Path, Path]) -> None:
    a, _ = dirs
    worktree = a.parent / "a-worktree"
    git(a, "worktree", "add", "-q", "-b", "other", str(worktree))
    here, there = oc.import_session(a), oc.import_session(worktree.resolve())

    for folder in (a, worktree):
        assert {here, there} <= (opencode.project_native_ids(str(folder), oc.run) or frozenset())


def test_session_list_item_shape(oc: OpenCode, dirs: tuple[Path, Path]) -> None:
    a, _ = dirs
    sid = oc.import_session(a)

    res = oc.run(["opencode", "session", "list", "--format", "json"], cwd=str(a), timeout=60)
    item = next(i for i in json.loads(res.stdout) if i["id"] == sid)

    assert Path(item["directory"]).resolve() == a
    assert isinstance(item["created"], (int, float))
    assert isinstance(item["updated"], (int, float))


def test_session_get_succeeds_from_any_directory(oc: OpenCode, dirs: tuple[Path, Path]) -> None:
    a, b = dirs
    sid = oc.import_session(a)

    res = oc.run(["opencode", "api", "session.get", "--param", f"sessionID={sid}"], cwd=str(b), timeout=60)

    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["data"]["id"] == sid
    assert opencode.session_exists(sid, oc.run) is True


@pytest.mark.parametrize("deleted", [False, True], ids=["unknown", "deleted"])
def test_session_get_of_missing_session(oc: OpenCode, dirs: tuple[Path, Path], deleted: bool) -> None:
    a, b = dirs
    sid = oc.import_session(a) if deleted else oc.new_id()
    if deleted:
        oc.run(["opencode", "session", "delete", sid], cwd=str(a), timeout=60)

    res = oc.run(["opencode", "api", "session.get", "--param", f"sessionID={sid}"], cwd=str(b), timeout=60)

    assert res.returncode == 1
    assert "session not found" in f"{res.stderr}{res.stdout}".lower()
    assert opencode.session_exists(sid, oc.run) is False


def test_run_creates_the_requested_session_in_pwd(oc: OpenCode, dirs: tuple[Path, Path]) -> None:
    a, b = dirs
    sid = oc.new_id()

    oc.run(["opencode", "run", "-m", NO_MODEL, "--session", sid, "Reply OK."], cwd=str(b), env={"PWD": str(a)},
           timeout=120)

    assert sid in (opencode.listed_native_ids(str(a), oc.run) or [])
    assert sid not in (opencode.listed_native_ids(str(b), oc.run) or [])
