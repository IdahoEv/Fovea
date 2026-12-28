"""Tree ordering, mechanical batching, `--from` and step navigation."""

from __future__ import annotations

import pytest

from fovea.commands.walkthrough_steps import (
    Step,
    build_steps,
    from_index,
    is_mechanical,
    navigate,
    tree_key,
)
from fovea.contracts import FileChange


def change(path: str, patch: str = "@@ -1 +1 @@\n-a\n+b\n") -> FileChange:
    return FileChange(path=path, status="modified", additions=1, deletions=1, patch=patch)


def steps_of(*paths: str) -> list[Step]:
    return build_steps([change(p) for p in paths])


def test_tree_order_lists_subdirectories_before_files_at_every_level() -> None:
    paths = ["README.md", "src/z.py", "docs/a.md", "src/sub/b.py", "AGENTS.md", "src/A.py"]
    assert sorted(paths, key=tree_key) == ["docs/a.md", "src/sub/b.py", "src/A.py", "src/z.py", "AGENTS.md", "README.md"]


@pytest.mark.parametrize("path", [
    "package-lock.json", "web/yarn.lock", "uv.lock", "go.sum", "vendor/x/y.go", "node_modules/a.js",
    "dist/app.js", "static/app.min.js", "api/thing.pb.go", "api/thing_pb2.py", "src/generated/types.ts",
])
def test_lockfiles_generated_vendored_and_minified_are_mechanical(path: str) -> None:
    assert is_mechanical(change(path))


def test_whitespace_only_patches_are_mechanical_except_where_indentation_matters() -> None:
    reindent = "@@ -1 +1 @@\n-  foo();\n+    foo();\n"
    assert is_mechanical(change("a.ts", reindent))
    assert not is_mechanical(change("a.py", reindent))
    assert not is_mechanical(change("a.yaml", reindent))
    assert not is_mechanical(change("a.ts"))
    assert not is_mechanical(change("a.ts", ""))


def test_git_file_headers_do_not_hide_a_whitespace_only_patch() -> None:
    headers = "diff --git a/a.js b/a.js\nindex 1..2 100644\n--- a/a.js\n+++ b/a.js\n"
    assert is_mechanical(change("a.js", headers + "@@ -1 +1 @@\n-  f(1)\n+    f(1)\n"))


@pytest.mark.parametrize(("removed", "added"), [
    ("rm -rf /tmp/x /", "rm -rf /tmp/x/"),
    ('{"sep": " "}', '{"sep": ""}'),
    ('const SEP = "    ";', 'const SEP = " ";'),
])
def test_whitespace_that_separates_tokens_is_not_formatting(removed: str, added: str) -> None:
    assert not is_mechanical(change("a.sh", f"@@ -1 +1 @@\n-{removed}\n+{added}\n"))


def test_a_truncated_patch_is_not_called_whitespace_only() -> None:
    partial = FileChange("a.js", "modified", 500, 500, patch="@@ -1 +1 @@\n-  f()\n+    f()\n")
    assert not is_mechanical(partial)


def test_a_moved_line_is_not_a_whitespace_change() -> None:
    moved = "@@ -1,3 +1,3 @@\n-unlock();\n write();\n+unlock();\n"
    assert not is_mechanical(change("a.js", moved))


def test_a_run_of_two_or_more_mechanical_files_is_one_step() -> None:
    steps = steps_of("src/a.py", "yarn.lock", "uv.lock", "z.md")
    assert [s.paths for s in steps] == [("src/a.py",), ("uv.lock", "yarn.lock"), ("z.md",)]
    assert [s.mechanical for s in steps] == [False, True, False]


def test_a_single_mechanical_file_is_an_ordinary_step() -> None:
    assert [s.mechanical for s in steps_of("a.py", "uv.lock")] == [False, False]


def test_from_takes_an_exact_path_including_one_inside_a_batch() -> None:
    steps = steps_of("src/a.py", "uv.lock", "yarn.lock")
    assert from_index(steps, "yarn.lock") == (2, [])
    assert from_index(steps, "src/a.py") == (1, [])


def test_from_without_a_match_lists_the_closest_paths() -> None:
    index, candidates = from_index(steps_of("src/api.rs", "src/main.rs"), "src/apii.rs")
    assert index == 0 and candidates[0] == "src/api.rs"


@pytest.mark.parametrize(("word", "at", "expected"), [
    ("next", 1, ("explain", 2)),
    ("next", 3, ("complete", 3)),
    ("skip", 1, ("skipped", 2)),
    ("skip", 3, ("complete", 3)),
    ("back", 3, ("explain", 2)),
    ("back", 1, ("first", 1)),
    ("summary", 2, ("summary", 2)),
    ("stop", 2, ("stop", 2)),
])
def test_navigation(word: str, at: int, expected: tuple[str, int]) -> None:
    assert navigate(word, at, 3) == expected


@pytest.mark.parametrize(("word", "at", "total"), [("next", 0, 3), ("next", 4, 3), ("next", 1, 0), ("jump", 1, 3)])
def test_navigation_rejects_a_bad_word_or_index(word: str, at: int, total: int) -> None:
    with pytest.raises(ValueError):
        navigate(word, at, total)
