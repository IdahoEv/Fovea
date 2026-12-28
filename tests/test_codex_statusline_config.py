"""Selecting Fovea's statusline provider in Codex's `config.toml`, and undoing it."""

from __future__ import annotations

import tomllib

import pytest

from fovea.install import codex_statusline as config
from fovea.install.sandbox import UnusableAllowlistFile

SELECTED = {"server": "fovea", "tool": "statusline"}


@pytest.mark.parametrize("original", [
    "",
    '# mine\nmodel = "x"\n',
    '[tui]\ntheme = "dark"\n\n[projects."/a"]\ntrust_level = "trusted"\n',
    '[tui.model_availability_nux]\nx = 1\n',
])
def test_add_then_remove_restores_the_file(original: str) -> None:
    edit = config.add(original)
    data = tomllib.loads(edit.text)
    assert data["tui"]["status_line_provider"] == SELECTED
    assert data["mcp_servers"]["fovea"]["command"] == "fovea"
    assert data["mcp_servers"]["fovea"]["args"] == ["statusline", "--tool", "codex"]
    assert "FOVEA_STATE_DIR" in data["mcp_servers"]["fovea"]["env_vars"]
    removed = config.remove(edit.text, edit.added, edit.created_tui)
    assert removed.kept == []
    assert removed.text.rstrip() == original.rstrip()


def test_remove_keeps_a_tui_subtable_when_fovea_s_tui_table_is_last() -> None:
    original = '[mcp_servers.fovea]\ncommand = "fovea"\nargs = ["statusline", "--tool", "codex"]\n' \
        'env_vars = ["FOVEA_STATE_DIR", "XDG_STATE_HOME", "XDG_CONFIG_HOME", "CODEX_HOME"]\n\n' \
        "[tui.model_availability_nux]\nx = 1\n"
    edit = config.add(original)
    assert config.remove(edit.text, edit.added, edit.created_tui).text == original


def test_a_second_run_changes_nothing() -> None:
    edit = config.add('model = "x"\n')
    again = config.add(edit.text, owned=edit.added)
    assert again.text == edit.text and again.added == []


@pytest.mark.parametrize("original", [
    '[tui]\nstatus_line_provider = { server = "other", tool = "t" }\n',
    '[tui]\nstatus_line_provider = "default"\n',
    '[mcp_servers.fovea]\ncommand = "other"\n',
])
def test_a_users_own_choice_is_left_alone(original: str) -> None:
    with pytest.raises(UnusableAllowlistFile):
        config.add(original)


@pytest.mark.parametrize("original", ['tui.theme = "dark"\n', "mcp_servers = 3\n", "tui = 3\n", "not toml ["])
def test_a_shape_fovea_cannot_edit_is_refused(original: str) -> None:
    with pytest.raises(UnusableAllowlistFile):
        config.add(original)


def test_remove_handles_the_table_form_codex_may_rewrite_to() -> None:
    edit = config.add("")
    server = edit.text[edit.text.index("[mcp_servers.fovea]"):]
    rewritten = f'{server}\n[tui.status_line_provider]\nserver = "fovea"\ntool = "statusline"\n'
    removed = config.remove(rewritten, edit.added, True)
    assert tomllib.loads(removed.text).get("tui", {}) == {} and "fovea" not in removed.text


def test_remove_keeps_what_was_changed_since_install() -> None:
    edit = config.add("")
    changed = edit.text.replace('server = "fovea"', 'server = "other"').replace('command = "fovea"', 'command = "mine"')
    removed = config.remove(changed, edit.added, edit.created_tui)
    assert removed.text == changed and len(removed.kept) == 2


@pytest.mark.parametrize("old, new", [
    ('command = "fovea"', 'command = "/opt/bin/fovea"\nstartup_timeout_sec = 30'),
    ('command = "fovea"', 'enabled = false\ncommand = "fovea"'),
    ("[mcp_servers.fovea]", '[mcp_servers.fovea.tools.statusline]\napproval_mode = "approve"\n\n[mcp_servers.fovea]'),
])
def test_a_second_run_keeps_what_changed_under_an_owned_server(old: str, new: str) -> None:
    edit = config.add("")
    changed = edit.text.replace(old, new)
    again = config.add(changed, owned=edit.added)
    assert again.text == changed and again.added == []


def test_remove_keeps_the_comments_above_the_next_table() -> None:
    edit = config.add("")
    following = "# notes on the next table\n[other]\na = 1\n"
    removed = config.remove(f"{edit.text}\n{following}", edit.added, edit.created_tui)
    assert removed.text == following


def test_remove_keeps_a_trailing_comment() -> None:
    edit = config.add("")
    removed = config.remove(f"{edit.text}\n# mine\n", edit.added, edit.created_tui)
    assert removed.text == "# mine\n"


def test_a_selection_without_its_server_is_not_stranded_by_extra_subtables() -> None:
    edit = config.add("")
    text = edit.text + '\n[mcp_servers.fovea.tools.statusline]\napproval_mode = "approve"\n\n[other]\na = 1\n'
    removed = config.remove(text, edit.added, edit.created_tui)
    assert tomllib.loads(removed.text) == {"other": {"a": 1}}
