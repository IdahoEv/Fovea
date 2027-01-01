"""#258: the panel/list refresh triggers a detached sweep at most once per interval."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from fovea.commands import auto_sweep, snapshot
from fovea.commands.settings_resolver import SettingsResolver
from fovea.record import paths
from fovea.record.files import read_json


@pytest.fixture
def spawned(sweep_detached_offline: list[list[str]]) -> list[list[str]]:
    return sweep_detached_offline


@pytest.fixture
def resolver() -> SettingsResolver:
    return SettingsResolver()


def marker() -> Path:
    return paths.sweep_marker_path()


def test_a_refresh_without_a_marker_triggers_one_detached_sweep(
    resolver: SettingsResolver, spawned: list[list[str]]
) -> None:
    assert auto_sweep.maybe_trigger(resolver) is True
    assert spawned == [[sys.executable, "-m", "fovea.cli", "session", "sweep"]]
    assert read_json(marker())["last_run"] > 0


def test_the_interval_elapsing_gates_the_next_trigger(resolver: SettingsResolver, spawned: list[list[str]]) -> None:
    clock = [1000.0]
    assert auto_sweep.maybe_trigger(resolver, clock=clock.pop) is True
    assert auto_sweep.maybe_trigger(resolver, clock=lambda: 1000.0 + 10) is False
    assert spawned == [[sys.executable, "-m", "fovea.cli", "session", "sweep"]]

    assert auto_sweep.maybe_trigger(resolver, clock=lambda: 1000.0 + auto_sweep.DEFAULT_INTERVAL_SECONDS) is True
    assert len(spawned) == 2


def test_the_interval_setting_shortens_the_wait(
    resolver: SettingsResolver, spawned: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("fovea.commands.auto_sweep.resolve", lambda key, ctx, default: 1)
    assert auto_sweep.maybe_trigger(resolver, clock=lambda: 2000.0) is True
    assert auto_sweep.maybe_trigger(resolver, clock=lambda: 2000.5) is False
    assert auto_sweep.maybe_trigger(resolver, clock=lambda: 2001.0) is True
    assert len(spawned) == 2


def test_an_unreadable_marker_triggers_again(resolver: SettingsResolver, spawned: list[list[str]]) -> None:
    marker().parent.mkdir(parents=True, exist_ok=True)
    marker().write_text("not json", encoding="utf-8")
    assert auto_sweep.maybe_trigger(resolver) is True
    assert len(spawned) == 1


def test_a_view_that_does_not_ask_for_the_sweep_never_triggers_it(
    resolver: SettingsResolver, spawned: list[list[str]]
) -> None:
    listing = snapshot.build_listing(refresh=False)  # how remove and the header build their listing
    assert listing.rows == [] and spawned == []


def test_a_failed_spawn_does_not_break_the_view(
    resolver: SettingsResolver, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_: Any, **__: Any) -> None:
        raise OSError("no fovea on PATH")

    monkeypatch.setattr("fovea.commands.auto_sweep.Popen", broken)
    listing = snapshot.build_listing(refresh=False, sweep=True)
    captured = capsys.readouterr()
    assert "session sweep not triggered" in captured.err
    assert listing.rows == []  # the sweep warning never reaches the rendered rows
