"""Which single thing `/walkthrough` was asked to explain."""

from __future__ import annotations

from pathlib import Path

import pytest

from fovea.commands.walkthrough_target import Target, TargetError, resolve_target


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "issue-12.md").write_text("x", encoding="utf-8")
    return tmp_path


def resolve(root: Path, *words: str, pr: int | None = None, local: bool = False) -> Target:
    return resolve_target(list(words), pr=pr, local=local, root=root)


def test_no_target_means_the_branch_pr(root: Path) -> None:
    assert resolve(root) == Target("pr")


def test_flags_name_a_pr_or_local_mode(root: Path) -> None:
    assert resolve(root, pr=297) == Target("pr", "297")
    assert resolve(root, local=True) == Target("local")


@pytest.mark.parametrize(("words", "kwargs"), [
    (("docs/issue-12.md",), {"pr": 1}),
    (("docs/issue-12.md",), {"local": True}),
    ((), {"pr": 1, "local": True}),
])
def test_two_targets_are_refused(root: Path, words: tuple[str, ...], kwargs: dict[str, object]) -> None:
    with pytest.raises(TargetError, match="one target"):
        resolve_target(list(words), pr=kwargs.get("pr"), local=bool(kwargs.get("local")), root=root)  # type: ignore[arg-type]


@pytest.mark.parametrize(("words", "expected"), [
    (("PR", "297"), Target("pr", "297")),
    (("pr", "#297"), Target("pr", "297")),
    (("https://github.com/o/r/pull/8/files",), Target("pr", "8", repo="o/r")),
    (("the", "description", "text", "of", "ticket", "1234"), Target("ticket", "1234")),
    (("issue", "#5"), Target("ticket", "5")),
    (("https://github.com/o/r/issues/5",), Target("ticket", "https://github.com/o/r/issues/5")),
    (("#5",), Target("ticket", "5")),
    (("sc-42",), Target("ticket", "sc-42")),
    (("docs/issue-12.md",), Target("path", "docs/issue-12.md")),
    (("https://example.com/spec",), Target("url", "https://example.com/spec")),
    (("the", "release", "notes"), Target("text", "the release notes")),
])
def test_freeform_targets(root: Path, words: tuple[str, ...], expected: Target) -> None:
    assert resolve(root, *words) == expected


@pytest.mark.parametrize("path", ["docs/pr12.md", "docs/PR 3 review.md"])
def test_an_existing_file_named_like_a_pr_is_a_path(root: Path, path: str) -> None:
    (root / path).write_text("x", encoding="utf-8")
    assert resolve(root, path) == Target("path", path)


def test_a_quoted_target_is_read_like_separate_words(root: Path) -> None:
    assert resolve(root, "ticket 1234") == Target("ticket", "1234")
