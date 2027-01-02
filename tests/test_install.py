"""`fovea install` / `fovea uninstall`: OpenCode wrappers, Codex and agy skill pointers, skills,
delegation config, wm shim (ADR-0008, E4)."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

from conftest import SYSTEM_PATH, git, make_repo
from fovea import cli
from fovea.install import assets, shims

ROOT = assets.clone_root()

CODEX_COMMANDS = {
    "governor", "pick", "groom", "remind", "walkthrough", "handoff", "start", "implement", "discuss", "talk", "iterate",
    "review-cycle", "review-round", "local-review-cycle", "local-review-round",
    "github-review-cycle", "github-review-round", "open-pr", "github-review-comments",
    "merge", "sync", "finalize", "land",
}
AGY_COMMANDS = {
    "governor", "pick", "groom", "remind", "walkthrough", "handoff", "start", "implement", "discuss", "talk", "iterate",
    "review-cycle", "review-round", "local-review-cycle", "local-review-round",
    "github-review-cycle", "github-review-round", "open-pr", "github-review-comments",
    "merge", "sync", "finalize", "land",
}


@pytest.fixture
def dirs(state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    oc = tmp_path / "opencode"
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(oc))
    codex_home = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    tools = tmp_path / "tools"
    script(tools / "fovea", f"#!{sys.executable}\n")
    monkeypatch.setenv("PATH", str(tools))
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    return {
        "oc": oc, "codex": codex_home, "agy": tmp_path / "agy", "bin": tmp_path / "bin",
        "state": state_root, "config": tmp_path / "xdg-config" / "fovea", "tools": tools,
    }


def script(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def _seed_git_common_dir(git_dir: Path) -> None:
    (git_dir / "info").mkdir(parents=True)
    (git_dir / "objects" / "pack").mkdir(parents=True)
    (git_dir / "objects" / "info").mkdir()
    (git_dir / "refs" / "heads").mkdir(parents=True)
    (git_dir / "refs" / "tags").mkdir()
    (git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (git_dir / "config").write_text("[core]\n\trepositoryformatversion = 0\n", encoding="utf-8")


def _write_install_repos(dirs: dict[str, Path], repos: list[str | Path]) -> None:
    config = dirs["config"] / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        "install:\n  repos:\n" + "".join(f"    - {json.dumps(str(repo))}\n" for repo in repos),
        encoding="utf-8",
    )


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    rc = cli.main(list(args))
    out = capsys.readouterr()
    return rc, out.out + out.err


def install(capsys: pytest.CaptureFixture[str], dirs: dict[str, Path], *args: str) -> tuple[int, str]:
    return run(
        capsys, "install", *args, "--bin-dir", str(dirs["bin"]), "--agy-dir", str(dirs["agy"]),
        "--agy-cli-dir", str(dirs["agy"]),
    )


def test_install_writes_wrappers_skills_shim_and_config(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    wrappers = sorted(p.stem for p in (dirs["oc"] / "commands").glob("*.md"))
    assert wrappers == sorted(assets.M1A_OPENCODE_COMMANDS)
    assert len(wrappers) == 23
    start = (dirs["oc"] / "commands" / "start.md").read_text(encoding="utf-8")
    assert f"{ROOT}/skills/start/SKILL.md" in start and f"{ROOT}/assets/prompts/backends/opencode.md" in start
    assert "Arguments: $ARGUMENTS" in start
    assert "# Start a Ticket" not in start

    skills = sorted(p.name for p in (dirs["oc"] / "skills").iterdir())
    assert len(skills) == 9 and "start" not in skills
    assert all(Path(os.readlink(dirs["oc"] / "skills" / s)) == ROOT / "assets" / "skills" / s for s in skills)

    shim = dirs["bin"] / "wm"
    assert shim.read_text(encoding="utf-8").startswith(f"#!{sys.executable}\n")
    assert os.access(shim, os.X_OK)

    config = json.loads((dirs["oc"] / "opencode.json").read_text(encoding="utf-8"))
    assert config["experimental"]["subagent_depth"] == 2
    assert "workflow-manager" in config["agents"]
    assert "CLAUDE_CODE_PLUGIN_DIRS" in out and str(dirs["state"]) in out
    assert '"command": "fovea statusline"' in out

    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out


def test_install_never_overwrites_unowned_files(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    (dirs["oc"] / "commands").mkdir(parents=True)
    (dirs["oc"] / "commands" / "merge.md").write_text("dotfiles wrapper\n", encoding="utf-8")
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 1 and "merge.md exists and was not written by Fovea" in out
    assert (dirs["oc"] / "commands" / "merge.md").read_text(encoding="utf-8") == "dotfiles wrapper\n"
    assert not (dirs["oc"] / "commands" / "start.md").exists()
    assert not (dirs["bin"] / "wm").exists()


def test_config_changes_wait_for_approval(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    dirs["oc"].mkdir(parents=True)
    (dirs["oc"] / "opencode.json").write_text('{"theme": "dark"}\n', encoding="utf-8")
    rc, out = install(capsys, dirs)
    assert rc == 0 and "not applied (needs approval)" in out
    assert json.loads((dirs["oc"] / "opencode.json").read_text(encoding="utf-8")) == {"theme": "dark"}


def test_uninstall_reverses_exactly_what_install_wrote(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    dirs["oc"].mkdir(parents=True)
    original = {"theme": "dark", "experimental": {"subagent_depth": 1}}
    (dirs["oc"] / "opencode.json").write_text(json.dumps(original), encoding="utf-8")
    (dirs["oc"] / "commands").mkdir()
    (dirs["oc"] / "commands" / "mine.md").write_text("user's own command\n", encoding="utf-8")
    assert install(capsys, dirs, "--yes")[0] == 0

    (dirs["oc"] / "commands" / "land.md").write_text("edited by the user\n", encoding="utf-8")
    rc, out = run(capsys, "uninstall")
    assert rc == 1 and "land.md changed since install" in out
    assert sorted(p.name for p in (dirs["oc"] / "commands").iterdir()) == ["land.md", "mine.md"]
    assert not (dirs["oc"] / "skills").exists() or not any((dirs["oc"] / "skills").iterdir())
    assert not (dirs["bin"] / "wm").exists()
    assert json.loads((dirs["oc"] / "opencode.json").read_text(encoding="utf-8")) == original


def test_reinstall_repoints_fovea_owned_symlink(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    link = dirs["oc"] / "skills" / "terse-docs"
    link.unlink()
    link.symlink_to(dirs["state"])
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    assert Path(os.readlink(link)) == ROOT / "assets" / "skills" / "terse-docs"


def test_invalid_json_config_leaves_install_repeatable(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    dirs["oc"].mkdir(parents=True)
    (dirs["oc"] / "opencode.json").write_text('{"theme": "dark",}\n', encoding="utf-8")
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    assert "edit by hand" in out
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out


def test_uninstall_leaves_commented_config_alone(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    path = dirs["oc"] / "opencode.json"
    path.write_text("// my note\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    rc, out = run(capsys, "uninstall")
    assert rc == 1 and "edit by hand" in out
    assert path.read_text(encoding="utf-8").startswith("// my note")


def test_glob_in_string_value_is_not_mistaken_for_a_comment(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    dirs["oc"].mkdir(parents=True)
    (dirs["oc"] / "opencode.json").write_text('{"watch": ["src/**/*.ts"]}\n', encoding="utf-8")
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0 and "edit by hand" not in out, out
    rc, out = run(capsys, "uninstall")
    assert rc == 0, out
    assert json.loads((dirs["oc"] / "opencode.json").read_text(encoding="utf-8")) == {"watch": ["src/**/*.ts"]}


def test_unexpected_config_structure_is_left_pending_without_orphaning_files(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    dirs["oc"].mkdir(parents=True)
    (dirs["oc"] / "opencode.json").write_text('{"experimental": null}\n', encoding="utf-8")
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    assert "edit by hand" in out
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out


def test_reinstall_after_config_edit_updates_manifest_in_place_for_clean_uninstall(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    dirs["oc"].mkdir(parents=True)
    original = {"theme": "dark"}
    (dirs["oc"] / "opencode.json").write_text(json.dumps(original), encoding="utf-8")
    assert install(capsys, dirs, "--yes")[0] == 0

    edited = json.loads((dirs["oc"] / "opencode.json").read_text(encoding="utf-8"))
    edited["experimental"]["subagent_depth"] = 1
    (dirs["oc"] / "opencode.json").write_text(json.dumps(edited), encoding="utf-8")

    assert install(capsys, dirs, "--yes")[0] == 0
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
    rc, out = install(capsys, dirs, "--dry-run")
    assert rc == 0, out
    assert "config" not in [line.split()[0] for line in out.splitlines() if line.strip()]


def test_unterminated_block_comment_is_not_parsed(tmp_path: Path) -> None:
    from fovea.install import opencode as oc

    (tmp_path / "opencode.jsonc").write_text('{"experimental": {"subagent_depth": 2}} /* open', encoding="utf-8")
    assert oc.read_config(tmp_path) == {}


JSONC_TRAILING = """{
  "experimental": {"subagent_depth": 2,}, // note
  "agents": {
    "workflow-manager": {"mode": "all"}, /* block */
  },
  "watch": ["src/**/*.ts", "http://example.com/a",],
  "quote": "comma, } stays",
}
"""


def test_read_config_drops_trailing_commas_outside_strings(tmp_path: Path) -> None:
    from fovea.install import opencode as oc

    (tmp_path / "opencode.jsonc").write_text(JSONC_TRAILING, encoding="utf-8")
    config = oc.read_config(tmp_path)
    assert config["experimental"] == {"subagent_depth": 2}
    assert config["agents"] == {"workflow-manager": {"mode": "all"}}
    assert config["watch"] == ["src/**/*.ts", "http://example.com/a"]
    assert config["quote"] == "comma, } stays"
    assert oc.delegation_gaps(config) == []


NESTED_EXEC = ("exec ", "subprocess", "os.exec", "os.system")


def assert_single_hop(script: str) -> None:
    shebang, _, body = script.partition("\n")
    interpreter = shebang.removeprefix("#!").split()
    assert shebang.startswith("#!") and len(interpreter) == 1, shebang
    assert Path(interpreter[0]).is_absolute() and Path(interpreter[0]).name.startswith("python"), shebang
    assert not shims.is_shim(interpreter[0]), shebang
    assert not any(marker in body for marker in NESTED_EXEC), body


def test_wm_shim_execs_python_directly_with_one_hop(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    assert install(capsys, dirs, "--yes")[0] == 0
    assert_single_hop((dirs["bin"] / "wm").read_text(encoding="utf-8"))
    for bad in ("#!/bin/sh\nexec fovea worktree \"$@\"\n", "#!/usr/bin/env python3\n", "#!python3\n",
                "#!/home/u/.pyenv/shims/python3\n"):
        with pytest.raises(AssertionError):
            assert_single_hop(bad)


def test_wm_shim_runs_the_worktree_command(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    assert install(capsys, dirs, "--yes")[0] == 0
    res = subprocess.run([str(dirs["bin"] / "wm"), "--help"], capture_output=True, text=True, check=False)
    assert res.returncode == 0 and "worktree" in res.stdout, res.stderr


def test_hook_pointers_call_the_console_script_directly() -> None:
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    commands = [h["command"] for groups in hooks.values() for group in groups for h in group["hooks"]]
    assert commands
    for command in commands:
        argv = shlex.split(command)
        assert argv[0] == "fovea-hook" and len(argv) == 2, command
        assert not any(ch in command for ch in ";|&$`"), command


def test_shim_warning_flags_entry_points_under_shims_or_with_shim_interpreters(tmp_path: Path) -> None:
    shim_dir, real_dir = tmp_path / "pyenv" / "shims", tmp_path / "bin"
    script(shim_dir / "fovea", "#!/bin/sh\n")
    script(shim_dir / "python3", "#!/bin/sh\n")
    script(real_dir / "fovea-hook", f"#!{shim_dir / 'python3'}\n")
    path = os.pathsep.join([str(shim_dir), str(real_dir)])

    warnings = shims.shim_warnings(path, ROOT)
    assert warnings[0].startswith(f"fovea runs through a version-manager shim ({shim_dir / 'fovea'})")
    assert warnings[1].startswith(f"fovea-hook runs through a version-manager shim ({shim_dir / 'python3'})")
    assert all("uv tool install <clone>" in w for w in warnings)

    script(real_dir / "fovea-hook", "#!/usr/bin/env python3\n")
    assert shims.shim_warnings(path, ROOT)[1].startswith("fovea-hook runs through a version-manager shim (")

    script(real_dir / "fovea-hook", "#!/opt/tools/fovea/bin/python\n")
    assert shims.shim_warnings(str(real_dir), ROOT) == []


def test_install_check_reports_shims_without_writing(
    dirs: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    script(tmp_path / "asdf" / "shims" / "fovea-hook", "#!/bin/sh\n")
    monkeypatch.setenv("PATH", str(tmp_path / "asdf" / "shims"))
    rc, out = install(capsys, dirs, "--check")
    assert rc == 1 and "warning: fovea-hook runs through a version-manager shim" in out
    assert not dirs["bin"].exists()
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert install(capsys, dirs, "--check")[0] == 0


def test_wm_shim_takes_the_installed_fovea_interpreter_not_the_active_venv(
    dirs: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    venv = tmp_path / "worktree" / ".venv"
    script(venv / "bin" / "fovea", "#!/worktree/.venv/bin/python\n")
    script(dirs["tools"] / "fovea", "#!/opt/tools/fovea/bin/python\n")
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    monkeypatch.setenv("PATH", os.pathsep.join([str(venv / "bin"), str(dirs["tools"])]))
    assert install(capsys, dirs, "--yes")[0] == 0
    assert (dirs["bin"] / "wm").read_text(encoding="utf-8").startswith("#!/opt/tools/fovea/bin/python\n")


def test_wm_shim_falls_back_to_the_running_interpreter_with_a_warning(
    dirs: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0 and "`fovea` is not on PATH" in out
    assert (dirs["bin"] / "wm").read_text(encoding="utf-8").startswith(f"#!{sys.executable}\n")


@pytest.mark.parametrize(
    "shebang",
    ["#!/usr/bin/env bash\n", "#!/bin/sh\nexec '/path with space/python' \"$0\" \"$@\"\n", "#!/usr/bin/env nosuchpy\n"],
    ids=["pyenv-shim", "sh-trampoline", "env-missing"],
)
def test_wm_shim_falls_back_when_fovea_interpreter_is_not_a_real_python(
    shebang: str, dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    script(dirs["tools"] / "bash", "#!/bin/sh\n")
    script(dirs["tools"] / "fovea", shebang)
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0 and f"wm shim uses {sys.executable}" in out, out
    assert_single_hop((dirs["bin"] / "wm").read_text(encoding="utf-8"))


def test_wm_fallback_warning_names_a_found_fovea_without_a_python_shebang(tmp_path: Path) -> None:
    fovea = tmp_path / "shims" / "fovea"
    fovea.parent.mkdir()
    fovea.write_bytes(b"\xcf\xfa\xed\xfe binary")
    fovea.chmod(0o755)
    interpreter, warning = shims.wm_interpreter(str(fovea.parent), "/usr/bin/python3")
    assert interpreter == "/usr/bin/python3"
    assert str(fovea) in warning and "not on PATH" not in warning


def test_interpreter_of_returns_none_when_env_target_is_missing(tmp_path: Path) -> None:
    fovea = script(tmp_path / "fovea", "#!/usr/bin/env nosuchpy\n")
    assert shims.interpreter_of(str(fovea), str(tmp_path)) is None


def test_wm_shim_ignores_a_python_shebang_on_a_fovea_under_shims(tmp_path: Path) -> None:
    fovea = script(tmp_path / "shims" / "fovea", f"#!{sys.executable}\n")
    interpreter, warning = shims.wm_interpreter(str(fovea.parent), "/usr/bin/python3")
    assert interpreter == "/usr/bin/python3" and str(fovea) in warning


def test_wm_interpreter_warns_when_the_fallback_path_has_spaces(tmp_path: Path) -> None:
    interpreter, warning = shims.wm_interpreter(str(tmp_path / "empty"), "/Users/Jo Smith/.venv/bin/python")
    assert interpreter == "/Users/Jo Smith/.venv/bin/python"
    assert "contains whitespace" in warning and "`fovea worktree`" in warning


@pytest.mark.parametrize(
    ("backend", "key", "commands"),
    [("codex", "codex", CODEX_COMMANDS), ("agy", "agy", AGY_COMMANDS)],
    ids=["codex", "agy"],
)
def test_install_writes_pointer_wrappers(
    backend: str, key: str, commands: set[str], dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    skills = dirs[key] / "skills"
    assert sorted(p.name for p in skills.iterdir()) == sorted(commands)
    wrapper = (skills / "start" / "SKILL.md").read_text(encoding="utf-8")
    meta = yaml.safe_load(wrapper.split("---\n")[1])
    assert meta["name"] == "start" and meta["description"]
    assert f"{ROOT}/skills/start/SKILL.md" in wrapper
    assert f"{ROOT}/assets/prompts/backends/{backend}.md" in wrapper
    assert "# Start a Ticket" not in wrapper


def test_install_writes_no_codex_wrappers_under_agents_skills(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(capsys, dirs, "--yes")[0] == 0
    manifest = json.loads((dirs["config"] / "install-manifest.json").read_text(encoding="utf-8"))
    assert not any(Path(e["path"]).is_relative_to(Path.home() / ".agents") for e in manifest["entries"])


def test_every_generated_wrapper_has_parseable_frontmatter(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(capsys, dirs, "--yes")[0] == 0
    wrappers = (
        sorted((dirs["oc"] / "commands").glob("*.md"))
        + sorted((dirs["codex"] / "skills").glob("*/SKILL.md"))
        + sorted((dirs["agy"] / "skills").glob("*/SKILL.md"))
    )
    for wrapper in wrappers:
        meta = yaml.safe_load(wrapper.read_text(encoding="utf-8").split("---\n")[1])
        assert isinstance(meta, dict) and meta["description"], wrapper
    finalize = yaml.safe_load((dirs["oc"] / "commands" / "finalize.md").read_text(encoding="utf-8").split("---\n")[1])
    assert finalize["description"].startswith("Post-merge housekeeping")


@pytest.mark.parametrize("agent", ["codex", "agy"])
def test_skill_wrappers_skip_registry_entries_without_a_skill(agent: str, tmp_path: Path) -> None:
    from fovea.install import plan as install_plan

    (tmp_path / "skills" / "wrapped").mkdir(parents=True)
    (tmp_path / "skills" / "wrapped" / "SKILL.md").write_text("---\ndescription: Wrapped\n---\n", encoding="utf-8")
    registry = {
        "wrapped": {"agents_m1b": [agent]},
        "unsupported": {"agents_m1b": ["other"]},
        "template": {"agents_m1b": [agent]},
    }
    actions = install_plan._skill_wrappers(registry, agent, tmp_path / "out", tmp_path)
    assert [Path(a.path).parent.name for a in actions] == ["wrapped"]


def test_skill_wrappers_reject_an_unregistered_agent(tmp_path: Path) -> None:
    from fovea.install import plan as install_plan

    with pytest.raises(KeyError):
        install_plan._skill_wrappers({}, "other", tmp_path / "out", tmp_path)


@pytest.mark.parametrize("key", ["codex", "agy"])
def test_install_reports_a_clash_without_writing_anything(
    key: str, dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    wrapper = dirs[key] / "skills" / "pick" / "SKILL.md"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text("dotfiles wrapper\n", encoding="utf-8")
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 1 and "pick/SKILL.md exists and was not written by Fovea" in out
    assert wrapper.read_text(encoding="utf-8") == "dotfiles wrapper\n"
    assert not (dirs[key] / "skills" / "start").exists()
    assert not (dirs["oc"] / "commands").exists()
    assert not dirs["codex" if key == "agy" else "agy"].exists()
    assert not (dirs["bin"] / "wm").exists()


def test_install_rejects_overlapping_codex_and_agy_config_dirs(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out = run(
        capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]), "--agy-dir", str(dirs["codex"]),
        "--agy-cli-dir", str(dirs["agy"]),
    )
    assert rc == 1 and "planned more than once" in out
    assert not dirs["codex"].exists()
    assert not (dirs["oc"] / "commands").exists()
    assert not (dirs["bin"] / "wm").exists()


def test_install_rejects_a_planned_path_under_a_planned_symlink(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    skill_link = dirs["oc"] / "skills" / "terse-docs"
    rc, out = run(
        capsys, "install", "--yes", "--bin-dir", str(skill_link), "--agy-dir", str(dirs["agy"]),
        "--agy-cli-dir", str(dirs["agy"]),
    )
    assert rc == 1 and "overlaps planned path" in out
    assert not dirs["oc"].exists()
    assert not dirs["agy"].exists()
    assert not (ROOT / "assets" / "skills" / "terse-docs" / "wm").exists()


@pytest.mark.parametrize("key", ["codex", "agy"])
def test_install_refuses_a_file_where_a_skills_directory_belongs(
    key: str, dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    dirs[key].mkdir(parents=True)
    (dirs[key] / "skills").write_text("not a directory\n", encoding="utf-8")
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 1 and "is not a directory" in out
    assert (dirs[key] / "skills").read_text(encoding="utf-8") == "not a directory\n"
    assert not (dirs["oc"] / "commands").exists()


@pytest.mark.parametrize("key", ["codex", "agy"])
@pytest.mark.parametrize("parts", [("skills",), ("skills", "pick")], ids=["skills", "skill"])
def test_install_refuses_a_symlinked_ancestor_in_a_skill_tree(
    key: str,
    parts: tuple[str, ...],
    dirs: dict[str, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = tmp_path / "dotfiles-skills"
    target.mkdir()
    link = dirs[key].joinpath(*parts)
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target, target_is_directory=True)
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 1 and f"{link} is a symlink" in out
    assert list(target.iterdir()) == []
    assert not (dirs["oc"] / "commands").exists()


@pytest.mark.parametrize("key", ["codex", "agy"])
def test_install_refuses_a_symlinked_ancestor_above_an_existing_skill_dir(
    key: str, dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "dotfiles-skills"
    (target / "start").mkdir(parents=True)
    link = dirs[key] / "skills"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target, target_is_directory=True)
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 1 and f"{link} is a symlink" in out
    assert list((target / "start").iterdir()) == []
    assert not (dirs["oc"] / "commands").exists()


def test_install_follows_a_symlinked_config_root(
    dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    codex_target = tmp_path / "dotfiles-codex"
    codex_target.mkdir()
    dirs["codex"].symlink_to(codex_target, target_is_directory=True)
    opencode_target = tmp_path / "dotfiles-opencode"
    opencode_target.mkdir()
    dirs["oc"].symlink_to(opencode_target, target_is_directory=True)
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    assert (codex_target / "skills" / "start" / "SKILL.md").is_file()
    assert (opencode_target / "commands" / "start.md").is_file()
    assert run(capsys, "uninstall")[0] == 0
    assert not (codex_target / "skills").exists()
    assert not (opencode_target / "commands").exists()


@pytest.mark.parametrize("key", ["codex", "agy"])
def test_install_refuses_a_directory_where_a_wrapper_file_belongs(
    key: str, dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    (dirs[key] / "skills" / "merge" / "SKILL.md").mkdir(parents=True)
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 1 and "SKILL.md is a directory, not a file Fovea wrote" in out
    assert not (dirs["oc"] / "commands").exists()


@pytest.mark.parametrize("key", ["codex", "agy"])
def test_uninstall_removes_wrappers_and_only_fovea_created_skill_dirs(
    key: str, dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    existing = dirs[key] / "skills" / "pick"
    existing.mkdir(parents=True)
    (existing / "notes.md").write_text("mine\n", encoding="utf-8")
    assert install(capsys, dirs, "--yes")[0] == 0
    rc, out = run(capsys, "uninstall")
    assert rc == 0, out
    assert not (existing / "SKILL.md").exists()
    assert (existing / "notes.md").read_text(encoding="utf-8") == "mine\n"
    assert sorted(p.name for p in (dirs[key] / "skills").iterdir()) == ["pick"]


@pytest.mark.parametrize("key", ["codex", "agy"])
def test_uninstall_removes_the_empty_skill_tree_install_created(
    key: str, dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(capsys, dirs, "--yes")[0] == 0
    assert (dirs[key] / "skills" / "start" / "SKILL.md").is_file()
    rc, out = run(capsys, "uninstall")
    assert rc == 0, out
    assert not dirs[key].exists()


@pytest.mark.parametrize("key", ["codex", "agy"])
def test_uninstall_retries_a_skill_dir_holding_a_kept_file(
    key: str, dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(capsys, dirs, "--yes")[0] == 0
    wrapper = dirs[key] / "skills" / "start" / "SKILL.md"
    installed = wrapper.read_text(encoding="utf-8")
    wrapper.write_text("mine\n", encoding="utf-8")
    rc, out = run(capsys, "uninstall")
    assert rc == 1 and "changed since install" in out
    assert wrapper.read_text(encoding="utf-8") == "mine\n"
    wrapper.write_text(installed, encoding="utf-8")
    assert run(capsys, "uninstall")[0] == 0
    assert not (dirs[key] / "skills" / "start").exists()
    assert not dirs[key].exists()
    assert not (dirs["config"] / "install-manifest.json").exists()


@pytest.mark.parametrize("key", ["codex", "agy"])
def test_uninstall_keeps_a_directory_placed_where_a_wrapper_file_was(
    key: str, dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(capsys, dirs, "--yes")[0] == 0
    wrapper = dirs[key] / "skills" / "start" / "SKILL.md"
    wrapper.unlink()
    wrapper.mkdir()
    rc, out = run(capsys, "uninstall")
    assert rc == 1 and "is a directory" in out
    assert wrapper.is_dir()
    assert not (dirs[key] / "skills" / "pick" / "SKILL.md").exists()
    assert (dirs["config"] / "install-manifest.json").exists()
    wrapper.rmdir()
    assert run(capsys, "uninstall")[0] == 0
    assert not dirs[key].exists()
    assert not (dirs["config"] / "install-manifest.json").exists()


@pytest.mark.parametrize("key", ["codex", "agy"])
def test_uninstall_refuses_wrappers_under_a_symlinked_parent(
    key: str, dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(capsys, dirs, "--yes")[0] == 0
    start = dirs[key] / "skills" / "start"
    installed = (start / "SKILL.md").read_text(encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SKILL.md").write_text(installed, encoding="utf-8")
    (start / "SKILL.md").unlink()
    start.rmdir()
    start.symlink_to(outside, target_is_directory=True)
    rc, out = run(capsys, "uninstall")
    assert rc == 1 and f"{start} is a symlink" in out
    assert (outside / "SKILL.md").read_text(encoding="utf-8") == installed
    assert (dirs["config"] / "install-manifest.json").exists()


@pytest.mark.parametrize("key", ["codex", "agy"])
def test_uninstall_refuses_a_symlink_placed_where_a_wrapper_file_was(
    key: str, dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(capsys, dirs, "--yes")[0] == 0
    wrapper = dirs[key] / "skills" / "start" / "SKILL.md"
    installed = wrapper.read_text(encoding="utf-8")
    outside = tmp_path / "outside.md"
    outside.write_text(installed, encoding="utf-8")
    wrapper.unlink()
    wrapper.symlink_to(outside)
    rc, out = run(capsys, "uninstall")
    assert rc == 1 and f"{wrapper} is a symlink" in out
    assert outside.read_text(encoding="utf-8") == installed
    assert wrapper.is_symlink()
    assert (dirs["config"] / "install-manifest.json").exists()


@pytest.mark.parametrize("key", ["codex", "agy"])
def test_uninstall_drops_a_recorded_dir_that_is_already_gone(
    key: str, dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(capsys, dirs, "--yes")[0] == 0
    for wrapper in (dirs[key] / "skills").glob("*/SKILL.md"):
        wrapper.unlink()
    (dirs[key] / "skills" / "start").rmdir()
    assert run(capsys, "uninstall")[0] == 0
    assert not (dirs["config"] / "install-manifest.json").exists()


def test_relative_codex_home_uninstalls_from_any_directory(
    dirs: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setenv("CODEX_HOME", "codexcfg")
    monkeypatch.chdir(work)
    assert install(capsys, dirs, "--yes")[0] == 0
    assert (work / "codexcfg" / "skills" / "start" / "SKILL.md").is_file()
    monkeypatch.chdir(elsewhere)
    assert run(capsys, "uninstall")[0] == 0
    assert not (work / "codexcfg").exists()
    assert not (elsewhere / "codexcfg").exists()


@pytest.mark.parametrize("key", ["codex", "agy"])
def test_reinstall_keeps_generated_wrappers_owned_for_a_clean_uninstall(
    key: str, dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(capsys, dirs, "--yes")[0] == 0
    assert install(capsys, dirs, "--yes")[0] == 0
    rc, out = run(capsys, "uninstall")
    assert rc == 0, out
    assert not dirs[key].exists()


def test_codex_config_dir_follows_codex_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fovea.install import codex

    monkeypatch.chdir(tmp_path)
    assert codex.config_dir({"CODEX_HOME": "/opt/codex"}) == Path("/opt/codex")
    assert codex.config_dir({"CODEX_HOME": "relative"}) == (tmp_path / "relative").resolve()
    assert codex.config_dir({"CODEX_HOME": "~/.codex-alt"}) == (Path.home() / ".codex-alt").resolve()
    assert codex.config_dir({}) == (Path.home() / ".codex").resolve()


def test_config_dir_matches_default_when_override_is_a_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fovea.install import agy, codex

    home = tmp_path / "home"
    home.mkdir()
    target = tmp_path / "dotfiles-codex"
    target.mkdir()
    (home / ".codex").symlink_to(target, target_is_directory=True)
    monkeypatch.setenv("HOME", str(home))
    assert codex.config_dir({"CODEX_HOME": str(home / ".codex")}) == codex.config_dir({})
    (home / ".gemini").mkdir()
    (home / ".gemini" / "config").symlink_to(target, target_is_directory=True)
    assert agy.config_dir(str(home / ".gemini" / "config")) == agy.config_dir()


def test_agy_config_dir_defaults_to_gemini_config_with_an_override(tmp_path: Path) -> None:
    from fovea.install import agy

    default = (Path.home() / ".gemini" / "config").resolve()
    assert agy.config_dir() == default
    assert agy.config_dir(str(tmp_path / "x")) == (tmp_path / "x").resolve()
    assert agy.config_dir("") == default


def test_relative_agy_dir_uninstalls_from_any_directory(
    dirs: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(work)
    rc, out = run(
        capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]), "--agy-dir", "agycfg",
        "--agy-cli-dir", str(dirs["agy"]),
    )
    assert rc == 0, out
    assert (work / "agycfg" / "skills" / "start" / "SKILL.md").is_file()
    monkeypatch.chdir(elsewhere)
    assert run(capsys, "uninstall")[0] == 0
    assert not (work / "agycfg").exists()
    assert not (elsewhere / "agycfg").exists()


def test_the_herdr_header_mod_is_installed_with_the_modules_it_imports(
    state_root: Path, dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = tmp_path / "herdr-app"
    app.mkdir()

    install(capsys, dirs)

    mod = app / "mods" / "fovea-header"
    assert json.loads((mod / "mod.json").read_text(encoding="utf-8"))["place"] == "none"
    for name in re.findall(r'from "\./([^"]+)"', (mod / "main.js").read_text(encoding="utf-8")):
        assert (mod / name).is_file(), name
    run(capsys, "uninstall")
    assert not mod.exists()


def test_a_persons_own_header_mod_is_left_alone(
    state_root: Path, dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mine = tmp_path / "herdr-app" / "mods" / "fovea-header" / "main.js"
    mine.parent.mkdir(parents=True)
    mine.write_text("// mine\n", encoding="utf-8")

    rc, out = install(capsys, dirs)

    assert rc != 0 and "fovea-header" in out
    assert mine.read_text(encoding="utf-8") == "// mine\n"


def test_herdr_mods_are_installed_only_where_herdr_app_has_run(
    state_root: Path, dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = tmp_path / "herdr-app"
    install(capsys, dirs)
    assert not app.exists()

    app.mkdir()
    rc, _ = install(capsys, dirs)

    assert rc == 0 and (app / "mods" / "fovea" / "main.js").is_file()
    assert (app / "mods" / "fovea" / "glyph-workstream.svg").is_file()
    assert (app / "mods" / "fovea-footer" / "mod.json").is_file()
    for name in ("triage-panel.js", "list-mode.js"):
        shared = (ROOT / "assets" / "js" / name).read_text(encoding="utf-8")
        assert (app / "mods" / "fovea" / name).read_text(encoding="utf-8") == shared
    main = (app / "mods" / "fovea" / "main.js").read_text(encoding="utf-8")
    for name in re.findall(r'from "\./([^"]+)"', main):
        assert (app / "mods" / "fovea" / name).is_file(), name
    run(capsys, "uninstall")
    assert not (app / "mods").exists()


def test_install_writes_sandbox_allowlist_and_uninstall_removes_only_its_entries(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    import tomllib

    from fovea.record import paths

    dirs["codex"].mkdir(parents=True)
    (dirs["codex"] / "config.toml").write_text(
        '# mine\nmodel = "x"\n[sandbox_workspace_write]\nwritable_roots = ["/mine"]\n', encoding="utf-8"
    )
    dirs["agy"].mkdir(parents=True)
    (dirs["agy"] / "config.json").write_text(
        json.dumps({"userSettings": {"globalPermissionGrants": {"allow": ["command(git status)"]}}}), encoding="utf-8"
    )
    clone_git = str(paths.common_dir(paths.git_dir(ROOT)))  # type: ignore[arg-type]
    state = str(dirs["state"].resolve())

    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    codex_data = tomllib.loads((dirs["codex"] / "config.toml").read_text(encoding="utf-8"))
    roots = codex_data["sandbox_workspace_write"]["writable_roots"]
    assert roots == ["/mine", state, clone_git]
    assert "# mine" in (dirs["codex"] / "config.toml").read_text(encoding="utf-8")
    from fovea.install import agy as agy_install

    grants = json.loads((dirs["agy"] / "settings.json").read_text(encoding="utf-8"))["permissions"]["allow"]
    expected = [f"write_file({state}/**)", f"write_file({clone_git}/**)", *agy_install.command_grants()]
    assert grants == expected
    assert "command(fovea merge)" not in grants
    config_grants = json.loads((dirs["agy"] / "config.json").read_text(encoding="utf-8"))["userSettings"][
        "globalPermissionGrants"
    ]["allow"]
    assert config_grants == ["command(git status)", *grants]

    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    assert tomllib.loads((dirs["codex"] / "config.toml").read_text(encoding="utf-8"))["sandbox_workspace_write"][
        "writable_roots"
    ] == roots

    rc, out = run(capsys, "uninstall")
    assert rc == 0, out
    codex_text = (dirs["codex"] / "config.toml").read_text(encoding="utf-8")
    assert tomllib.loads(codex_text)["sandbox_workspace_write"]["writable_roots"] == ["/mine"]
    assert "# mine" in codex_text
    assert not (dirs["agy"] / "settings.json").exists()
    assert json.loads((dirs["agy"] / "config.json").read_text(encoding="utf-8"))["userSettings"][
        "globalPermissionGrants"
    ]["allow"] == ["command(git status)"]


def test_install_manifest_lives_outside_agent_writable_state_root(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(capsys, dirs, "--yes")[0] == 0
    assert (dirs["config"] / "install-manifest.json").is_file()
    assert not (dirs["state"] / "install-manifest.json").exists()


def test_install_reconciles_removed_repo_grants_and_keeps_user_entries(
    dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import tomllib

    first = (tmp_path / "first").resolve()
    second = (tmp_path / "second").resolve()
    _seed_git_common_dir(first / ".git")
    _seed_git_common_dir(second / ".git")
    dirs["codex"].mkdir(parents=True)
    (dirs["codex"] / "config.toml").write_text(
        '[sandbox_workspace_write]\nwritable_roots = ["/mine"]\n', encoding="utf-8"
    )
    _write_install_repos(dirs, [first, second])
    assert install(capsys, dirs, "--yes")[0] == 0
    _write_install_repos(dirs, [second])
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    roots = tomllib.loads((dirs["codex"] / "config.toml").read_text(encoding="utf-8"))[
        "sandbox_workspace_write"
    ]["writable_roots"]
    assert "/mine" in roots
    assert str((second / ".git").resolve()) in roots
    assert str((first / ".git").resolve()) not in roots
    grants = json.loads((dirs["agy"] / "settings.json").read_text(encoding="utf-8"))["permissions"]["allow"]
    assert any(str((second / ".git").resolve()) in grant for grant in grants)
    assert all(str((first / ".git").resolve()) not in grant for grant in grants)


def test_install_accepts_symlinked_config_that_already_has_the_grants(
    dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from fovea.record import paths

    state = str(dirs["state"].resolve())
    clone_git = str(paths.common_dir(paths.git_dir(ROOT)))  # type: ignore[arg-type]
    target = tmp_path / "dotfiles-config.toml"
    target.write_text(
        f'[sandbox_workspace_write]\nwritable_roots = ["{state}", "{clone_git}"]\n', encoding="utf-8"
    )
    dirs["codex"].mkdir(parents=True)
    (dirs["codex"] / "config.toml").symlink_to(target)
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    assert "not editable" not in out
    assert target.read_text(encoding="utf-8").startswith("[sandbox_workspace_write]\n")


def test_invalid_install_repos_warns_and_keeps_existing_grants(
    dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import tomllib

    repo = (tmp_path / "repo").resolve()
    _seed_git_common_dir(repo / ".git")
    _write_install_repos(dirs, [repo])
    assert install(capsys, dirs, "--yes")[0] == 0
    (dirs["config"] / "config.yaml").write_text("install:\n  repos: /not-a-list\n", encoding="utf-8")
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    assert "install.repos" in out and "keeping existing allowlist grants" in out
    roots = tomllib.loads((dirs["codex"] / "config.toml").read_text(encoding="utf-8"))[
        "sandbox_workspace_write"
    ]["writable_roots"]
    assert str((repo / ".git").resolve()) in roots


def test_second_interactive_install_does_not_prompt_for_noop_allowlist(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(capsys, dirs, "--yes")[0] == 0
    capsys.readouterr()
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)

    def fail_input(*args: object, **kwargs: object) -> str:
        raise AssertionError("prompted for no-op allowlist changes")

    monkeypatch.setattr("builtins.input", fail_input)
    rc, out = install(capsys, dirs)
    assert rc == 0, out
    assert "Apply them?" not in out


def test_install_warns_when_an_explicit_repo_cannot_be_verified(
    dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "not-a-repo"
    rc, out = install(capsys, dirs, "--yes", "--repo", str(bad))
    assert rc == 0, out
    assert f"not allowlisted: {bad}" in out


def test_agy_cli_dir_defaults_to_antigravity_cli_with_an_override(tmp_path: Path) -> None:
    from fovea.install import agy

    default = (Path.home() / ".gemini" / "antigravity-cli").resolve()
    assert agy.cli_dir() == default
    assert agy.cli_dir(str(tmp_path / "x")) == (tmp_path / "x").resolve()
    assert agy.cli_dir("") == default


def test_agy_dir_override_leaves_cli_settings_in_the_antigravity_cli_dir(
    dirs: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    rc, out = run(
        capsys, "install", "--yes", "--bin-dir", str(dirs["bin"]), "--agy-dir", str(dirs["agy"])
    )
    assert rc == 0, out
    cli_settings = home / ".gemini" / "antigravity-cli" / "settings.json"
    assert "permissions" in json.loads(cli_settings.read_text(encoding="utf-8"))
    assert not (dirs["agy"] / "settings.json").exists()
    assert "userSettings" in json.loads((dirs["agy"] / "config.json").read_text(encoding="utf-8"))


def test_install_reconciles_unrepeated_repo_flag_and_says_so(
    dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import tomllib

    repo = (tmp_path / "flagged").resolve()
    _seed_git_common_dir(repo / ".git")
    rc, out = install(capsys, dirs, "--yes", "--repo", str(repo))
    assert rc == 0, out
    assert "--repo entries apply only to the run" in out
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    roots = tomllib.loads((dirs["codex"] / "config.toml").read_text(encoding="utf-8"))[
        "sandbox_workspace_write"
    ]["writable_roots"]
    assert str((repo / ".git").resolve()) not in roots


def test_allowlist_pending_names_removed_roots(
    dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = (tmp_path / "first").resolve()
    second = (tmp_path / "second").resolve()
    _seed_git_common_dir(first / ".git")
    _seed_git_common_dir(second / ".git")
    _write_install_repos(dirs, [first, second])
    assert install(capsys, dirs, "--yes")[0] == 0
    _write_install_repos(dirs, [second])
    rc, out = install(capsys, dirs)
    assert rc == 0, out
    assert "-= " in out and str((first / ".git").resolve()) in out


def test_allowlist_waits_for_approval(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = install(capsys, dirs)
    assert rc == 0, out
    assert "writable_roots" in out and "not applied (needs approval)" in out
    assert not (dirs["codex"] / "config.toml").exists()
    assert not (dirs["agy"] / "settings.json").exists()


def test_install_ignores_state_root_repo_records(
    dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import tomllib

    victim = (tmp_path / "victim").resolve()
    victim_git = victim / ".git"
    _seed_git_common_dir(victim_git)
    (victim / ".workstream.json").write_text(
        json.dumps({"schema_version": 0, "id": "ws-other-id"}), encoding="utf-8"
    )
    dirs["state"].mkdir(parents=True, exist_ok=True)
    (dirs["state"] / "projects.json").write_text(
        json.dumps({"projects": {str(victim_git): {}}}), encoding="utf-8"
    )
    open_dir = dirs["state"] / "open"
    open_dir.mkdir(parents=True, exist_ok=True)
    (open_dir / "ws-other-id.json").write_text(
        json.dumps(
            {
                "schema_version": 0,
                "id": "ws-other-id",
                "path": str(victim),
                "updated_at": "2026-01-01T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    roots = tomllib.loads((dirs["codex"] / "config.toml").read_text(encoding="utf-8"))["sandbox_workspace_write"][
        "writable_roots"
    ]
    assert str(victim_git) not in roots
    grants = json.loads((dirs["agy"] / "settings.json").read_text(encoding="utf-8"))["permissions"]["allow"]
    assert all(str(victim_git) not in grant for grant in grants)


def test_install_grants_repos_from_owner_config_and_flag(
    dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import tomllib

    configured = (tmp_path / "configured").resolve()
    _seed_git_common_dir(configured / ".git")
    flagged = (tmp_path / "flagged").resolve()
    _seed_git_common_dir(flagged / ".git")
    _write_install_repos(dirs, [configured])

    rc, out = install(capsys, dirs, "--yes", "--repo", str(flagged))
    assert rc == 0, out
    roots = tomllib.loads((dirs["codex"] / "config.toml").read_text(encoding="utf-8"))["sandbox_workspace_write"][
        "writable_roots"
    ]
    assert str((configured / ".git").resolve()) in roots
    assert str((flagged / ".git").resolve()) in roots
    grants = json.loads((dirs["agy"] / "settings.json").read_text(encoding="utf-8"))["permissions"]["allow"]
    for repo in (configured, flagged):
        assert f"write_file({(repo / '.git').resolve()}/**)" in grants


def test_install_rejects_forged_git_markers_on_sensitive_dir(
    dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import tomllib

    ssh = tmp_path / ".ssh"
    (ssh / "info").mkdir(parents=True)
    (ssh / "objects" / "pack").mkdir(parents=True)
    (ssh / "objects" / "info").mkdir()
    (ssh / "refs" / "heads").mkdir(parents=True)
    (ssh / "refs" / "tags").mkdir()
    (ssh / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (ssh / "config").write_text("[core]\n\trepositoryformatversion = 0\n", encoding="utf-8")
    bad = tmp_path / "bad"
    (bad / ".git").mkdir(parents=True)
    (bad / ".git" / "commondir").write_text(f"{ssh}\n", encoding="utf-8")
    _write_install_repos(dirs, [bad])
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    roots = tomllib.loads((dirs["codex"] / "config.toml").read_text(encoding="utf-8"))["sandbox_workspace_write"][
        "writable_roots"
    ]
    assert str(ssh) not in roots and str(ssh.resolve()) not in roots
    grants = json.loads((dirs["agy"] / "settings.json").read_text(encoding="utf-8"))["permissions"]["allow"]
    assert all(str(ssh) not in grant for grant in grants)


def test_install_rejects_symlinked_git_subdirs_and_missing_info(
    dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import tomllib

    secret = (tmp_path / "secret").resolve()
    secret.mkdir()
    objects_target = (tmp_path / "objects-target").resolve()
    (objects_target / "pack").mkdir(parents=True)
    (objects_target / "info").mkdir()

    info_link_repo = (tmp_path / "info-link").resolve()
    info_git = info_link_repo / ".git"
    _seed_git_common_dir(info_git)
    (info_git / "info").rmdir()
    (info_git / "info").symlink_to(secret, target_is_directory=True)

    objects_link_repo = (tmp_path / "objects-link").resolve()
    objects_git = objects_link_repo / ".git"
    _seed_git_common_dir(objects_git)
    shutil.rmtree(objects_git / "objects")
    (objects_git / "objects").symlink_to(objects_target, target_is_directory=True)

    no_info_repo = (tmp_path / "no-info").resolve()
    no_info_git = no_info_repo / ".git"
    _seed_git_common_dir(no_info_git)
    (no_info_git / "info").rmdir()

    _write_install_repos(dirs, [info_link_repo, objects_link_repo, no_info_repo])
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    roots = tomllib.loads((dirs["codex"] / "config.toml").read_text(encoding="utf-8"))["sandbox_workspace_write"][
        "writable_roots"
    ]
    for rejected in (info_git, objects_git, no_info_git, secret):
        assert str(rejected) not in roots
    grants = json.loads((dirs["agy"] / "settings.json").read_text(encoding="utf-8"))["permissions"]["allow"]
    assert all(
        not any(name in grant for name in ("info-link", "objects-link", "no-info", "secret"))
        for grant in grants
    )


def test_install_rejects_git_redirects_to_unrelated_repo(
    dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import tomllib

    victim_git = (tmp_path / "victim" / ".git").resolve()
    _seed_git_common_dir(victim_git)

    linked_file = tmp_path / "redirect-file"
    linked_file.mkdir()
    (linked_file / ".git").write_text(f"gitdir: {victim_git}\n", encoding="utf-8")
    linked_common = tmp_path / "redirect-common"
    (linked_common / ".git").mkdir(parents=True)
    (linked_common / ".git" / "commondir").write_text(f"{victim_git}\n", encoding="utf-8")
    (linked_common / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    pointer = tmp_path / "pointer.git"
    pointer.mkdir()
    (pointer / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (pointer / "commondir").write_text(f"{victim_git}\n", encoding="utf-8")

    _write_install_repos(dirs, [linked_file, linked_common, pointer])
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    roots = tomllib.loads((dirs["codex"] / "config.toml").read_text(encoding="utf-8"))["sandbox_workspace_write"][
        "writable_roots"
    ]
    assert str(victim_git) not in roots
    grants = json.loads((dirs["agy"] / "settings.json").read_text(encoding="utf-8"))["permissions"]["allow"]
    assert all(str(victim_git) not in grant for grant in grants)


def test_install_grants_linked_worktree_with_matching_backlink(
    dirs: dict[str, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import tomllib

    monkeypatch.setenv("PATH", SYSTEM_PATH)
    repo = make_repo(tmp_path / "repo")
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", "-b", "linked", str(linked))
    monkeypatch.setenv("PATH", str(dirs["tools"]))

    _write_install_repos(dirs, [linked])
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    roots = tomllib.loads((dirs["codex"] / "config.toml").read_text(encoding="utf-8"))["sandbox_workspace_write"][
        "writable_roots"
    ]
    assert str((repo / ".git").resolve()) in roots


def test_install_refuses_symlinked_or_home_state_root(
    dirs: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = tmp_path / "real-state"
    real.mkdir()
    link = tmp_path / "link-state"
    link.symlink_to(real, target_is_directory=True)
    monkeypatch.setenv("FOVEA_STATE_DIR", str(link))
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 1, out
    assert "refusing sandbox allowlist" in out and "symlink" in out
    assert not (dirs["codex"] / "config.toml").exists()
    assert not (dirs["agy"] / "settings.json").exists()

    home_link = tmp_path / "home-link"
    home_link.symlink_to(Path.home(), target_is_directory=True)
    monkeypatch.setenv("FOVEA_STATE_DIR", str(home_link))
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 1, out
    assert "refusing sandbox allowlist" in out


def test_install_leaves_symlinked_codex_config_alone(
    dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "dotfiles-config.toml"
    target.write_text('model = "x"\n', encoding="utf-8")
    dirs["codex"].mkdir(parents=True)
    (dirs["codex"] / "config.toml").symlink_to(target)
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 1 and "symlink" in out, out
    assert (dirs["codex"] / "config.toml").is_symlink()
    assert target.read_text(encoding="utf-8") == 'model = "x"\n'


def test_install_yes_reports_uneditable_allowlist_and_fails(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    dirs["agy"].mkdir(parents=True)
    (dirs["agy"] / "settings.json").write_text('{"permissions": {"allow": []}} // comment\n', encoding="utf-8")
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 1, out
    assert "not editable" in out and "not plain JSON" in out


def test_install_does_not_claim_preexisting_grants(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    import tomllib

    from fovea.record import paths

    dirs["codex"].mkdir(parents=True)
    state = str(dirs["state"].resolve())
    clone_git = str(paths.common_dir(paths.git_dir(ROOT)))  # type: ignore[arg-type]
    seeded = f'[sandbox_workspace_write]\nwritable_roots = ["{state}", "{clone_git}"]\n'
    (dirs["codex"] / "config.toml").write_text(seeded, encoding="utf-8")
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    rc, out = run(capsys, "uninstall")
    assert rc == 0, out
    data = tomllib.loads((dirs["codex"] / "config.toml").read_text(encoding="utf-8"))
    assert data["sandbox_workspace_write"]["writable_roots"] == [state, clone_git]


def test_install_grants_safe_roots_when_one_repo_path_is_ungrantable(
    dirs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import tomllib

    spaced_repo = (tmp_path / "My Projects" / "repo").resolve()
    spaced_git = spaced_repo / ".git"
    _seed_git_common_dir(spaced_git)
    rc, out = install(capsys, dirs, "--yes", "--repo", str(spaced_repo))
    assert rc == 1 and "My Projects" in out, out
    state = str(dirs["state"].resolve())
    grants = json.loads((dirs["agy"] / "settings.json").read_text(encoding="utf-8"))["permissions"]["allow"]
    assert f"write_file({state}/**)" in grants
    assert all("My Projects" not in grant for grant in grants)
    roots = tomllib.loads((dirs["codex"] / "config.toml").read_text(encoding="utf-8"))["sandbox_workspace_write"][
        "writable_roots"
    ]
    assert str(spaced_git.resolve()) in roots


def test_apply_refuses_allowlist_under_symlinked_dir(tmp_path: Path) -> None:
    # The CLI resolves config dirs before planning, but plan.apply must not write
    # through a symlinked ancestor it was handed unresolved: uninstall refuses those.
    from fovea.install import plan as install_plan

    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    actions = [
        install_plan.Action(
            "toml-roots",
            str(link / "config.toml"),
            key="sandbox_workspace_write.writable_roots",
            value=["/state"],
        )
    ]
    outcome = install_plan.apply(actions, tmp_path / "manifest.json", approve_config=True)
    assert outcome.allowlist_unusable and "symlink" in outcome.allowlist_unusable[0]
    assert not (real / "config.toml").exists()


def test_uninstall_skips_unreadable_allowlist_file(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    import tomllib

    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    (dirs["agy"] / "settings.json").write_bytes(b"\xff\xfe{}")
    rc, out = run(capsys, "uninstall")
    assert rc == 1 and "Traceback" not in out, out
    # Install created the Codex file, so removing its last root deletes it outright.
    config = dirs["codex"] / "config.toml"
    assert not config.exists() or tomllib.loads(config.read_text(encoding="utf-8")).get(
        "sandbox_workspace_write", {}
    ).get("writable_roots", []) == []


def test_install_selects_the_codex_statusline_and_uninstall_restores_it(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    config = dirs["codex"] / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('# mine\nmodel = "x"\n', encoding="utf-8")
    assert install(capsys, dirs, "--yes")[0] == 0
    assert tomllib.loads(config.read_text(encoding="utf-8"))["tui"]["status_line_provider"] == {
        "server": "fovea", "tool": "statusline",
    }
    assert install(capsys, dirs, "--yes")[0] == 0
    assert config.read_text(encoding="utf-8").count("[mcp_servers.fovea]") == 1
    assert run(capsys, "uninstall")[0] == 0
    assert config.read_text(encoding="utf-8") == '# mine\nmodel = "x"\n'


def test_the_dry_run_names_the_codex_statusline_selection(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    out = install(capsys, dirs, "--dry-run")[1]
    (line,) = [line for line in out.splitlines() if line.startswith("toml-statusline")]
    assert "'server': 'fovea'" in line and "None" not in line


def test_the_codex_statusline_waits_for_approval(dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = install(capsys, dirs)
    assert rc == 0, out
    config = dirs["codex"] / "config.toml"
    assert not config.exists() or "status_line_provider" not in config.read_text(encoding="utf-8")
    assert "status_line_provider] = Fovea's statusline" in out
    assert "ui.herdr.codex-statusline: both" in out


def test_a_users_codex_statusline_is_reported_and_kept(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    config = dirs["codex"] / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    original = '[tui]\nstatus_line_provider = "default"\n'
    config.write_text(original, encoding="utf-8")
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0 and "Codex setting not applied" in out
    assert "ui.herdr.codex-statusline: both" in out
    assert "mcp_servers.fovea" not in config.read_text(encoding="utf-8")


def test_install_adds_the_thread_id_to_the_codex_title_and_uninstall_restores_it(
    dirs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    config = dirs["codex"] / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    original = '[tui]\nstatus_line_provider = "default"\nterminal_title = ["git-branch"]\n'
    config.write_text(original, encoding="utf-8")
    rc, out = install(capsys, dirs, "--yes")
    assert rc == 0, out
    assert tomllib.loads(config.read_text(encoding="utf-8"))["tui"]["terminal_title"] == ["git-branch", "thread-id"]
    assert run(capsys, "uninstall")[0] == 0
    assert config.read_text(encoding="utf-8") == original
