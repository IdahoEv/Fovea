"""`fovea install` / `fovea uninstall`: OpenCode wrappers, skills, delegation config, wm shim (ADR-0008, E4)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from fovea import cli
from fovea.install import assets

ROOT = assets.clone_root()


@pytest.fixture
def dirs(state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    oc = tmp_path / "opencode"
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(oc))
    return {"oc": oc, "bin": tmp_path / "bin", "state": state_root}


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    rc = cli.main(list(args))
    out = capsys.readouterr()
    return rc, out.out + out.err


def test_install_writes_wrappers_skills_shim_and_config(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]))
    assert rc == 0, out
    wrappers = sorted(p.stem for p in (dirs["oc"] / "commands").glob("*.md"))
    assert wrappers == sorted(assets.M1A_OPENCODE_COMMANDS)
    assert len(wrappers) == 15
    start = (dirs["oc"] / "commands" / "start.md").read_text(encoding="utf-8")
    assert f"{ROOT}/skills/start/SKILL.md" in start and f"{ROOT}/assets/prompts/backends/opencode.md" in start
    assert "Arguments: $ARGUMENTS" in start
    assert "# Start a Ticket" not in start

    skills = sorted(p.name for p in (dirs["oc"] / "skills").iterdir())
    assert len(skills) == 9 and "start" not in skills
    assert all(Path(os.readlink(dirs["oc"] / "skills" / s)) == ROOT / "assets" / "skills" / s for s in skills)

    shim = dirs["bin"] / "wm"
    assert shim.read_text(encoding="utf-8") == '#!/bin/sh\nexec fovea worktree "$@"\n'
    assert os.access(shim, os.X_OK)

    config = json.loads((dirs["oc"] / "opencode.json").read_text(encoding="utf-8"))
    assert config["experimental"]["subagent_depth"] == 2
    assert "workflow-manager" in config["agents"]
    assert "CLAUDE_CODE_PLUGIN_DIRS" in out and str(dirs["state"]) in out

    rc, out = run(capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]))
    assert rc == 0, out


def test_install_never_overwrites_unowned_files(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    (dirs["oc"] / "commands").mkdir(parents=True)
    (dirs["oc"] / "commands" / "merge.md").write_text("dotfiles wrapper\n", encoding="utf-8")
    rc, out = run(capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]))
    assert rc == 1 and "merge.md exists and was not written by Fovea" in out
    assert (dirs["oc"] / "commands" / "merge.md").read_text(encoding="utf-8") == "dotfiles wrapper\n"
    assert not (dirs["oc"] / "commands" / "start.md").exists()
    assert not (dirs["bin"] / "wm").exists()


def test_config_changes_wait_for_approval(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    dirs["oc"].mkdir(parents=True)
    (dirs["oc"] / "opencode.json").write_text('{"theme": "dark"}\n', encoding="utf-8")
    rc, out = run(capsys, "install", "--bin-dir", str(dirs["bin"]))
    assert rc == 0 and "not applied (needs approval)" in out
    assert json.loads((dirs["oc"] / "opencode.json").read_text(encoding="utf-8")) == {"theme": "dark"}


def test_uninstall_reverses_exactly_what_install_wrote(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    dirs["oc"].mkdir(parents=True)
    original = {"theme": "dark", "experimental": {"subagent_depth": 1}}
    (dirs["oc"] / "opencode.json").write_text(json.dumps(original), encoding="utf-8")
    (dirs["oc"] / "commands").mkdir()
    (dirs["oc"] / "commands" / "mine.md").write_text("user's own command\n", encoding="utf-8")
    assert run(capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]))[0] == 0

    (dirs["oc"] / "commands" / "land.md").write_text("edited by the user\n", encoding="utf-8")
    rc, out = run(capsys, "uninstall")
    assert rc == 1 and "land.md changed since install" in out
    assert sorted(p.name for p in (dirs["oc"] / "commands").iterdir()) == ["land.md", "mine.md"]
    assert not (dirs["oc"] / "skills").exists() or not any((dirs["oc"] / "skills").iterdir())
    assert not (dirs["bin"] / "wm").exists()
    assert json.loads((dirs["oc"] / "opencode.json").read_text(encoding="utf-8")) == original


def test_reinstall_repoints_fovea_owned_symlink(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]))
    assert rc == 0, out
    link = dirs["oc"] / "skills" / "terse-docs"
    link.unlink()
    link.symlink_to(dirs["state"])
    rc, out = run(capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]))
    assert rc == 0, out
    assert Path(os.readlink(link)) == ROOT / "assets" / "skills" / "terse-docs"


def test_invalid_json_config_leaves_install_repeatable(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    dirs["oc"].mkdir(parents=True)
    (dirs["oc"] / "opencode.json").write_text('{"theme": "dark",}\n', encoding="utf-8")
    rc, out = run(capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]))
    assert rc == 0, out
    assert "edit by hand" in out
    rc, out = run(capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]))
    assert rc == 0, out


def test_uninstall_leaves_commented_config_alone(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]))
    assert rc == 0, out
    path = dirs["oc"] / "opencode.json"
    path.write_text("// my note\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    rc, out = run(capsys, "uninstall")
    assert rc == 1 and "edit by hand" in out
    assert path.read_text(encoding="utf-8").startswith("// my note")


def test_glob_in_string_value_is_not_mistaken_for_a_comment(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    dirs["oc"].mkdir(parents=True)
    (dirs["oc"] / "opencode.json").write_text('{"watch": ["src/**/*.ts"]}\n', encoding="utf-8")
    rc, out = run(capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]))
    assert rc == 0 and "edit by hand" not in out, out
    rc, out = run(capsys, "uninstall")
    assert rc == 0, out
    assert json.loads((dirs["oc"] / "opencode.json").read_text(encoding="utf-8")) == {"watch": ["src/**/*.ts"]}


def test_unexpected_config_structure_is_left_pending_without_orphaning_files(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    dirs["oc"].mkdir(parents=True)
    (dirs["oc"] / "opencode.json").write_text('{"experimental": null}\n', encoding="utf-8")
    rc, out = run(capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]))
    assert rc == 0, out
    assert "edit by hand" in out
    rc, out = run(capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]))
    assert rc == 0, out


def test_reinstall_after_config_edit_updates_manifest_in_place_for_clean_uninstall(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    dirs["oc"].mkdir(parents=True)
    original = {"theme": "dark"}
    (dirs["oc"] / "opencode.json").write_text(json.dumps(original), encoding="utf-8")
    assert run(capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]))[0] == 0

    edited = json.loads((dirs["oc"] / "opencode.json").read_text(encoding="utf-8"))
    edited["experimental"]["subagent_depth"] = 1
    (dirs["oc"] / "opencode.json").write_text(json.dumps(edited), encoding="utf-8")

    assert run(capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]))[0] == 0
    rc, out = run(capsys, "uninstall")
    assert rc == 0, out
    assert json.loads((dirs["oc"] / "opencode.json").read_text(encoding="utf-8")) == original



JSONC_CONFIGURED = """{
  "experimental": {"subagent_depth": 2}, // inline note
  /* block
     comment */
  "agents": {"workflow-manager": {"mode": "all"} /* trailing block */},
  "watch": ["src/**/*.ts", "http://example.com/a"],
  "quote": "say \\"// not a comment\\""
}
"""


def test_read_config_strips_inline_and_block_comments_outside_strings(tmp_path: Path) -> None:
    from fovea.install import opencode as oc

    (tmp_path / "opencode.jsonc").write_text(JSONC_CONFIGURED, encoding="utf-8")
    config = oc.read_config(tmp_path)
    assert config["experimental"] == {"subagent_depth": 2}
    assert config["watch"] == ["src/**/*.ts", "http://example.com/a"]
    assert config["quote"] == 'say "// not a comment"'
    assert oc.delegation_gaps(config) == []


def test_install_recognises_delegation_already_set_in_commented_jsonc(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    dirs["oc"].mkdir(parents=True)
    (dirs["oc"] / "opencode.jsonc").write_text(JSONC_CONFIGURED, encoding="utf-8")
    rc, out = run(capsys, "install", "--dry-run", "--bin-dir", str(dirs["bin"]))
    assert rc == 0, out
    assert "config" not in [line.split()[0] for line in out.splitlines() if line.strip()]


def test_unterminated_block_comment_is_not_parsed(tmp_path: Path) -> None:
    from fovea.install import opencode as oc

    (tmp_path / "opencode.jsonc").write_text('{"experimental": {"subagent_depth": 2}} /* open', encoding="utf-8")
    assert oc.read_config(tmp_path) == {}
