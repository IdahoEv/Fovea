"""Tests for five-layer settings resolution, validation, provenance, and required checks (ADR-0006)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fovea import cli
from fovea.settings.layers import load_context
from fovea.settings.resolve import (
    explain_checks,
    explain_key,
    resolve,
    resolve_launcher,
    validate_context,
)


def test_five_layer_precedence_and_telemetry_pool(tmp_path: Path) -> None:
    xdg = tmp_path / "xdg"
    u_dir = xdg / "fovea"
    u_dir.mkdir(parents=True)
    (u_dir / "config.yaml").write_text(
        "telemetry:\n"
        "  pool: work\n"
        "reviews:\n"
        "  local:\n"
        "    pick: 2\n"
        "pr:\n"
        "  risk:\n"
        "    high:\n"
        "      - 'user/*'\n",
        encoding="utf-8",
    )

    wt = tmp_path / "wt"
    (wt / ".fovea").mkdir(parents=True)
    (wt / ".fovea" / "config.yaml").write_text(
        "reviews:\n"
        "  local:\n"
        "    pick: 4\n"
        "    required: true\n"
        "pr:\n"
        "  risk:\n"
        "    high:\n"
        "      - 'repo/*'\n",
        encoding="utf-8",
    )

    p_dir = u_dir / "projects" / "acme" / "widget"
    p_dir.mkdir(parents=True)
    (p_dir / "config.yaml").write_text(
        "telemetry:\n"
        "  pool: client-acme\n"
        "reviews:\n"
        "  local:\n"
        "    pick: 3\n",
        encoding="utf-8",
    )

    ws_settings = {"reviews": {"local": {"pick": 1}}}

    ctx = load_context(
        worktree=wt,
        repo_slug="acme/widget",
        workstream_settings=ws_settings,
        workstream_file=str(wt / ".workstream.json"),
        xdg_config_home=xdg,
    )

    assert validate_context(ctx) == ()
    assert resolve("telemetry.pool", ctx) == "client-acme"
    assert resolve("reviews.local.pick", ctx) == 1
    assert resolve("reviews.local.required", ctx) is True
    # Lists replace rather than concatenating
    assert resolve("pr.risk.high", ctx) == ["repo/*"]

    winner, overridden = explain_key("reviews.local.pick", ctx)
    assert winner is not None
    assert winner.value == 1
    assert winner.layer == "W"
    assert [o.layer for o in overridden] == ["P", "R", "U"]
    assert [o.value for o in overridden] == [3, 4, 2]


def test_workflow_unattended_default_and_superseded_keys_warn(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    ctx = load_context(worktree=wt, xdg_config_home=tmp_path / "xdg")

    assert resolve("workflow.unattended", ctx) is False

    user = tmp_path / "xdg" / "fovea" / "config.yaml"
    user.parent.mkdir(parents=True)
    user.write_text(
        "reviews:\n  local:\n    max_rounds: 2\n    confirm_commits: true\n"
        "  github:\n    unattended: true\nworkflow:\n  design_gate: visuals\n",
        encoding="utf-8",
    )
    issues = validate_context(load_context(worktree=wt, xdg_config_home=tmp_path / "xdg"))
    warned = {i.key for i in issues if i.severity == "warning"}
    assert warned == {
        "reviews.local.max_rounds",
        "reviews.local.confirm_commits",
        "reviews.github.unattended",
        "workflow.design_gate",
    }


@pytest.mark.parametrize("layer", ["U", "R", "P", "W"])
def test_workflow_unattended_can_be_overridden_in_every_allowed_layer(
    tmp_path: Path, layer: str
) -> None:
    xdg = tmp_path / "xdg"
    wt = tmp_path / "wt"
    wt.mkdir()
    body = "workflow:\n  unattended: true\n"
    workspace_settings: dict[str, object] | None = None
    if layer == "U":
        path = xdg / "fovea" / "config.yaml"
        path.parent.mkdir(parents=True)
        path.write_text(body, encoding="utf-8")
    elif layer == "R":
        path = wt / ".fovea" / "config.yaml"
        path.parent.mkdir(parents=True)
        path.write_text(body, encoding="utf-8")
    elif layer == "P":
        path = xdg / "fovea" / "projects" / "acme" / "widget" / "config.yaml"
        path.parent.mkdir(parents=True)
        path.write_text(body, encoding="utf-8")
    else:
        workspace_settings = {"workflow": {"unattended": True}}

    ctx = load_context(
        worktree=wt,
        repo_slug="acme/widget",
        xdg_config_home=xdg,
        workstream_settings=workspace_settings,
        workstream_file=str(wt / ".workstream.json"),
    )

    assert validate_context(ctx) == ()
    assert resolve("workflow.unattended", ctx) is True
    winner, _ = explain_key("workflow.unattended", ctx)
    assert winner is not None and winner.layer == layer


def test_workflow_unattended_must_be_boolean(tmp_path: Path) -> None:
    user = tmp_path / "xdg" / "fovea" / "config.yaml"
    user.parent.mkdir(parents=True)
    user.write_text("workflow:\n  unattended: 'yes'\n", encoding="utf-8")
    wt = tmp_path / "wt"
    wt.mkdir()

    ctx = load_context(worktree=wt, xdg_config_home=tmp_path / "xdg")
    issues = [i for i in validate_context(ctx) if i.key == "workflow.unattended"]

    assert issues and issues[0].severity == "error"
    assert "expected boolean" in issues[0].message


def test_install_repos_is_user_layer_only(tmp_path: Path) -> None:
    xdg = tmp_path / "xdg"
    user = xdg / "fovea" / "config.yaml"
    user.parent.mkdir(parents=True)
    user.write_text("install:\n  repos:\n    - /repos/a\n", encoding="utf-8")
    wt = tmp_path / "wt"
    (wt / ".fovea").mkdir(parents=True)
    (wt / ".fovea" / "config.yaml").write_text(
        "install:\n  repos:\n    - /repos/evil\n", encoding="utf-8"
    )

    ctx = load_context(worktree=wt, xdg_config_home=xdg)
    assert resolve("install.repos", ctx) == ["/repos/a"]
    assert any(
        issue.key == "install.repos" and issue.layer == "R" and "not allowed" in issue.message
        for issue in validate_context(ctx)
    )


def test_no_env_overrides_or_legacy_dotfiles_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FOVEA_TELEMETRY_POOL", "injected")
    monkeypatch.setenv("START_TICKET_LAUNCHER", "iterm")
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".start-ticket.conf").write_text("provider=shortcut\n", encoding="utf-8")

    ctx = load_context(worktree=wt, xdg_config_home=tmp_path / "empty_xdg")
    assert resolve("telemetry.pool", ctx) == "personal"
    assert resolve("tracker.provider", ctx) is None


def test_launcher_defaults_to_calling_session_tool(tmp_path: Path) -> None:
    ctx_claude_mac = load_context(
        worktree=tmp_path,
        xdg_config_home=tmp_path / "xdg",
        calling_tool="claude",
        platform="darwin",
    )
    assert resolve("launch.launcher", ctx_claude_mac) == "bg"

    ctx_claude_linux = load_context(
        worktree=tmp_path,
        xdg_config_home=tmp_path / "xdg",
        calling_tool="claude",
        platform="linux",
    )
    assert resolve("launch.launcher", ctx_claude_linux) == "none"

    ctx_opencode = load_context(
        worktree=tmp_path,
        xdg_config_home=tmp_path / "xdg",
        calling_tool="opencode",
        platform="linux",
    )
    assert resolve("launch.launcher", ctx_opencode) == "opencode"
    assert resolve_launcher(ctx_opencode).value == "opencode"

    ctx_unknown_mac = load_context(
        worktree=tmp_path,
        xdg_config_home=tmp_path / "xdg",
        calling_tool="",
        platform="darwin",
    )
    assert resolve("launch.launcher", ctx_unknown_mac) == "none"
    winner, _ = explain_key("launch.launcher", ctx_unknown_mac)
    assert winner is not None
    assert "calling session tool" in winner.file

    u_dir = tmp_path / "xdg_set" / "fovea"
    u_dir.mkdir(parents=True)
    (u_dir / "config.yaml").write_text("launch:\n  launcher: none\n", encoding="utf-8")
    ctx_explicit = load_context(
        worktree=tmp_path,
        xdg_config_home=tmp_path / "xdg_set",
        calling_tool="claude",
        platform="darwin",
    )
    assert resolve("launch.launcher", ctx_explicit) == "none"


def test_base_branch_rule_protects_required_reviews_and_conditions(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    (wt / ".fovea").mkdir(parents=True)
    # Worktree R tries to weaken reviews.audit.required, remove merge.conditions.checks.required,
    # and add a colliding review with the same (source, reviewer)
    (wt / ".fovea" / "config.yaml").write_text(
        "reviews:\n"
        "  audit:\n"
        "    source: local\n"
        "    reviewer: security-audit\n"
        "    required: false\n"
        "    pick: 1\n"
        "  fake_audit:\n"
        "    source: local\n"
        "    reviewer: security-audit\n"
        "    required: false\n"
        "merge:\n"
        "  conditions:\n"
        "    checks:\n"
        "      required: false\n",
        encoding="utf-8",
    )

    base_yaml = (
        "reviews:\n"
        "  audit:\n"
        "    source: local\n"
        "    reviewer: security-audit\n"
        "    required: true\n"
        "    pick: 3\n"
        "merge:\n"
        "  conditions:\n"
        "    checks:\n"
        "      required: true\n"
    )

    ctx = load_context(
        worktree=wt,
        base_repo_yaml=base_yaml,
        base_repo_file=".fovea/config.yaml",
        xdg_config_home=tmp_path / "xdg",
        flags={"reviews": {"audit": {"required": False}}},
    )

    # Whole entry comes from base branch, and command flag cannot turn off a required check
    assert resolve("reviews.audit.required", ctx) is True
    assert resolve("reviews.audit.pick", ctx) == 3
    assert resolve("merge.conditions.checks.required", ctx) is True
    assert resolve("reviews.fake_audit.required", ctx) is None

    winner, _ = explain_key("reviews.audit.required", ctx)
    assert winner is not None
    assert winner.layer == "R (base branch)"
    assert winner.line == 5

    # P or W can waive a base-branch required check
    ctx_waived = load_context(
        worktree=wt,
        base_repo_yaml=base_yaml,
        base_repo_file=".fovea/config.yaml",
        workstream_settings={"reviews": {"audit": {"required": False}}},
        workstream_file=".workstream.json",
        xdg_config_home=tmp_path / "xdg",
    )
    assert resolve("reviews.audit.required", ctx_waived) is False
    checks = explain_checks(ctx_waived)
    audit_chk = next(c for c in checks if c.check_key == "reviews.audit.required")
    assert audit_chk.required is False
    assert audit_chk.base_branch_enforced is True
    assert audit_chk.waived_by_layer == "W"


def test_weakened_check_warning_and_project_dismissal(tmp_path: Path) -> None:
    xdg = tmp_path / "xdg"
    u_dir = xdg / "fovea"
    u_dir.mkdir(parents=True)
    (u_dir / "config.yaml").write_text(
        "reviews:\n"
        "  local:\n"
        "    required: true\n",
        encoding="utf-8",
    )

    wt = tmp_path / "wt"
    (wt / ".fovea").mkdir(parents=True)
    (wt / ".fovea" / "config.yaml").write_text(
        "reviews:\n"
        "  local:\n"
        "    required: false\n",
        encoding="utf-8",
    )

    ctx = load_context(worktree=wt, repo_slug="acme/widget", xdg_config_home=xdg)
    issues = validate_context(ctx)
    warnings = [i for i in issues if i.severity == "warning"]
    assert len(warnings) == 1
    assert warnings[0].key == "reviews.local.required"
    assert warnings[0].line == 3
    assert "weakens user check" in warnings[0].message

    # Dismiss in personal project layer P
    p_dir = u_dir / "projects" / "acme" / "widget"
    p_dir.mkdir(parents=True)
    (p_dir / "config.yaml").write_text(
        "warnings:\n"
        "  dismissed_checks:\n"
        "    - setting: reviews.local.required\n"
        "      user: true\n"
        "      repo: false\n",
        encoding="utf-8",
    )
    ctx_dismissed = load_context(worktree=wt, repo_slug="acme/widget", xdg_config_home=xdg)
    assert validate_context(ctx_dismissed) == ()


def test_validation_errors_with_file_and_line_numbers(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    (wt / ".fovea").mkdir(parents=True)
    (wt / ".fovea" / "config.yaml").write_text(
        "launch:\n"
        "  launcher: bg\n"
        "telemetry:\n"
        "  pool: work\n"
        "prompts:\n"
        "  start:\n"
        "    enabled: false\n"
        "aliases:\n"
        "  go: start\n"
        "provider: shortcut\n"
        "pick:\n"
        "  max_chains: 0\n"
        "reviews:\n"
        "  local:\n"
        "    required: true\n"
        "    enabled: false\n"
        "  dup_local:\n"
        "    source: local\n"
        "unknown_top_key: 42\n",
        encoding="utf-8",
    )

    ctx = load_context(worktree=wt, xdg_config_home=tmp_path / "xdg")
    issues = validate_context(ctx)
    by_key = {i.key: i for i in issues}

    # Disallowed layer R
    assert by_key["launch.launcher"].severity == "error"
    assert by_key["launch.launcher"].line == 2
    assert "not allowed in layer R" in by_key["launch.launcher"].message

    assert by_key["telemetry.pool"].severity == "error"
    assert by_key["telemetry.pool"].line == 4

    # Deferred #later key
    assert by_key["prompts.start.enabled"].severity == "error"
    assert by_key["prompts.start.enabled"].line == 7
    assert "deferred" in by_key["prompts.start.enabled"].message

    # Removed key -> warning
    assert by_key["aliases.go"].severity == "warning"
    assert "removed in v0" in by_key["aliases.go"].message

    # Renamed key -> error naming replacement
    assert by_key["provider"].severity == "error"
    assert by_key["provider"].line == 10
    assert "use tracker.provider" in by_key["provider"].message

    # Wrong value type/range
    assert by_key["pick.max_chains"].severity == "error"
    assert by_key["pick.max_chains"].line == 12

    # required: true with enabled: false
    assert by_key["reviews.local"].severity == "error"
    assert "required: true with enabled: false" in by_key["reviews.local"].message

    # duplicate unnamed local review
    assert by_key["reviews.dup_local"].severity == "error"
    assert "duplicate review" in by_key["reviews.dup_local"].message

    # unknown key
    assert by_key["unknown_top_key"].severity == "error"
    assert by_key["unknown_top_key"].line == 19


def test_cli_config_validate_and_explain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    wt = tmp_path / "wt"
    (wt / ".fovea").mkdir(parents=True)
    base_cfg = tmp_path / "base-config.yaml"
    base_cfg.write_text(
        "reviews:\n"
        "  audit:\n"
        "    source: local\n"
        "    reviewer: security-audit\n"
        "    required: true\n",
        encoding="utf-8",
    )
    (wt / ".fovea" / "config.yaml").write_text(
        "workflow:\n"
        "  attempt_limit: 5\n"
        "cycles:\n"
        "  default:\n"
        "    - plan\n"
        "    - build\n"
        "    - review: audit\n"
        "    - open-pr\n",
        encoding="utf-8",
    )

    rc = cli.main(["config", "validate", "--dir", str(wt), "--base-config", str(base_cfg)])
    assert rc == 0
    assert "OK" in capsys.readouterr().out

    rc = cli.main(
        [
            "config",
            "explain",
            "reviews.audit.required",
            "--dir",
            str(wt),
            "--base-config",
            str(base_cfg),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "true" in out
    assert "(base branch)" in out

    rc = cli.main(
        [
            "config",
            "explain",
            "--checks",
            "--dir",
            str(wt),
            "--base-config",
            str(base_cfg),
            "--json",
        ]
    )
    assert rc == 0
    checks_json = json.loads(capsys.readouterr().out)
    assert len(checks_json) == 1
    assert checks_json[0]["check_key"] == "reviews.audit.required"
    assert checks_json[0]["base_branch_enforced"] is True


def _git(cwd: Path, *args: str) -> None:
    import subprocess

    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def test_cli_reads_base_branch_config_and_project_layer_from_git(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    p_dir = xdg / "fovea" / "projects" / "acme" / "widget"
    p_dir.mkdir(parents=True)
    (p_dir / "config.yaml").write_text("workflow:\n  attempt_limit: 7\n", encoding="utf-8")

    repo = tmp_path / "repo"
    (repo / ".fovea").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    _git(repo, "remote", "add", "origin", "git@github.com:acme/widget.git")
    (repo / ".fovea" / "config.yaml").write_text(
        "merge:\n  conditions:\n    checks:\n      required: true\n", encoding="utf-8"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / ".fovea" / "config.yaml").write_text("{}\n", encoding="utf-8")

    rc = cli.main(["config", "explain", "--checks", "--dir", str(repo), "--json"])
    assert rc == 0
    checks = json.loads(capsys.readouterr().out)
    assert [c["check_key"] for c in checks] == ["merge.conditions.checks.required"]
    assert checks[0]["base_branch_enforced"] is True
    assert "main:.fovea/config.yaml" in checks[0]["source_file"]

    rc = cli.main(["config", "explain", "workflow.attempt_limit", "--dir", str(repo), "--json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["layer"] == "P"


def test_cli_reports_malformed_workstream_unreadable_layer_and_missing_base_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".workstream.json").write_text('{"settings": ', encoding="utf-8")
    missing = str(tmp_path / "none.yaml")
    rc = cli.main(["config", "validate", "--dir", str(wt), "--base-config", missing])
    assert rc == 2
    assert "--base-config file not found" in capsys.readouterr().err

    assert cli.main(["config", "validate", "--dir", str(wt)]) == 1
    assert ".workstream.json" in capsys.readouterr().err

    (wt / ".workstream.json").write_text('{"settings": []}', encoding="utf-8")
    assert cli.main(["config", "validate", "--dir", str(wt)]) == 1
    capsys.readouterr()

    (wt / ".workstream.json").write_text("{}", encoding="utf-8")
    cfg = tmp_path / "xdg" / "fovea"
    cfg.mkdir(parents=True)
    (cfg / "config.yaml").write_bytes(b"\xff\xfe\x00bad")
    assert cli.main(["config", "validate", "--dir", str(wt)]) == 1
    assert "cannot read file" in capsys.readouterr().err


def test_validate_custom_review_with_only_pick_reports_missing_source(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    (wt / ".fovea").mkdir(parents=True)
    (wt / ".fovea" / "config.yaml").write_text(
        "reviews:\n  custom:\n    pick: 2\n",
        encoding="utf-8",
    )
    ctx = load_context(worktree=wt)
    issues = validate_context(ctx)
    assert any(i.key == "reviews.custom.source" and "missing" in i.message for i in issues)


def test_commands_enforce_base_branch_required_checks_against_weakened_worktree_config(
    state_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from fovea.contracts import AgentSessionFacts
    from fovea.lifecycle import session as session_lc
    from fovea.lifecycle import workstream as workstream_lc
    from fovea.lifecycle.context import LifecycleEnv

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    repo = tmp_path / "repo"
    (repo / ".fovea").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    _git(repo, "remote", "add", "origin", "git@github.com:acme/widget.git")
    (repo / ".fovea" / "config.yaml").write_text(
        "reviews:\n"
        "  local:\n"
        "    enabled: true\n"
        "    required: true\n"
        "merge:\n"
        "  conditions:\n"
        "    checks:\n"
        "      required: true\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / ".fovea" / "config.yaml").write_text(
        "reviews:\n"
        "  local:\n"
        "    enabled: false\n"
        "    required: false\n"
        "merge:\n"
        "  conditions:\n"
        "    checks:\n"
        "      required: false\n",
        encoding="utf-8",
    )

    env = LifecycleEnv()
    ws = workstream_lc.create(
        repo,
        slug="test feature",
        tickets=[{"provider": "github", "id": "1"}],
        branch="feature",
        origin="ticket",
        env=env,
    )
    sid = str(
        session_lc.start(
            AgentSessionFacts(tool="claude", native_id="c1", cwd=str(repo)),
            env=env,
            declaration={"workstream_id": ws["id"], "role": "lead", "purpose_source": "launcher"},
        ).record["id"]
    )

    assert cli.main(["prompt", "merge", "--session", sid, "--dir", str(repo)]) == 0
    prompt_out = capsys.readouterr().out
    assert "- `merge.conditions.checks.required`: true" in prompt_out
    assert "- `reviews.local.required`: true" in prompt_out

    assert cli.main(["phase", "REVIEW", "--plan-reviews", "--session", sid, "--dir", str(repo)]) == 0
    capsys.readouterr()

    assert cli.main(["show", ws["id"], "--json"]) == 0
    detail = json.loads(capsys.readouterr().out)
    assert any(r["source"] == "local" for r in detail["reviews"])

    assert cli.main(["list", "--json"]) == 0
    entries = json.loads(capsys.readouterr().out)["entries"]
    ws_entry = next(e for e in entries if e["workstream_id"] == ws["id"])
    assert "L- G-" in ws_entry["tags"]
    assert ws_entry["ready_to_merge"] is False



def _feature_repo(repo: Path, *, base_commit: bool) -> None:
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    if base_commit:
        (repo / "README").write_text("x\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "feature")


def test_unresolvable_base_ref_fails_c3_commands(
    state_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    repo = tmp_path / "repo"
    _feature_repo(repo, base_commit=False)

    assert cli.main(["config", "validate", "--dir", str(repo)]) == 2
    assert "cannot resolve base branch" in capsys.readouterr().err

    assert cli.main(["config", "explain", "--checks", "--dir", str(repo), "--json"]) == 2
    assert "cannot resolve base branch" in capsys.readouterr().err

    from fovea.lifecycle import pr as pr_lc
    from fovea.lifecycle import workstream as workstream_lc
    from fovea.lifecycle.context import LifecycleEnv

    workstream_lc.create(
        repo,
        slug="test feature",
        tickets=[{"provider": "github", "id": "1"}],
        branch="feature",
        origin="ticket",
        env=LifecycleEnv(),
    )
    # Nothing can be ready to merge without a PR, so the list doesn't need the base branch yet.
    assert cli.main(["list", "--json"]) == 0
    capsys.readouterr()
    pr_lc.record_pr(repo, number=5, state="open", env=LifecycleEnv())
    assert cli.main(["list", "--json"]) == 2
    assert "cannot resolve base branch" in capsys.readouterr().err


def test_base_branch_without_config_resolves_without_base_layer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from fovea.commands import runtime

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    repo = tmp_path / "repo"
    _feature_repo(repo, base_commit=True)

    assert runtime.settings_for(repo).base_repo_layer is None
    assert cli.main(["config", "validate", "--dir", str(repo)]) == 0
    assert "cannot resolve base branch" not in capsys.readouterr().err


def test_worktree_add_reports_unresolvable_base_as_git_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _feature_repo(repo, base_commit=False)

    assert cli.main(["worktree", "add", "topic", "--dir", str(repo)]) == 1
    assert "cannot resolve base branch" in capsys.readouterr().err


def test_start_reports_unresolvable_base_as_git_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    repo = tmp_path / "repo"
    _feature_repo(repo, base_commit=False)

    assert cli.main(["start", "1", "--dir", str(repo)]) == 1
    assert "cannot resolve base branch" in capsys.readouterr().err


def test_worktree_add_with_explicit_base_fails_before_creating_worktree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "feature")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    (repo / "README").write_text("x\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "feature")

    assert cli.main(["worktree", "add", "topic", "--base", "feature", "--dir", str(repo)]) == 1
    assert "cannot resolve base branch" in capsys.readouterr().err
    assert not (tmp_path / "topic").exists()
