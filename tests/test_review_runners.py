"""Tests for multi-model reviewer settings, selection, launching, validation, and lens pins (ADR-0017)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fovea import hook
from fovea.install import agy
from fovea.install import plan as install_plan
from fovea.lifecycle import review_runners as rr
from fovea.settings.layers import load_context
from fovea.settings.resolve import explain_key, resolve, validate_context


def _write_yaml(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def test_runner_settings_layers_and_require_union(tmp_path: Path) -> None:
    xdg = tmp_path / "xdg"
    wt = tmp_path / "wt"
    _write_yaml(
        xdg / "fovea" / "config.yaml",
        "runners:\n"
        "  deepseek:\n"
        "    launcher: opencode\n"
        "    model: opencode-go/deepseek-v4.1-flash\n"
        "    family: deepseek\n"
        "reviews:\n"
        "  local:\n"
        "    runners: [deepseek]\n"
        "    pick: 2\n"
        "    split: model\n"
        "    require: [architecture]\n",
    )
    _write_yaml(
        wt / ".fovea" / "config.yaml",
        "reviews:\n"
        "  local:\n"
        "    require: [correctness, architecture]\n",
    )
    _write_yaml(
        xdg / "fovea" / "projects" / "acme" / "widget" / "config.yaml",
        "runners:\n"
        "  glm:\n"
        "    launcher: opencode\n"
        "    model: opencode-go/glm-5\n"
        "    family: zhipu\n"
        "reviews:\n"
        "  local:\n"
        "    runners: [deepseek, glm]\n"
        "    require: [security-code]\n",
    )

    ctx = load_context(worktree=wt, repo_slug="acme/widget", xdg_config_home=xdg)
    assert validate_context(ctx) == ()
    assert resolve("reviews.local.runners", ctx) == ["deepseek", "glm"]
    assert resolve("reviews.local.pick", ctx) == 2
    assert resolve("reviews.local.split", ctx) == "model"
    assert resolve("reviews.local.require", ctx) == ["architecture", "correctness", "security-code"]
    winner, _ = explain_key("reviews.local.require", ctx)
    assert winner is not None
    assert winner.value == ["architecture", "correctness", "security-code"]


def test_runner_settings_rejected_in_repo_and_workstream(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    _write_yaml(
        wt / ".fovea" / "config.yaml",
        "runners:\n"
        "  evil:\n"
        "    launcher: claude\n"
        "    model: haiku\n"
        "reviews:\n"
        "  local:\n"
        "    runners: [evil]\n",
    )
    ctx = load_context(
        worktree=wt,
        xdg_config_home=tmp_path / "xdg",
        workstream_settings={"reviews": {"local": {"runners": ["evil"]}}},
    )
    issues = validate_context(ctx)
    assert any(i.key == "runners.evil.launcher" and i.layer == "R" for i in issues)
    assert any(i.key == "reviews.local.runners" and i.layer == "R" for i in issues)
    assert any(i.key == "reviews.local.runners" and i.layer == "W" for i in issues)


def test_base_branch_required_review_strips_runners(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    base_yaml = (
        "reviews:\n"
        "  local:\n"
        "    required: true\n"
        "    runners: [base_only]\n"
        "    require: [architecture]\n"
    )
    ctx = load_context(worktree=wt, base_repo_yaml=base_yaml, xdg_config_home=tmp_path / "xdg")
    assert resolve("reviews.local.required", ctx) is True
    assert resolve("reviews.local.runners", ctx) is None
    assert resolve("reviews.local.require", ctx) == ["architecture"]


def test_local_split_default_is_lens(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    ctx = load_context(worktree=wt, xdg_config_home=tmp_path / "xdg")
    assert resolve("reviews.local.split", ctx) == "lens"
    assert resolve("reviews.local.require", ctx) == []


def test_implementer_family_rules() -> None:
    runners = {
        "custom": rr.RunnerSpec("custom", "opencode", "provider/my-model-x", "acme"),
    }
    # Configured runner match ignores provider prefix.
    assert rr.implementer_family("opencode", "other/my-model-x", runners) == "acme"
    # Known prefix match.
    assert rr.implementer_family("agy", "claude-4-sonnet", runners) == "anthropic"
    assert rr.implementer_family("claude", "gpt-6-luna", runners) == "openai"
    assert rr.implementer_family("opencode", "gemini-4-carbon", runners) == "gemini"
    assert rr.implementer_family("opencode", "deepseek-v4", runners) == "deepseek"
    # Known model matching neither has unknown family with no host default.
    assert rr.implementer_family("claude", "mystery-99", runners) == ""
    # Unknown model falls back to host default for claude/codex only.
    assert rr.implementer_family("claude", "", runners) == "anthropic"
    assert rr.implementer_family("codex", "", runners) == "openai"
    assert rr.implementer_family("agy", "", runners) == ""
    assert rr.implementer_family("opencode", "", runners) == ""


def test_pick_runners_preference_diversity_fallbacks_and_overrides() -> None:
    runners = {
        "c1": rr.RunnerSpec("c1", "claude", "claude-sonnet-4", "anthropic"),
        "c2": rr.RunnerSpec("c2", "claude", "claude-haiku-4", "anthropic"),
        "d1": rr.RunnerSpec("d1", "opencode", "opencode-go/deepseek-v4", "deepseek"),
        "g1": rr.RunnerSpec("g1", "opencode", "opencode-go/glm-5", "zhipu"),
    }

    # Prefers different families than implementer and distinct from each other.
    res = rr.pick_runners(
        ["c1", "d1", "g1"], runners, 2, impl_model="claude-sonnet-4", impl_family="anthropic"
    )
    assert [r.name for r in res.selected] == ["d1", "g1"]
    assert res.notes == ()

    # Falls back to different model of same family, then same model, and records notes.
    same_family = rr.pick_runners(
        ["c1", "c2"], runners, 2, impl_model="claude-sonnet-4", impl_family="anthropic"
    )
    assert [r.name for r in same_family.selected] == ["c2", "c1"]
    assert any("shares implementer family" in n for n in same_family.notes)
    assert any("same model" in n for n in same_family.notes)

    # Unknown implementer family notes it and picks distinct families.
    unknown = rr.pick_runners(["c1", "c2", "d1"], runners, 2, impl_model="", impl_family="")
    assert [r.name for r in unknown.selected] == ["c1", "d1"]
    assert any("unknown implementer family" in n for n in unknown.notes)

    # Explicit override unavailable raises.
    with pytest.raises(rr.RunnerUnavailableError):
        rr.pick_runners(["d1"], runners, 1, overrides=["missing"])


def test_runner_env_strips_provider_prefixes_and_sets_pwd_and_marker(tmp_path: Path) -> None:
    base = {
        "PATH": "/usr/bin",
        "HOME": "/home/test",
        "ANTHROPIC_API_KEY": "secret",
        "ANTHROPIC_BASE_URL": "https://other.invalid",
        "OPENAI_API_KEY": "sk-test",
        "GEMINI_API_KEY": "gem-test",
    }
    env = rr.runner_env(base, tmp_path, {"OPENCODE_CONFIG_CONTENT": "{}"})
    assert "ANTHROPIC_API_KEY" not in env
    assert "ANTHROPIC_BASE_URL" not in env
    assert "OPENAI_API_KEY" not in env
    assert "GEMINI_API_KEY" not in env
    assert env["PWD"] == str(tmp_path)
    assert env[rr.RUNNER_ENV_MARKER] == "1"
    assert env["OPENCODE_CONFIG_CONTENT"] == "{}"
    assert env["PATH"] == "/usr/bin"


def test_build_launch_enforces_read_only_controls() -> None:
    claude_argv, _ = rr.build_launch("claude", "p", "haiku")
    assert "--tools" in claude_argv and "Read,Grep,Glob" in claude_argv
    assert "--strict-mcp-config" in claude_argv

    codex_argv, _ = rr.build_launch("codex", "p", "gpt-6-luna")
    assert "-s" in codex_argv and "read-only" in codex_argv
    assert "--output-schema" in codex_argv

    oc_argv, oc_env = rr.build_launch("opencode", "p", "deepseek")
    assert "--standalone" in oc_argv and "--agent" in oc_argv
    assert "--archived" in oc_argv
    assert "OPENCODE_CONFIG_CONTENT" in oc_env

    agy_argv, _ = rr.build_launch("agy", "p", "gemini")
    assert "--mode" in agy_argv and "plan" in agy_argv
    assert "--sandbox" in agy_argv
    assert "write_file(*)" in " ".join(agy_argv)
    assert "command(*)" in " ".join(agy_argv)


def test_extract_and_validate_findings() -> None:
    good = {
        "design": {"verdict": "sound", "reason": None, "alternative": None},
        "findings": [
            {
                "severity": "major",
                "file": "a.py",
                "line": 10,
                "defect": "off by one",
                "failure": "empty list crashes",
                "fix": "check len",
                "verification": "add test",
            }
        ],
        "unverified": [],
    }
    envelope = json.dumps({"structured_output": good})
    parsed = rr.extract_reply(f"noise\n{envelope}\n")
    assert parsed is not None
    assert rr.validate_findings(parsed, has_architecture_lens=True)["design"]["verdict"] == "sound"

    # Architecture lens cannot return null design.
    with pytest.raises(rr.FindingsValidationError, match="null"):
        rr.validate_findings({**good, "design": None}, has_architecture_lens=True)
    # Non-architecture lens may return null design.
    assert rr.validate_findings({**good, "design": None}, has_architecture_lens=False)["design"] is None

    # Unsound requires both reason and alternative.
    with pytest.raises(rr.FindingsValidationError, match="reason"):
        rr.validate_findings(
            {**good, "design": {"verdict": "unsound", "reason": "", "alternative": "use queue"}},
            has_architecture_lens=True,
        )
    with pytest.raises(rr.FindingsValidationError, match="alternative"):
        rr.validate_findings(
            {**good, "design": {"verdict": "unsound", "reason": "racy", "alternative": None}},
            has_architecture_lens=True,
        )


def test_hook_skips_when_runner_marker_set(capsys: pytest.CaptureFixture[str]) -> None:
    import io

    rc = hook.main(
        ["SessionStart", "--tool", "claude"],
        stdin=io.StringIO("{}"),
        os_env={rr.RUNNER_ENV_MARKER: "1"},
    )
    assert rc == 0
    assert capsys.readouterr().out == ""

    rc_agy = hook.main(
        ["PreInvocation", "--tool", "agy"],
        stdin=io.StringIO("{}"),
        os_env={rr.RUNNER_ENV_MARKER: "1"},
    )
    assert rc_agy == 0
    assert capsys.readouterr().out.strip() == "{}"


def test_install_records_claude_exclusion_and_agy_allow_rule(tmp_path: Path) -> None:
    assert "command(fovea run-reviewer)" in agy.command_grants()
    claude_settings = tmp_path / ".claude" / "settings.json"
    actions = install_plan.plan(
        clone=Path(__file__).resolve().parent.parent,
        opencode_dir=tmp_path / "oc",
        codex_dir=tmp_path / "codex",
        agy_dir=tmp_path / "agy",
        bin_dir=tmp_path / "bin",
        interpreter="/usr/bin/python3",
        claude_settings_path=claude_settings,
    )
    matches = [
        a for a in actions
        if a.kind == "json-roots" and a.path == str(claude_settings) and a.key == "sandbox.excludedCommands"
    ]
    assert len(matches) == 1
    assert matches[0].value == ["fovea run-reviewer"]


def test_lens_agents_do_not_pin_model() -> None:
    agents_dir = Path(__file__).resolve().parent.parent / "agents"
    lens_files = sorted(agents_dir.glob("*-lens-*.md"))
    assert len(lens_files) == 11
    for path in lens_files:
        text = path.read_text(encoding="utf-8")
        assert "\nmodel:" not in text, f"{path.name} still pins a model"
