"""`fovea project-config`: repo/overlay lookup, personal asset listing, and overlay scaffolding (ADR-0011)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from conftest import git, make_repo
from fovea import cli
from fovea.adapters.worktree import git as git_adapter
from fovea.commands.project_config import find_doc, init_overlay
from fovea.install import assets
from fovea.record import paths
from fovea.remote_url import repo_key
from fovea.settings.layers import load_context


def overlay(repo_slug: str = "acme/widget") -> Path:
    return Path(os.environ["XDG_CONFIG_HOME"]) / "fovea" / "projects" / repo_slug


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    rc = cli.main(list(args))
    out = capsys.readouterr()
    return rc, out.out, out.err


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("git@github.com:acme/widget.git", "acme/widget"),
        ("https://github.com/acme/widget.git", "acme/widget"),
        ("https://github.com/acme/widget", "acme/widget"),
        ("https://github.com/acme/widget/", "acme/widget"),
        ("ssh://git@host:22/acme/widget.git", "acme/widget"),
        ("https://gitlab.com/group/sub/widget.git", "group/sub/widget"),
        ("git@github.com:acme/.github.git", "acme/.github"),
        ("/srv/git/widget.git", ""),
        ("git@github.com:../widget.git", ""),
        ("https://github.com/acme/./widget.git", ""),
        ("file:///srv/git/widget.git", ""),
        ("https:///acme/widget.git", ""),
        ("https://:443/acme/widget.git", ""),
        ("https://user@:443/acme/widget.git", ""),
        (":acme/widget.git", ""),
        ("git@:acme/widget.git", ""),
        (r"git@github.com:acme/widget\..\other.git", ""),
        (r"https://github.com/acme/widget\..\other.git", ""),
    ],
)
def test_repo_key_parses_remote_urls_and_rejects_unsafe_segments(url: str, key: str) -> None:
    assert git_adapter.repo_key(url) == key
    assert repo_key(url) == key


def test_repo_slug_rejects_unsafe_origin_remote_and_falls_back_to_directory(
    state_root: Path, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path / "widget")
    git(repo, "remote", "set-url", "origin", r"git@github.com:acme\..\widget.git")
    gitdir = paths.git_dir(repo)
    assert gitdir is not None
    assert paths.repo_slug(gitdir) == "widget"
    assert git_adapter.repo_slug(repo) == ""


def test_repo_slug_reads_first_parseable_origin_url_like_record_paths(
    state_root: Path, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path / "widget")
    git(repo, "remote", "set-url", "origin", "/srv/git/widget.git")
    git(repo, "remote", "set-url", "--add", "origin", "git@github.com:acme/widget.git")
    git(repo, "remote", "set-url", "--add", "origin", "git@github.com:acme/second.git")
    gitdir = paths.git_dir(repo)
    assert gitdir is not None
    assert paths.repo_slug(gitdir) == "acme/widget"
    assert git_adapter.repo_slug(repo) == "acme/widget"


def test_project_key_matches_slug_and_settings_overlay(
    state_root: Path, tmp_path: Path
) -> None:
    url = "git@gitlab.com:group/sub/widget.git"
    assert git_adapter.repo_key(url) == "group/sub/widget"
    assert git_adapter.slug_from_remote_url(url) == "group/sub/widget"
    repo = make_repo(tmp_path / "nested", slug="group/sub/widget")
    gitdir = paths.git_dir(repo)
    assert gitdir is not None
    assert paths.repo_slug(gitdir) == "group/sub/widget"
    assert git_adapter.repo_slug(repo) == "group/sub/widget"
    init_overlay(repo)
    found = find_doc(repo, "governor.md")
    assert found is not None
    ov = found[0].parent
    assert ov == overlay("group/sub/widget")
    (ov / "config.yaml").write_text("telemetry:\n  pool: work\n", encoding="utf-8")
    ctx = load_context(
        worktree=repo,
        repo_slug=paths.repo_slug(gitdir),
        xdg_config_home=os.environ["XDG_CONFIG_HOME"],
    )
    p_layers = [layer for layer in ctx.layers if layer.code == "P"]
    assert [layer.file for layer in p_layers] == [str(ov / "config.yaml")]


def test_project_config_overlay_matches_settings_with_rewritten_origin(
    state_root: Path, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path / "rewritten", slug="acme/widget")
    git(repo, "remote", "set-url", "origin", "gh:acme/widget")
    git(repo, "config", "url.https://example.com/other/.insteadOf", "gh:")
    init_overlay(repo)
    found = find_doc(repo, "governor.md")
    assert found is not None
    ov = found[0].parent
    assert ov == overlay("acme/widget")
    (ov / "config.yaml").write_text("telemetry:\n  pool: work\n", encoding="utf-8")
    gitdir = paths.git_dir(repo)
    assert gitdir is not None
    assert git_adapter.repo_slug(repo) == "acme/widget"
    ctx = load_context(
        worktree=repo,
        repo_slug=paths.repo_slug(gitdir),
        xdg_config_home=os.environ["XDG_CONFIG_HOME"],
    )
    p_layers = [layer for layer in ctx.layers if layer.code == "P"]
    assert [layer.file for layer in p_layers] == [str(ov / "config.yaml")]


def test_find_prefers_repo_file_then_overlay(
    state_root: Path, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ov = overlay()
    ov.mkdir(parents=True)
    (ov / "governor.md").write_text("overlay context\n", encoding="utf-8")
    (ov / "agents").mkdir()
    (ov / "agents" / "dep.md").write_text("agent\n", encoding="utf-8")

    rc, out, err = run(capsys, "project-config", "find", "governor.md", "--dir", str(repo))
    assert rc == 0 and err == ""
    assert out == f"{ov / 'governor.md'}\toverlay\n"

    rc, out, err = run(capsys, "project-config", "find", "agents/dep.md", "--dir", str(repo))
    assert rc == 0 and out == f"{ov / 'agents' / 'dep.md'}\toverlay\n"

    repo_doc = repo / ".claude" / "governor.md"
    repo_doc.parent.mkdir()
    repo_doc.write_text("repo context\n", encoding="utf-8")
    rc, out, err = run(capsys, "project-config", "find", "governor.md", "--dir", str(repo))
    assert rc == 0 and out == f"{repo_doc}\trepo\n"

    rc, out, err = run(capsys, "project-config", "find", "missing.md", "--dir", str(repo))
    assert rc == 1 and out == "" and err == ""


def test_find_rejects_repo_symlink_escaping_checkout(
    state_root: Path, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("secret\n", encoding="utf-8")
    claude = repo / ".claude"
    claude.mkdir()
    (claude / "governor.md").symlink_to(secret)

    rc, out, err = run(capsys, "project-config", "find", "governor.md", "--dir", str(repo))
    assert rc == 1 and out == "" and err == ""


def test_find_allows_repo_file_without_an_origin_remote(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = make_repo(tmp_path / "local")
    git(repo, "remote", "remove", "origin")
    doc = repo / ".claude" / "project-review.md"
    doc.parent.mkdir()
    doc.write_text("config\n", encoding="utf-8")

    rc, out, _ = run(capsys, "project-config", "find", "project-review.md", "--dir", str(repo))
    assert rc == 0 and out == f"{doc}\trepo\n"


def test_list_prints_overlay_assets_and_nothing_when_empty(
    state_root: Path, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out, err = run(capsys, "project-config", "list", "--dir", str(repo))
    assert rc == 0 and out == "" and err == ""

    ov = overlay()
    for rel in (
        "agents/dep.md",
        "agents/nested/extra.md",
        "agents/.hidden.md",
        "commands/ship.md",
        "skills/top.md",
        "skills/dep-skill/SKILL.md",
        "skills/.hidden/SKILL.md",
    ):
        path = ov / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")

    rc, out, err = run(capsys, "project-config", "list", "--dir", str(repo))
    assert rc == 0 and err == ""
    expected = [
        str(ov / "agents" / "dep.md"),
        str(ov / "agents" / "nested" / "extra.md"),
        str(ov / "commands" / "ship.md"),
        str(ov / "skills" / "top.md"),
        str(ov / "skills" / "dep-skill" / "SKILL.md"),
    ]
    assert out.splitlines() == expected

    rc, out, _ = run(capsys, "project-config", "list", "agents", "--dir", str(repo))
    assert rc == 0
    assert out.splitlines() == [
        str(ov / "agents" / "dep.md"),
        str(ov / "agents" / "nested" / "extra.md"),
    ]


def test_list_reads_legacy_claude_overlay_layout(
    state_root: Path, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ov = overlay()
    expected: list[str] = []
    for rel in (
        "claude/agents/legacy.md",
        "claude/commands/legacy.md",
        "claude/skills/legacy/SKILL.md",
    ):
        path = ov / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")
        expected.append(str(path))

    rc, out, err = run(capsys, "project-config", "list", "--dir", str(repo))
    assert rc == 0 and err == ""
    assert out.splitlines() == expected


def test_list_prints_nothing_without_an_origin_remote(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = make_repo(tmp_path / "no-origin")
    git(repo, "remote", "remove", "origin")

    rc, out, err = run(capsys, "project-config", "list", "--dir", str(repo))
    assert rc == 0 and out == "" and err == ""


def test_init_scaffolds_templates_without_overwriting_or_touching_checkout(
    state_root: Path, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out, err = run(capsys, "project-config", "init", "--dir", str(repo))
    assert rc == 0 and err == ""
    ov = overlay()
    templates = assets.asset("assets", "prompts", "templates")
    for template in sorted(templates.glob("*.md")):
        dest = ov / template.name
        assert dest.read_bytes() == template.read_bytes()
        assert f"created  {dest}" in out
        assert (ov / "agents").is_dir()
        assert (ov / "commands").is_dir()
        assert (ov / "skills").is_dir()
    assert git(repo, "status", "--porcelain") == ""
    assert not (repo / ".claude").exists()

    (ov / "governor.md").write_text("mine\n", encoding="utf-8")
    rc, out, _ = run(capsys, "project-config", "init", "--dir", str(repo))
    assert rc == 0
    assert (ov / "governor.md").read_text(encoding="utf-8") == "mine\n"
    assert f"exists   {ov / 'governor.md'}" in out


def test_init_respects_legacy_claude_overlay_template(
    state_root: Path, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ov = overlay()
    legacy = ov / "claude" / "governor.md"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("legacy context\n", encoding="utf-8")

    rc, out, err = run(capsys, "project-config", "init", "--dir", str(repo))
    assert rc == 0 and err == ""
    assert not (ov / "governor.md").exists()
    assert f"exists   {legacy}" in out
    assert (ov / "project-review.md").is_file()

    rc, out, _ = run(capsys, "project-config", "find", "governor.md", "--dir", str(repo))
    assert rc == 0 and out == f"{legacy}\toverlay\n"


def test_init_refuses_missing_origin_and_overlay_inside_checkout(
    state_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    no_origin = make_repo(tmp_path / "no-origin")
    git(no_origin, "remote", "remove", "origin")
    rc, _, err = run(capsys, "project-config", "init", "--dir", str(no_origin))
    assert rc == 1 and "origin" in err
    assert not (no_origin / ".claude").exists()

    repo = make_repo(tmp_path / "repo")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(repo / "xdg"))
    rc, _, err = run(capsys, "project-config", "init", "--dir", str(repo))
    assert rc == 1 and "checkout" in err
    assert not (repo / "xdg").exists()
    assert git(repo, "status", "--porcelain") == ""


def _bare_project(tmp_path: Path, *, with_main: bool = True, slug: str = "acme/widget") -> Path:
    source = make_repo(tmp_path / "source", slug=slug)
    project = tmp_path / "project"
    git(tmp_path, "clone", "-q", "--bare", str(source), str(project / ".git"))
    git(project / ".git", "remote", "set-url", "origin", f"git@github.com:{slug}.git")
    if with_main:
        git(project / ".git", "worktree", "add", "-q", str(project / "main"), "main")
    return project


def test_bare_root_find_matches_main_for_overlay_and_repo_copies(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _bare_project(tmp_path)
    main = project / "main"
    ov = overlay()
    ov.mkdir(parents=True)
    (ov / "governor.md").write_text("overlay context\n", encoding="utf-8")

    rc_root, out_root, err_root = run(capsys, "project-config", "find", "governor.md", "--dir", str(project))
    rc_main, out_main, err_main = run(capsys, "project-config", "find", "governor.md", "--dir", str(main))
    assert rc_root == rc_main == 0 and err_root == err_main == ""
    assert out_root == out_main == f"{ov / 'governor.md'}\toverlay\n"

    repo_doc = main / ".claude" / "governor.md"
    repo_doc.parent.mkdir()
    repo_doc.write_text("repo context\n", encoding="utf-8")

    rc_root, out_root, err_root = run(capsys, "project-config", "find", "governor.md", "--dir", str(project))
    rc_main, out_main, err_main = run(capsys, "project-config", "find", "governor.md", "--dir", str(main))
    assert rc_root == rc_main == 0 and err_root == err_main == ""
    assert out_root == out_main == f"{repo_doc.resolve()}\trepo\n"


def test_bare_root_list_and_init_match_main(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _bare_project(tmp_path)
    main = project / "main"

    rc, out, err = run(capsys, "project-config", "init", "--dir", str(project))
    assert rc == 0 and err == ""
    ov = overlay()
    templates = sorted(assets.asset("assets", "prompts", "templates").glob("*.md"))
    expected_paths = [ov / t.name for t in templates]
    assert out.splitlines() == [f"created  {p}" for p in expected_paths]
    assert git(main, "status", "--porcelain") == ""

    rc_main, out_main, err_main = run(capsys, "project-config", "init", "--dir", str(main))
    assert rc_main == 0 and err_main == ""
    assert out_main.splitlines() == [f"exists   {p}" for p in expected_paths]

    agent = ov / "agents" / "dep.md"
    agent.write_text("agent\n", encoding="utf-8")
    rc_root, out_root, err_root = run(capsys, "project-config", "list", "--dir", str(project))
    rc_main, out_main, err_main = run(capsys, "project-config", "list", "--dir", str(main))
    assert rc_root == rc_main == 0 and err_root == err_main == ""
    assert out_root == out_main == f"{agent}\n"


@pytest.mark.parametrize(
    "args",
    [
        ("find", "governor.md"),
        ("list",),
        ("init",),
    ],
)
def test_bare_repo_without_default_checkout_fails_with_clear_message(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], args: tuple[str, ...]
) -> None:
    project = _bare_project(tmp_path, with_main=False)
    rc, out, err = run(capsys, "project-config", *args, "--dir", str(project))
    assert rc == 1 and out == ""
    assert "no checkout of the default branch" in err
