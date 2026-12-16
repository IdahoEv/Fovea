"""A wheel built from the clone carries everything `fovea install` and `fovea prompt` read."""

from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from fovea.install import assets

CLONE = assets.clone_root()
PROBE = """
import sys
sys.path.insert(0, sys.argv[1])
from fovea.install import assets
root = assets.clone_root()
print(root)
print(len(assets.read_prompt("session-rules.md")) > 0)
print(len(assets.commands()) > 0)
print((root / "skills" / "start" / "SKILL.md").is_file())
print((root / "skills" / "terse-docs" / "SKILL.md").is_file())
print((root / "agents" / "pr-reviewer-architecture.md").is_file())
print((root / "hooks" / "hooks.json").is_file())
"""


@pytest.fixture(scope="module")
def installed(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("wheel")
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(base / "dist"), str(CLONE)],
        check=True,
        capture_output=True,
    )
    [wheel] = (base / "dist").glob("fovea-*.whl")
    target = base / "site"
    with zipfile.ZipFile(wheel) as zf:
        zf.extractall(target)
    return target


def test_wheel_resolves_assets_from_its_own_bundle(installed: Path, tmp_path: Path) -> None:
    res = subprocess.run(
        [sys.executable, "-I", "-c", PROBE, str(installed)],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    root, *checks = res.stdout.splitlines()
    assert Path(root) == installed / "fovea" / "_bundle"
    assert checks == ["True"] * 6


def test_source_checkout_resolves_to_the_clone() -> None:
    assert (CLONE / "src" / "fovea").is_dir()
