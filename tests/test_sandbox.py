"""Sandbox allowlist text edits: Codex TOML `writable_roots` and agy JSON permission lists."""

from __future__ import annotations

import json
import tomllib

import pytest

from fovea.install import sandbox


def test_codex_add_creates_section_in_empty_text() -> None:
    text, added, created = sandbox.codex_roots_add("", ["/state", "/repo/.git"])
    assert added == ["/state", "/repo/.git"] and created
    assert tomllib.loads(text)["sandbox_workspace_write"]["writable_roots"] == ["/state", "/repo/.git"]


def test_codex_add_preserves_comments_other_keys_and_existing_roots() -> None:
    original = (
        '# my codex config\nmodel = "x"\n\n[sandbox_workspace_write]\nwritable_roots = [\n  "/mine", # keep me\n]\n'
        'network_access = true\n\n[desktop]\ntheme = "dark"\n'
    )
    text, added, created = sandbox.codex_roots_add(original, ["/state", "/mine"])
    assert added == ["/state"] and not created
    data = tomllib.loads(text)
    assert data["sandbox_workspace_write"]["writable_roots"] == ["/mine", "/state"]
    assert data["sandbox_workspace_write"]["network_access"] is True
    assert data["model"] == "x" and data["desktop"]["theme"] == "dark"
    assert "# my codex config" in text and "# keep me" in text


def test_codex_add_is_idempotent() -> None:
    text, _, _ = sandbox.codex_roots_add("", ["/state"])
    again, added, _ = sandbox.codex_roots_add(text, ["/state"])
    assert again == text and added == []


def test_codex_remove_drops_only_added_and_created_section() -> None:
    text, _, created = sandbox.codex_roots_add('model = "x"\n', ["/state"])
    assert created
    out = sandbox.codex_roots_remove(text, ["/state"], created_section=True)
    assert tomllib.loads(out) == {"model": "x"}
    assert "sandbox_workspace_write" not in out


def test_codex_remove_keeps_user_roots_and_other_section_keys() -> None:
    original = '[sandbox_workspace_write]\nwritable_roots = ["/mine", "/state"]\nnetwork_access = true\n'
    out = sandbox.codex_roots_remove(original, ["/state"], created_section=False)
    data = tomllib.loads(out)
    assert data["sandbox_workspace_write"]["writable_roots"] == ["/mine"]
    assert data["sandbox_workspace_write"]["network_access"] is True


def test_json_list_remove_drops_only_one_occurrence_per_recorded_value() -> None:
    original = json.dumps({"permissions": {"allow": ["a", "a", "b"]}})
    out = sandbox.json_list_remove(original, "permissions.allow", ["a"], ["permissions"])
    assert json.loads(out) == {"permissions": {"allow": ["a", "b"]}}


def test_codex_remove_drops_only_one_occurrence_per_recorded_root() -> None:
    original = '[sandbox_workspace_write]\nwritable_roots = ["/state", "/state", "/mine"]\n'
    out = sandbox.codex_roots_remove(original, ["/state"], created_section=False)
    assert tomllib.loads(out)["sandbox_workspace_write"]["writable_roots"] == ["/state", "/mine"]


def test_codex_remove_keeps_created_section_holding_only_a_user_comment() -> None:
    text, _, created = sandbox.codex_roots_add('model = "x"\n', ["/state"])
    assert created
    commented = text.replace("\n[sandbox_workspace_write]\n", "\n[sandbox_workspace_write]\n# my note\n")
    out = sandbox.codex_roots_remove(commented, ["/state"], created_section=True)
    assert "# my note" in out and "[sandbox_workspace_write]" in out
    assert "writable_roots" not in out and tomllib.loads(out)["model"] == "x"


def test_codex_remove_keeps_created_section_with_header_comment() -> None:
    original = '[sandbox_workspace_write] # my note\nwritable_roots = ["/state"]\n'
    out = sandbox.codex_roots_remove(original, ["/state"], created_section=True)
    assert "# my note" in out and "[sandbox_workspace_write]" in out and "writable_roots" not in out


def test_codex_remove_preserves_array_comment_when_assignment_empties() -> None:
    original = '[sandbox_workspace_write]\nwritable_roots = [\n  "/state", # keep me\n]\n'
    out = sandbox.codex_roots_remove(original, ["/state"], created_section=True)
    assert "# keep me" in out and "writable_roots" not in out
    assert tomllib.loads(out) == {"sandbox_workspace_write": {}}


def test_codex_unparseable_toml_is_reported() -> None:
    with pytest.raises(sandbox.UnusableAllowlistFile):
        sandbox.codex_roots_add("not = [valid\n", ["/state"])


