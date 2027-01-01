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
from fovea.contracts import AgentSessionFacts, LaunchResult
from fovea.lifecycle import session as session_lc
from fovea.lifecycle.context import LifecycleEnv
from fovea.record import query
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

    def test_purpose_only_session_launches(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        def fake_resolve(args: Any, env: Any) -> Any:
            return type("Res", (), {"record": {"id": "claude-gov", "purpose": "governor"}})()

        monkeypatch.setattr(runtime, "resolve_session", fake_resolve)
        decision = decide_session_placement(_args(session="claude-gov", directory=str(tmp_path)), LifecycleEnv())
        assert decision.action == "launch"
        assert decision.session_id == "claude-gov"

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
        env = LifecycleEnv()
        session_lc.start(AgentSessionFacts(tool="agy", native_id="unroled", cwd=str(repo)), env=env)

        def fake_resolve(args: Any, _env: Any) -> Any:
            rec = query.read_session("agy-unroled", state_root)
            assert rec is not None
            return type("Res", (), {"record": rec})()

        monkeypatch.setattr(runtime, "resolve_session", fake_resolve)
        rc = cli.main(["iterate", "cleanup docs", "--session", "agy-unroled", "--dir", str(repo)])
        assert rc == 0
        out = capsys.readouterr().out
        assert "placement=in_place" in out
        assert "launched=in_place" in out
        rec = query.read_session("agy-unroled", state_root)
        assert rec is not None
        assert rec["role"] == "lead"
        assert rec["purpose"] == "iterate"
        assert session_tags(rec) == ["ITERATE"]

    def test_discuss_in_place_sets_talk_purpose(
        self, repo: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        env = LifecycleEnv()
        session_lc.start(AgentSessionFacts(tool="agy", native_id="talker", cwd=str(repo)), env=env)

        def fake_resolve(args: Any, _env: Any) -> Any:
            rec = query.read_session("agy-talker", state_root)
            assert rec is not None
            return type("Res", (), {"record": rec})()

        monkeypatch.setattr(runtime, "resolve_session", fake_resolve)
        rc = cli.main(["discuss", "design", "--session", "agy-talker", "--dir", str(repo)])
        assert rc == 0
        assert "launched=in_place" in capsys.readouterr().out
        rec = query.read_session("agy-talker", state_root)
        assert rec is not None
        assert rec["purpose"] == "talk"
        assert session_tags(rec) == ["TALK"]

    def test_force_launch_preserves_session_id(self) -> None:
        decision = decide_session_placement(_args(session="claude-gov"), LifecycleEnv(), force_launch=True)
        assert decision.action == "launch"
        assert decision.session_id == "claude-gov"

    def test_iterate_verify_printed_and_rendered(
        self, repo: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        env = LifecycleEnv()
        session_lc.start(AgentSessionFacts(tool="agy", native_id="verifier", cwd=str(repo)), env=env)

        def fake_resolve(args: Any, _env: Any) -> Any:
            rec = query.read_session("agy-verifier", state_root)
            assert rec is not None
            return type("Res", (), {"record": rec})()

        orig_settings_for = runtime.settings_for

        def fake_settings_for(main: Path, worktree: Path | None = None) -> SettingsContext:
            base = orig_settings_for(main, worktree=worktree)
            layer = LayerData(code="W", file="wt.yaml", values={"iterate.verify": "pytest -q"})
            return SettingsContext(layers=(*base.layers, layer))

        monkeypatch.setattr(runtime, "resolve_session", fake_resolve)
        monkeypatch.setattr(runtime, "settings_for", fake_settings_for)
        rc = cli.main(["iterate", "tighten spacing", "--session", "agy-verifier", "--dir", str(repo)])
        assert rc == 0
        out = capsys.readouterr().out
        assert "verify=pytest -q" in out
        fields = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        kickoff = Path(fields["kickoff"]).read_text(encoding="utf-8")
        assert "Verify: pytest -q" in kickoff

    def test_ambiguous_placement_exits_two_and_asks(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def fake_resolve(args: Any, env: Any) -> Any:
            raise session_lc.CallingSessionError("ambiguous session")

        monkeypatch.setattr(runtime, "resolve_session", fake_resolve)
        monkeypatch.setattr(start, "memory_guard", lambda *a, **kw: "")
        rc = cli.main(["iterate", "cleanup docs", "--dir", str(repo)])
        assert rc == 2
        out = capsys.readouterr().out
        assert "placement=ask" in out

    def test_in_place_respects_existing_lead_without_relaunch(
        self, repo: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        env = LifecycleEnv()
        session_lc.start(AgentSessionFacts(tool="agy", native_id="caller2", cwd=str(repo)), env=env)
        linked: list[str] = []

        def fake_resolve(args: Any, _env: Any) -> Any:
            rec = query.read_session("agy-caller2", state_root)
            assert rec is not None
            return type("Res", (), {"record": rec})()

        monkeypatch.setattr(runtime, "resolve_session", fake_resolve)
        monkeypatch.setattr(start, "_has_open_lead", lambda ws_id: "claude-existing-lead")
        monkeypatch.setattr(session_lc, "link", lambda *a, **kw: linked.append("linked"))
        rc = cli.main(["iterate", "cleanup docs", "--session", "agy-caller2", "--dir", str(repo)])
        assert rc == 0
        out = capsys.readouterr().out
        assert "lead=claude-existing-lead (already open; pass --relaunch to start another)" in out
        assert "launched=in_place" not in out
        assert linked == []

    def test_list_queue_filters_by_label(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class FakeTracker:
            def list_issues(self, state: str, limit: int, *, cwd: str | None = None) -> dict[str, Any]:
                return {
                    "truncated": False,
                    "issues": [
                        {"id": 10, "title": "Polish button", "labels": ["polish"]},
                        {"id": 11, "title": "Unrelated bug", "labels": ["bug"]},
                    ],
                }

        monkeypatch.setattr(iterate, "for_provider", lambda provider: FakeTracker())
        rc = cli.main(["iterate", "--list-queue", "--label", "polish", "--dir", str(repo)])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert [i["id"] for i in payload["issues"]] == [10]
        assert payload["truncated"] is False

    def test_list_queue_retries_when_truncated(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        limits: list[int] = []

        class FakeTracker:
            def list_issues(self, state: str, limit: int, *, cwd: str | None = None) -> dict[str, Any]:
                limits.append(limit)
                if limit == 100:
                    return {"truncated": True, "issues": []}
                return {
                    "truncated": False,
                    "issues": [{"id": 105, "title": "Later item", "labels": ["polish"]}],
                }

        monkeypatch.setattr(iterate, "for_provider", lambda provider: FakeTracker())
        rc = cli.main(["iterate", "--list-queue", "--label", "polish", "--dir", str(repo)])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert limits == [100, 200]
        assert [i["id"] for i in payload["issues"]] == [105]
        assert payload["truncated"] is False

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
