"""Architecture boundary tests enforcing ADR-0002 eight-layer contracts and write guard."""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path

from importlinter.cli import lint_imports

from fovea import cli, hook

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_FOVEA = REPO_ROOT / "src" / "fovea"
PYPROJECT_PATH = REPO_ROOT / "pyproject.toml"

EXPECTED_TOP_LEVEL_COMPONENTS: frozenset[str] = frozenset(
    {
        "contracts",
        "remote_url",
        "record",
        "lifecycle",
        "settings",
        "adapters",
        "telemetry",
        "ui",
        "install",
        "commands",
        "cli",
        "hook",
    }
)

EXPECTED_ADAPTER_DOMAINS: frozenset[str] = frozenset(
    {
        "agent",
        "tracker",
        "forge",
        "worktree",
        "launcher",
        "host",
        "ui",
        "telemetry",
    }
)

FORBIDDEN_PREFIXES_BY_LAYER: dict[str, tuple[str, ...]] = {
    "contracts": (
        "fovea.record",
        "fovea.lifecycle",
        "fovea.settings",
        "fovea.adapters",
        "fovea.telemetry",
        "fovea.ui",
        "fovea.install",
        "fovea.commands",
        "fovea.cli",
        "fovea.hook",
    ),
    "record": (
        "fovea.contracts",
        "fovea.lifecycle",
        "fovea.settings",
        "fovea.adapters",
        "fovea.telemetry",
        "fovea.ui",
        "fovea.install",
        "fovea.commands",
        "fovea.cli",
        "fovea.hook",
    ),
    "settings": (
        "fovea.record",
        "fovea.lifecycle",
        "fovea.adapters",
        "fovea.telemetry",
        "fovea.ui",
        "fovea.install",
        "fovea.commands",
        "fovea.cli",
        "fovea.hook",
    ),
    "telemetry": (
        "fovea.record",
        "fovea.lifecycle",
        "fovea.settings",
        "fovea.adapters",
        "fovea.ui",
        "fovea.install",
        "fovea.commands",
        "fovea.cli",
        "fovea.hook",
    ),
    "lifecycle": (
        "fovea.adapters",
        "fovea.ui",
        "fovea.install",
        "fovea.commands",
        "fovea.cli",
        "fovea.hook",
    ),
    "ui": (
        "fovea.record.write",
        "fovea.lifecycle",
        "fovea.adapters",
        "fovea.telemetry",
        "fovea.install",
        "fovea.commands",
        "fovea.cli",
        "fovea.hook",
    ),
    "install": (
        "fovea.record",
        "fovea.lifecycle",
        "fovea.adapters",
        "fovea.telemetry",
        "fovea.ui",
        "fovea.commands",
        "fovea.cli",
        "fovea.hook",
    ),
    "adapters": (
        "fovea.record",
        "fovea.lifecycle",
        "fovea.install",
        "fovea.commands",
        "fovea.cli",
        "fovea.hook",
    ),
    "commands": ("fovea.record.write",),
    "cli": (
        "fovea.record",
        "fovea.lifecycle",
        "fovea.settings",
        "fovea.adapters",
        "fovea.telemetry",
        "fovea.ui",
        "fovea.install",
        "fovea.hook",
    ),
    "hook": (
        "fovea.record",
        "fovea.ui",
        "fovea.install",
        "fovea.commands",
        "fovea.cli",
    ),
}


def extract_fovea_imports(source_code: str) -> list[str]:
    tree = ast.parse(source_code)
    imports: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("fovea."):
                    imports.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "fovea" or node.module.startswith("fovea."):
                for alias in node.names:
                    full = f"{node.module}.{alias.name}"
                    imports.append(full)
                imports.append(node.module)
    return imports


def check_layer_imports(layer: str, source_code: str) -> list[str]:
    forbidden = FORBIDDEN_PREFIXES_BY_LAYER.get(layer, ())
    violations: list[str] = []
    for imp in extract_fovea_imports(source_code):
        for bad in forbidden:
            if imp == bad or imp.startswith(f"{bad}."):
                violations.append(f"{layer} cannot import {imp} (matches forbidden {bad})")
        if layer not in ("lifecycle", "record") and (
            imp == "fovea.record.write" or imp.startswith("fovea.record.write.")
        ):
            violations.append(f"{layer} cannot import fovea.record.write (write guard)")
    return violations


def test_every_src_fovea_directory_has_a_contract() -> None:
    actual_components: set[str] = set()
    for entry in SRC_FOVEA.iterdir():
        if entry.name.startswith("_") or entry.name.startswith("."):
            continue
        if entry.is_dir():
            actual_components.add(entry.name)
        elif entry.suffix == ".py":
            actual_components.add(entry.stem)

    assert actual_components == EXPECTED_TOP_LEVEL_COMPONENTS

    adapter_dir = SRC_FOVEA / "adapters"
    actual_adapter_domains = {
        entry.name
        for entry in adapter_dir.iterdir()
        if entry.is_dir() and not entry.name.startswith("_")
    }
    assert actual_adapter_domains == EXPECTED_ADAPTER_DOMAINS

    data = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
    contracts = data["tool"]["importlinter"]["contracts"]
    covered_sources: set[str] = set()
    for c in contracts:
        for mod in c.get("source_modules", []):
            covered_sources.add(mod)
        for mod in c.get("modules", []):
            covered_sources.add(mod)

    for comp in EXPECTED_TOP_LEVEL_COMPONENTS:
        assert f"fovea.{comp}" in covered_sources, f"Missing import-linter contract for fovea.{comp}"
    for dom in EXPECTED_ADAPTER_DOMAINS:
        assert f"fovea.adapters.{dom}" in covered_sources, (
            f"Missing import-linter independence contract for fovea.adapters.{dom}"
        )


def test_import_linter_passes() -> None:
    result = lint_imports(config_filename=str(PYPROJECT_PATH))
    assert result == 0


def test_ast_boundary_check_and_deliberate_violation_detection() -> None:
    for py_file in SRC_FOVEA.rglob("*.py"):
        rel = py_file.relative_to(SRC_FOVEA)
        top = rel.parts[0].removesuffix(".py")
        if top == "__init__":
            continue
        violations = check_layer_imports(top, py_file.read_text(encoding="utf-8"))
        assert not violations, f"Violations in {py_file}: {violations}"

    # Deliberate write-guard violation from commands layer must fail
    bad_commands_code = "from fovea.record import write\n"
    assert check_layer_imports("commands", bad_commands_code), (
        "Expected write-guard violation when commands imports fovea.record.write"
    )

    # Deliberate layer violation from record layer importing settings must fail
    bad_record_code = "from fovea.settings import resolve\n"
    assert check_layer_imports("record", bad_record_code), (
        "Expected boundary violation when record imports fovea.settings"
    )


def test_cli_and_hook_entry_points_help() -> None:
    assert cli.main([]) == 0
    assert hook.main([]) == 0
