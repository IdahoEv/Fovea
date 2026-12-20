"""`fovea worktree` (wm) seeding and generated documents (kickoff, PR body, slugs)."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import git, make_repo
from fovea import cli
from fovea.contracts import TicketFact
from fovea.ui import documents


def test_pr_body_reads_draft_and_report_from_state_root(state_root: Path, worktree: Path) -> None:
    import json

    from fovea.commands.open_pr import build_body
    from fovea.record import paths

    draft = paths.pr_draft_path(worktree, state_root)
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text(
        json.dumps({"summary": ["Shipped the widget"], "judgment": ["Sound"]}), encoding="utf-8"
    )
    report = paths.review_report_path(worktree, state_root)
    report.write_text(
        json.dumps({"rounds": 2, "fixed": 3, "dismissed": 1, "deferred": 0}), encoding="utf-8"
    )
    body = build_body(
        {"id": "ws-x", "tickets": [{"provider": "github", "id": "7"}], "reviews": []},
        worktree=worktree,
        values={},
        tool="claude",
        issues=[],
        draft=False,
        root=state_root,
    )
    assert "Shipped the widget" in body
    assert "- local: 2 rounds; 3 fixed, 1 dismissed, 0 deferred" in body


def test_worktree_remove_and_add_clear_per_worktree_state(
    state_root: Path, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from fovea.record import paths

    assert cli.main(["worktree", "add", "Is9-thing", "--base", "main", "--dir", str(repo)]) == 0
    wt = Path(capsys.readouterr().out.strip().splitlines()[-1])
    state_dir = paths.worktree_state_dir(wt, state_root)
    state_dir.mkdir(parents=True)
    (state_dir / "pr-draft.json").write_text('{"summary": ["stale"]}', encoding="utf-8")
    assert cli.main(["worktree", "remove", "Is9-thing", "--force", "--dir", str(repo)]) == 0
    assert not state_dir.exists()

    state_dir.mkdir(parents=True)
    (state_dir / "review-report.json").write_text('{"rounds": 9}', encoding="utf-8")
    assert cli.main([
        "worktree", "add", "Is9-other", "--name", "Is9-thing", "--base", "main", "--dir", str(repo)
    ]) == 0
    assert Path(capsys.readouterr().out.strip().splitlines()[-1]) == wt
    assert not state_dir.exists()


def test_worktree_add_seeds_synced_paths_and_round_trips(
    state_root: Path, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (repo / "docs" / "local").mkdir(parents=True)
    (repo / "docs" / "local" / "notes.md").write_text("n\n", encoding="utf-8")
    assert cli.main(["worktree", "add", "Is9-thing", "--base", "main", "--dir", str(repo)]) == 0
    out = capsys.readouterr().out
    wt = Path(out.strip().splitlines()[-1])
    assert wt == repo.parent / "Is9-thing"
    assert (wt / ".env").is_symlink() and (wt / "docs" / "local").is_symlink()
    assert git(wt, "branch", "--show-current") == "Is9-thing"

    assert cli.main(["worktree", "path", "Is9-thing", "--dir", str(repo)]) == 0
    assert capsys.readouterr().out.strip() == str(wt)
    assert cli.main(["worktree", "remove", "main", "--dir", str(repo)]) == 1
    assert "main checkout" in capsys.readouterr().err
    assert cli.main(["worktree", "remove", "Is9-thing", "--force", "--dir", str(repo)]) == 0
    assert not wt.exists()


@pytest.mark.parametrize(
    ("bare_path", "caller"),
    [
        ("project/.git", "bare"),
        ("project/.git", "project"),
        ("widget.git", "bare"),
        ("widget.repo", "bare"),
    ],
)
def test_checkoutless_bare_repo_is_refused(
    state_root: Path,
    tmp_path: Path,
    bare_path: str,
    caller: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = make_repo(tmp_path / "source")
    bare = tmp_path / bare_path
    bare.parent.mkdir(parents=True, exist_ok=True)
    git(tmp_path, "clone", "-q", "--bare", str(source), str(bare))
    directory = bare.parent if caller == "project" else bare

    assert cli.main(["worktree", "list", "--dir", str(directory)]) == 0
    assert capsys.readouterr().out == ""

    commands = [
        ["worktree", "add", "Is9-thing", "--base", "main", "--dir", str(directory)],
        ["worktree", "prune", "--yes", "--dir", str(directory)],
        ["start", "1", "--launcher", "none", "--dir", str(directory)],
        ["discuss", "architecture", "--launcher", "none", "--dir", str(directory)],
    ]
    for argv in commands:
        assert cli.main(argv) == 1
        err = capsys.readouterr().err
        assert str(bare.resolve()) in err
        assert "no checkout of the default branch (main)" in err
        assert f"git -C {bare.resolve()} worktree add" in err
        assert "before running Fovea" in err

    assert git(bare, "worktree", "list", "--porcelain").count("worktree ") == 1
    assert git(bare, "branch", "--format=%(refname:short)").split() == ["main"]
    assert not (bare.parent / "Is9-thing").exists()
    assert not list(state_root.glob("worktrees/*"))


def test_bare_repo_without_a_default_branch_checkout_is_refused(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = make_repo(tmp_path / "source")
    project = tmp_path / "project"
    git(tmp_path, "clone", "-q", "--bare", str(source), str(project / ".git"))
    git(project / ".git", "worktree", "add", "-q", "-b", "feature", str(project / "feature"), "main")

    assert cli.main(["worktree", "list", "--dir", str(project)]) == 0
    assert capsys.readouterr().out.strip() == f"{project / 'feature'}\tfeature"
    assert cli.main(["worktree", "path", "feature", "--dir", str(project)]) == 0
    assert capsys.readouterr().out.strip() == str(project / "feature")

    commands = [
        ["worktree", "add", "Is9-thing", "--base", "feature", "--dir", str(project)],
        ["worktree", "remove", "feature", "--dir", str(project)],
        ["drop", "feature", "--dir", str(project)],
    ]
    for argv in commands:
        assert cli.main(argv) == 1
        err = capsys.readouterr().err
        assert str((project / ".git").resolve()) in err
        assert "no checkout of the default branch (main)" in err
        assert f"git -C {(project / '.git').resolve()} worktree add" in err
    assert (project / "feature").exists()
    assert not (project / "Is9-thing").exists()


def test_bare_layout_keeps_worktrees_inside_the_project(
    state_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = make_repo(tmp_path / "source")
    project = tmp_path / "project"
    git(tmp_path, "clone", "-q", "--bare", str(source), str(project / ".git"))
    git(project / ".git", "worktree", "add", "-q", str(project / "main"), "main")
    main = project / "main"
    assert cli.main(["worktree", "add", "Is9-thing", "--base", "main", "--dir", str(main)]) == 0
    assert Path(capsys.readouterr().out.strip().splitlines()[-1]) == project / "Is9-thing"

    assert cli.main(["worktree", "list", "--dir", str(main)]) == 0
    listed = capsys.readouterr().out.splitlines()
    assert sorted(listed) == [f"{project / 'Is9-thing'}\tIs9-thing", f"{main}\tmain\t(main)"]
    assert cli.main(["worktree", "remove", "main", "--dir", str(main)]) == 1
    assert "main checkout" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("title", "slug"),
    [
        ("F3: Implement session launch linking, calling-session resolution", "implement session launch linking calling"),
        ("Add the retry guard to the uploader", "add retry guard uploader"),
        ("Fix superconductingmagnetometerconfiguration widget", "fix superconductingmagnetometercon widget"),
        ("", ""),
    ],
)
def test_slug_from_title(title: str, slug: str) -> None:
    assert documents.slug_from_title(title) == slug


@pytest.mark.parametrize(
    ("body", "slug"),
    [
        ("Details\nFovea Workstream Slug: widget export\nMore", "widget export"),
        ("  Fovea Workstream Slug: add retry guard  \n", "add retry guard"),
        ("No slug line", ""),
        ("Fovea Workstream Slug:\n", ""),
        ("Fovea Workstream Slug: \n", ""),
        ("Fovea Workstream Slug: onlyone\n", ""),
        ("Fovea Workstream Slug: one two three four five six\n", ""),
        ("Fovea Workstream Slug: Fix Login\n", ""),
        ("Fovea Workstream Slug: update the widget\n", ""),
        ("Fovea Workstream Slug: Is134 widget\n", ""),
        ("Fovea Workstream Slug: 2026 widget\n", ""),
        ("Fovea Workstream Slug: widget-export\n", ""),
        ("Fovea Workstream Slug: " + "a" * 300 + " widget\n", ""),
        ("```\nFovea Workstream Slug: code example\n```\nFovea Workstream Slug: widget export\n", "widget export"),
        ("~~~\nFovea Workstream Slug: code example\n```\nFovea Workstream Slug: still example\n```\n~~~\nFovea Workstream Slug: widget export\n", "widget export"),
        ("````markdown\n```\nFovea Workstream Slug: nested example\n```\n````\nFovea Workstream Slug: widget export\n", "widget export"),
        ("Example:\n\n    Fovea Workstream Slug: code example\n\nFovea Workstream Slug: widget export\n", "widget export"),
        ("Example:\n\n \tFovea Workstream Slug: code example\n\nFovea Workstream Slug: widget export\n", "widget export"),
        ("``` not`fence\nFovea Workstream Slug: widget export\n", "widget export"),
        ("> Fovea Workstream Slug: quoted example\nFovea Workstream Slug: widget export\n", "widget export"),
        ("Fovea Workstream Slug: Fix Login\nFovea Workstream Slug: widget export\n", ""),
        ("Fovea Workstream Slug: first choice\nFovea Workstream Slug: second choice\n", "first choice"),
    ],
)
def test_slug_from_body(body: str, slug: str) -> None:
    assert documents.slug_from_body(body) == slug


def test_pr_body_sections_and_closing_lines() -> None:
    body = documents.render_pr_body(
        documents.PrBodyInputs(
            tickets=[{"provider": "github", "id": "7", "title": "Widget"}, {"provider": "shortcut", "id": "88"}],
            summary=["Adds the widget"],
            reviews=documents.review_lines_from(
                [{"source": "local", "status": "accepted", "round": 2}], {"rounds": 2, "fixed": 3, "dismissed": 1, "deferred": 0}
            ),
            source_line="Workflow source: IdahoEv/Fovea@abc",
            disclosure="Generated with Claude Code",
        )
    )
    assert "## Summary\n\n- Adds the widget" in body
    assert "## Needs your judgment\n\nnone" in body
    assert "- local: 2 rounds; 3 fixed, 1 dismissed, 0 deferred; accepted" in body
    assert "Closes #7" in body and "[sc-88]" in body
    assert body.rstrip().endswith("Generated with Claude Code")


def test_kickoff_includes_chain_and_sequence_blocks() -> None:
    templates = documents.KickoffTemplates(
        session="Working on {ref}. Branch `{branch}`.\n{chain_line}\n{tickets}",
        sequence="\n## Sequence\n",
        chain="\n## Chain workflow\nTickets {chain}\n",
        design_gate="\nGate: {criteria}\n",
    )
    text = documents.render_kickoff(
        templates, ref="issues #1, #2", branch="Is1+2-x",
        tickets=[TicketFact(provider="github", id="1", title="One"), TicketFact(provider="github", id="2", title="Two")],
        design_gate="visual changes",
    )
    assert "chain of 2 tickets, in order: 1, 2" in text
    assert text.index("## 1 — One") < text.index("## Chain workflow") < text.index("## Sequence") < text.index("Gate: visual")


def test_seed_confines_sync_patterns_inside_main_and_excludes_git_dir(tmp_path: Path) -> None:
    from fovea.commands import worktree as worktree_cmd

    main = tmp_path / "main"
    wt = tmp_path / "wt"
    (main / ".git" / "hooks").mkdir(parents=True)
    (main / ".git" / "hooks" / "pre-commit").write_text("#!/bin/sh\n", encoding="utf-8")
    (main / ".env").write_text("OK=1\n", encoding="utf-8")
    (tmp_path / "sibling.txt").write_text("outside\n", encoding="utf-8")
    wt.mkdir()
    (wt / ".git").write_text("gitdir: ../main/.git/worktrees/wt\n", encoding="utf-8")

    done = worktree_cmd.seed(
        main,
        wt,
        {
            "../sibling.txt": "copy",
            str(tmp_path / "sibling.txt"): "copy",
            ".git/hooks": "copy",
            ".env": "copy",
        },
    )
    assert done == ["copy: .env"]
    assert (wt / ".env").is_file()
    assert not (tmp_path / "wt" / "sibling.txt").exists()
    assert (wt / ".git").is_file()

