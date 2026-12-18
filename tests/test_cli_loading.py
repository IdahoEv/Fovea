"""The CLI loads only the command it runs, and answers exactly as if it had loaded them all."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import pytest

from fovea import cli


def subcommands(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    [action] = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    return dict(action.choices)


def loaded_by(arguments: list[str], cwd: Path) -> set[str]:
    """Command modules in memory after a fresh interpreter parses `arguments`."""
    script = (
        "import sys\nfrom fovea import cli\ncli._parse(sys.argv[1:])\n"
        "print(*(m for m in sys.modules if m.startswith('fovea.commands.')))"
    )
    done = subprocess.run([sys.executable, "-c", script, *arguments], cwd=cwd, capture_output=True, text=True, check=True)
    return {name.removeprefix("fovea.commands.") for name in done.stdout.split()}


def answer(arguments: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[object, str, str]:
    with pytest.raises(SystemExit) as stopped:
        cli._parse(arguments)
    out = capsys.readouterr()
    return stopped.value.code, out.out, out.err


def test_the_command_table_matches_what_the_modules_register() -> None:
    assert list(subcommands(cli.build_parser())) == list(cli.COMMANDS)


@pytest.mark.parametrize("command", cli.COMMANDS)
def test_a_module_registers_its_own_commands_and_has_their_handlers(command: str) -> None:
    module, handler = cli.COMMANDS[command]

    assert command in subcommands(cli._parser_of([module]))
    assert callable(getattr(sys.modules[f"fovea.commands.{module}"], handler))


def test_a_light_command_loads_no_other_command(tmp_path: Path) -> None:
    others = {module for module, _ in cli.COMMANDS.values()} - {"state_dir"}

    assert not loaded_by(["state-dir"], tmp_path) & others
    assert others <= loaded_by([], tmp_path)


@pytest.mark.parametrize("command", cli.COMMANDS)
def test_subcommand_help_is_the_same_as_the_full_parsers(command: str, capsys: pytest.CaptureFixture[str]) -> None:
    alone = answer([command, "--help"], capsys)

    assert alone == (0, subcommands(cli.build_parser())[command].format_help(), "")


@pytest.mark.parametrize("arguments", [
    ["--help"], ["-h"], ["no-such-command"], ["--bogus"], ["state-dir", "--bogus"], ["show", "--width"],
    ["panel", "extra"], ["list", "--group-by", "nonsense"], ["jump"],
])
def test_errors_and_help_are_the_same_as_the_full_parsers(
    arguments: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    found = answer(arguments, capsys)
    with pytest.raises(SystemExit) as stopped:
        cli.build_parser().parse_args(arguments)
    out = capsys.readouterr()

    assert found == (stopped.value.code, out.out, out.err)


def test_no_arguments_prints_the_full_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 0
    assert capsys.readouterr().out == cli.build_parser().format_help()
