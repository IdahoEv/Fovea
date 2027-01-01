"""Tests for `fovea iterate`, role-aware session placement, and `iterate.*` settings."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from fovea import cli
from fovea.commands import iterate, runtime, start
from fovea.commands.session_placement import decide_session_placement
from fovea.contracts import LaunchResult
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.settings.layers import LayerData, SettingsContext
from fovea.settings.resolve import validate_context
from fovea.settings.schema import is_deferred_key, match_key_spec, validate_value_type
from fovea.ui.tags import session_tags


def _args(*, session: str = "", tool: str = "", directory: str = ".") -> argparse.Namespace:
    return argparse.Namespace(session=session, tool=tool, dir=directory)


class TestIterateSettings:
    def test_iterate_keys_promoted_out_of_deferred(self) -> None:
        for key in ("iterate.labels", "iterate.verify", "iterate.auto_review", "iterate.review_cycle"):
            assert not is_deferred_key(key), key
            spec = match_key_spec(key)
            assert spec is not None, key
            assert spec.allowed_layers == frozenset({"D", "U", "R", "P", "W"})

    def test_iterate_review_cycle_validated_with_validate_cycle(self) -> None:
        spec = match_key_spec("iterate.review_cycle")
        assert spec is not None
        assert validate_value_type(spec, [{"review": "local"}]) is None
        err = validate_value_type(spec, [{"unknown": "nope"}])
        assert err is not None and "unknown step mapping" in err

    def test_iterate_settings_validate_in_layers(self) -> None:
        layer = LayerData(
            code="R",
            file="repo.yaml",
            values={
                "iterate.labels": ["polish", "a11y"],
                "iterate.verify": "pytest -q",
                "iterate.auto_review": True,
                "iterate.review_cycle": [{"review": "local"}],
            },
        )
        issues = validate_context(SettingsContext(layers=(layer,)))
        assert issues == ()


class TestIterateSlug:
    def test_short_description(self) -> None:
        assert iterate.iterate_slug("UI alignment") == "iterate-ui-alignment"

    def test_long_description_capped_to_five_words(self) -> None:
        slug = iterate.iterate_slug(
            "Improve the overall UI accessibility and keyboard navigation across every modal dialog"
        )
        assert slug.startswith("iterate-")
        words = slug.removeprefix("iterate-").split("-")
        assert 2 <= len(words) <= 5

    def test_explicit_slug_does_not_double_prefix(self) -> None:
        assert iterate.iterate_slug("ignored", "iterate-ui-polish") == "iterate-ui-polish"


class TestSessionPlacement:
    def test_roled_session_launches(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        def fake_resolve(args: Any, env: Any) -> Any:
            return type("Res", (), {"record": {"id": "claude-abc", "role": "governor"}})()

        monkeypatch.setattr(runtime, "resolve_session", fake_resolve)
        decision = decide_session_placement(_args(session="claude-abc", directory=str(tmp_path)), LifecycleEnv())
        assert decision.action == "launch"
        assert decision.session_id == "claude-abc"

    def test_unroled_session_runs_in_place(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        def fake_resolve(args: Any, env: Any) -> Any:
            return type("Res", (), {"record": {"id": "claude-xyz"}})()

        monkeypatch.setattr(runtime, "resolve_session", fake_resolve)
        decision = decide_session_placement(_args(session="claude-xyz", directory=str(tmp_path)), LifecycleEnv())
        assert decision.action == "in_place"
        assert decision.session_id == "claude-xyz"

    def test_ambiguous_caller_asks(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        def fake_resolve(args: Any, env: Any) -> Any:
            raise session_lc.CallingSessionError("cannot tell which agent is calling")

        monkeypatch.setattr(runtime, "resolve_session", fake_resolve)
        decision = decide_session_placement(_args(directory=str(tmp_path)), LifecycleEnv())
        assert decision.action == "ask"
        assert "cannot tell" in decision.reason


class TestIterateCommand:
    def test_creates_worktree_workstream_and_log_without_auto_review(
        self, repo: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(runtime, "resolve_session", lambda args, env: (_ for _ in ()).throw(session_lc.CallingSessionError("ambiguous")))
        rc = cli.main(["iterate", "UI alignment", "--launcher", "none", "--dir", str(repo)])
        assert rc == 0
        out = capsys.readouterr().out
        assert "slug=iterate-ui-alignment" in out
        assert "auto_review=off" in out
        assert "placement=launch" in out

        fields = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        log_path = Path(fields["log"])
        assert log_path.name == "iterate-log.md"
        assert log_path.is_file()
        assert state_root in log_path.parents
        assert "iterate-ui-alignment" in log_path.read_text(encoding="utf-8")
        assert session_tags({"purpose": "iterate"}) == ["ITERATE"]

    def test_in_place_links_unroled_session(
        self, repo: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        linked: list[tuple[str, str, str]] = []

        def fake_resolve(args: Any, env: Any) -> Any:
            return type("Res", (), {"record": {"id": "agy-unroled"}})()

        def fake_link(sid: str, ws_id: str, role: str, *, reason: str, env: Any) -> dict[str, Any]:
            linked.append((sid, ws_id, role))
            return {"id": sid, "workstream_id": ws_id, "role": role}

        monkeypatch.setattr(runtime, "resolve_session", fake_resolve)
        monkeypatch.setattr(session_lc, "link", fake_link)
        rc = cli.main(["iterate", "cleanup docs", "--session", "agy-unroled", "--dir", str(repo)])
        assert rc == 0
        out = capsys.readouterr().out
        assert "placement=in_place" in out
        assert "launched=in_place" in out
        assert len(linked) == 1
        assert linked[0][0] == "agy-unroled"
        assert linked[0][2] == "lead"

    def test_ambiguous_placement_exits_two_and_asks(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def fake_resolve(args: Any, env: Any) -> Any:
            raise session_lc.CallingSessionError("ambiguous session")

        monkeypatch.setattr(runtime, "resolve_session", fake_resolve)
        rc = cli.main(["iterate", "cleanup docs", "--dir", str(repo)])
        assert rc == 2
        out = capsys.readouterr().out
        assert "placement=ask" in out

    def test_list_queue_filters_by_label(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class FakeTracker:
            def list_issues(self, state: str, limit: int, *, cwd: str | None = None) -> dict[str, Any]:
                return {
                    "truncated": False,
                    "issues": [
                        {"number": 10, "title": "Polish button", "labels": [{"name": "polish"}]},
                        {"number": 11, "title": "Unrelated bug", "labels": [{"name": "bug"}]},
                    ],
                }

        monkeypatch.setattr(iterate, "for_provider", lambda provider: FakeTracker())
        rc = cli.main(["iterate", "--list-queue", "--label", "polish", "--dir", str(repo)])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert [i["number"] for i in payload["issues"]] == [10]

    def test_discuss_ambiguous_asks(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def fake_resolve(args: Any, env: Any) -> Any:
            raise session_lc.CallingSessionError("ambiguous")

        monkeypatch.setattr(runtime, "resolve_session", fake_resolve)
        rc = cli.main(["discuss", "design", "--dir", str(repo)])
        assert rc == 2
        assert "placement=ask" in capsys.readouterr().out

    def test_roled_caller_launches_iterate_with_purpose(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        captured: dict[str, Any] = {}

        def fake_resolve(args: Any, env: Any) -> Any:
            return type("Res", (), {"record": {"id": "claude-gov", "role": "governor"}})()

        def fake_launch(**kwargs: Any) -> Any:
            captured.update(kwargs)
            return type("Out", (), {"result": LaunchResult(launched=True, launcher_name="bg", tool="claude"), "session_id": "claude-new", "linked": True})()

        monkeypatch.setattr(runtime, "resolve_session", fake_resolve)
        monkeypatch.setattr(start.launch, "launch_session", fake_launch)
        monkeypatch.setattr(start, "memory_guard", lambda *a, **kw: "")
        rc = cli.main(["iterate", "refine spacing", "--session", "claude-gov", "--dir", str(repo)])
        assert rc == 0
        assert captured["purpose"] == "iterate"
        assert captured["role"] == "lead"
