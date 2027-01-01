"""`thread-id` in Codex's terminal title: added beside the user's items and removed without them."""

from __future__ import annotations

import tomllib

import pytest

from fovea.install import codex_title as config
from fovea.install.sandbox import UnusableAllowlistFile


def title(text: str) -> object:
    return tomllib.loads(text).get("tui", {}).get("terminal_title")


@pytest.mark.parametrize("original", ["", 'model = "x"\n', '[tui]\nanimations = false\n\n[other]\na = 1\n'])
def test_an_unset_title_gets_codex_defaults_and_the_thread_id_and_is_removed_whole(original: str) -> None:
    edit = config.add(original)

    assert title(edit.text) == ["activity", "project-name", "thread-id"]
    assert config.remove(edit.text, edit.added, edit.created_tui).text == original


def test_a_users_title_keeps_its_items() -> None:
    original = '[tui]\nterminal_title = ["git-branch"]  # mine\n'
    edit = config.add(original)

    assert title(edit.text) == ["git-branch", "thread-id"] and "# mine" in edit.text
    assert config.remove(edit.text, edit.added, edit.created_tui).text == original


def test_a_title_that_already_has_the_thread_id_is_untouched() -> None:
    original = '[tui]\nterminal_title = ["thread-id"]\n'

    assert (config.add(original).text, config.add(original).added) == (original, [])


def test_items_added_after_install_survive_uninstall() -> None:
    edit = config.add("")
    changed = edit.text.replace('"project-name", ', '"git-branch", ')

    assert title(config.remove(changed, edit.added, edit.created_tui).text) == ["activity", "git-branch"]


def test_a_title_trimmed_to_the_thread_id_returns_to_codex_default_not_off() -> None:
    edit = config.add("")
    trimmed = '[tui]\nterminal_title = ["thread-id"]\n'

    assert title(config.remove(trimmed, edit.added, edit.created_tui).text) is None


@pytest.mark.parametrize("original", [
    "[tui]\nterminal_title = []\n",
    '[tui]\nterminal_title = "x"\n',
    '[tui]\nterminal_title = [\n  "git-branch",\n]\n',
    'tui.terminal_title = ["git-branch"]\n',
    'tui.animations = false\n',
])
def test_a_title_that_cannot_be_extended_safely_is_refused(original: str) -> None:
    with pytest.raises(UnusableAllowlistFile, match='add "thread-id" to tui.terminal_title by hand'):
        config.add(original)