def test_json_list_add_creates_parents_and_remove_drops_them() -> None:
    text, added, created = sandbox.json_list_add("", "permissions.allow", ["write_file(/state/**)"])
    assert added == ["write_file(/state/**)"] and created == ["permissions"]
    assert json.loads(text) == {"permissions": {"allow": ["write_file(/state/**)"]}}
    out = sandbox.json_list_remove(text, "permissions.allow", added, created)
    assert json.loads(out) == {}


def test_json_list_preserves_user_entries_on_add_and_remove() -> None:
    original = json.dumps({"userSettings": {"globalPermissionGrants": {"allow": ["command(git status)"], "other": 1}}})
    text, added, created = sandbox.json_list_add(original, "userSettings.globalPermissionGrants.allow", ["write_file(/s/**)"])
    assert added == ["write_file(/s/**)"] and created == []
    out = sandbox.json_list_remove(text, "userSettings.globalPermissionGrants.allow", added, created)
    assert json.loads(out) == json.loads(original)


def test_codex_add_handles_spaced_header_and_quoted_key() -> None:
    text, added, _ = sandbox.codex_roots_add('[ sandbox_workspace_write ]\n"writable_roots" = ["/mine"]\n', ["/state"])
    assert added == ["/state"]
    assert tomllib.loads(text)["sandbox_workspace_write"]["writable_roots"] == ["/mine", "/state"]


def test_codex_add_does_not_edit_inside_multiline_string() -> None:
    original = (
        'instructions = """\n[sandbox_workspace_write]\nwritable_roots = ["/fake"]\n"""\n'
        '[sandbox_workspace_write]\nwritable_roots = ["/mine"]\n'
    )
    with pytest.raises(sandbox.UnusableAllowlistFile):
        sandbox.codex_roots_add(original, ["/state"])


def test_codex_remove_preserves_array_comments() -> None:
    original = '[sandbox_workspace_write]\nwritable_roots = [\n  "/mine", # keep me\n  "/state",\n]\n'
    out = sandbox.codex_roots_remove(original, ["/state"], created_section=False)
    assert tomllib.loads(out)["sandbox_workspace_write"]["writable_roots"] == ["/mine"]
    assert "# keep me" in out


def test_codex_remove_unlocatable_form_raises_instead_of_silently_keeping() -> None:
    original = 'sandbox_workspace_write.writable_roots = ["/mine", "/state"]\n'
    with pytest.raises(sandbox.UnusableAllowlistFile):
        sandbox.codex_roots_remove(original, ["/state"], created_section=False)


def test_codex_add_with_hash_in_existing_root_and_trailing_comma() -> None:
    text, added, _ = sandbox.codex_roots_add('[sandbox_workspace_write]\nwritable_roots = ["/a#b",]\n', ["/state"])
    assert added == ["/state"]
    assert tomllib.loads(text)["sandbox_workspace_write"]["writable_roots"] == ["/a#b", "/state"]


def test_codex_quoted_section_header_round_trips() -> None:
    original = '["sandbox_workspace_write"]\nwritable_roots = ["/mine"]\nnetwork_access = true\n'
    text, added, _ = sandbox.codex_roots_add(original, ["/state"])
    assert added == ["/state"]
    data = tomllib.loads(text)["sandbox_workspace_write"]
    assert data["writable_roots"] == ["/mine", "/state"] and data["network_access"] is True
    out = sandbox.codex_roots_remove(text, ["/state"], created_section=False)
    assert tomllib.loads(out)["sandbox_workspace_write"]["writable_roots"] == ["/mine"]


def test_non_string_existing_entries_are_rejected_not_coerced() -> None:
    with pytest.raises(sandbox.UnusableAllowlistFile):
        sandbox.json_list_add('{"permissions": {"allow": [123, true]}}', "permissions.allow", ["a"])
    with pytest.raises(sandbox.UnusableAllowlistFile):
        sandbox.codex_roots_add('[sandbox_workspace_write]\nwritable_roots = [123]\n', ["/state"])


def test_json_list_add_is_idempotent_and_rejects_non_list() -> None:
    text, _, _ = sandbox.json_list_add("", "permissions.allow", ["a"])
    again, added, _ = sandbox.json_list_add(text, "permissions.allow", ["a"])
    assert again == text and added == []
    with pytest.raises(sandbox.UnusableAllowlistFile):
        sandbox.json_list_add('{"permissions": {"allow": "all"}}', "permissions.allow", ["a"])
    with pytest.raises(sandbox.UnusableAllowlistFile):
        sandbox.json_list_add("{nope", "permissions.allow", ["a"])
