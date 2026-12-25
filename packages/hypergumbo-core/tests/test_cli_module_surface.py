# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/cli.py, packages/hypergumbo-core/src/hypergumbo_core/all_linkers.py, packages/hypergumbo-core/src/hypergumbo_core/commands/survey.py, packages/hypergumbo-core/src/hypergumbo_core/catalog.py
"""The command line's modules as one surface: ``hypergumbo_core.cli`` and what is behind it.

``cli.py`` is the entry point and re-exports the names of ``cli_parser``,
``cli_arguments``, ``cli_help`` and every module of ``commands/``. Three
things hold that together, and each is checked here:

* A name replaced on ``hypergumbo_core.cli`` is also replaced in the module
  that looks it up (``cli``'s module class). The tuple it walks is checked
  against the files on disk, so a new command module cannot be left out.
* The linkers are registered by ``hypergumbo_core.all_linkers``, which the
  pipeline's own module imports: a process that imports only
  ``commands.survey`` has every linker a process that imports ``cli`` has.
* The tests that read the command line's source read every file of it
  (:func:`cli_source_paths`), not one module.
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

import hypergumbo_core
from hypergumbo_core import cli
from hypergumbo_core.commands import cache, cache_housekeeping

CORE = Path(hypergumbo_core.__file__).resolve().parent


def cli_source_paths() -> list[Path]:
    """Every source file of the command line: ``cli.py``, ``cli_*.py``, ``commands/*.py``."""
    return sorted([CORE / "cli.py", *CORE.glob("cli_*.py"), *(CORE / "commands").glob("*.py")])


def cli_source_trees() -> list[ast.Module]:
    """:func:`cli_source_paths`, parsed."""
    return [ast.parse(path.read_text(encoding="utf-8")) for path in cli_source_paths()]


def test_the_source_files_are_the_entry_point_its_three_siblings_and_the_commands() -> None:
    names = {path.relative_to(CORE).as_posix() for path in cli_source_paths()}
    assert {"cli.py", "cli_parser.py", "cli_arguments.py", "cli_help.py",
            "commands/__init__.py", "commands/survey.py"} <= names
    assert len(names) >= 30


def test_the_modules_a_patch_is_forwarded_to_are_the_files_on_disk() -> None:
    """A command module missing from the tuple would not see a name replaced on ``cli``."""
    listed = {Path(module.__file__).resolve() for module in cli._REEXPORTED_MODULES}
    on_disk = {path for path in cli_source_paths()
               if path.name not in {"cli.py", "__init__.py"}}
    assert listed == on_disk


def test_no_name_is_one_thing_on_cli_and_another_in_a_module_behind_it() -> None:
    """A patch is forwarded by name alone, so one name must mean one object."""
    different = sorted(
        f"{module.__name__}.{name}"
        for module in cli._REEXPORTED_MODULES
        for name, value in vars(module).items()
        if not name.startswith("__") and name in vars(cli) and vars(cli)[name] is not value
    )
    assert different == []


def test_a_name_replaced_on_cli_is_replaced_where_it_is_looked_up(
        monkeypatch: pytest.MonkeyPatch) -> None:
    original = cache_housekeeping._format_size
    assert cache._format_size is original is cli._format_size

    def fake(size_bytes: int) -> str:
        return "fake"

    with monkeypatch.context() as patch:
        patch.setattr(cli, "_format_size", fake)
        assert cli._format_size is fake
        assert cache._format_size is fake
        assert cache_housekeeping._format_size is fake
    assert cli._format_size is original
    assert cache._format_size is original
    assert cache_housekeeping._format_size is original


def test_a_name_no_module_behind_cli_binds_is_set_on_cli_alone() -> None:
    try:
        cli._a_name_of_this_test = 1  # type: ignore[attr-defined]
        assert all(not hasattr(module, "_a_name_of_this_test")
                   for module in cli._REEXPORTED_MODULES)
    finally:
        del cli._a_name_of_this_test  # type: ignore[attr-defined]


def test_a_dunder_set_on_cli_is_not_forwarded() -> None:
    """``__doc__`` and the like belong to each module: every module has its own."""
    before = cache.__doc__
    saved = cli.__doc__
    try:
        cli.__doc__ = "replaced"
        assert cache.__doc__ == before
    finally:
        cli.__doc__ = saved


def _registered_after_importing(module: str) -> list[str]:
    """The linker names a fresh interpreter has registered after importing ``module`` alone."""
    code = (
        f"import {module}\n"
        "import sys\n"
        "from hypergumbo_core.linkers.registry import list_registered\n"
        "print('cli' if 'hypergumbo_core.cli' in sys.modules else 'no-cli')\n"
        "print('\\n'.join(sorted(list_registered())))\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          check=True, cwd=str(CORE))
    return done.stdout.split()


def test_importing_the_pipelines_module_alone_registers_every_linker() -> None:
    """``run_survey`` runs whatever is registered, so its module makes sure all are."""
    through_cli = _registered_after_importing("hypergumbo_core.cli")
    alone = _registered_after_importing("hypergumbo_core.commands.survey")
    assert through_cli[0] == "cli" and alone[0] == "no-cli"
    assert len(through_cli) > 60
    assert alone[1:] == through_cli[1:]


def test_the_catalogue_registers_the_linkers_without_importing_the_command_line() -> None:
    code = (
        "import sys\n"
        "from hypergumbo_core import catalog\n"
        "ids = catalog.all_linker_pass_ids()\n"
        "print(len(ids), 'hypergumbo_core.cli' in sys.modules)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          check=True, cwd=str(CORE))
    count, cli_imported = done.stdout.split()
    assert int(count) > 60
    assert cli_imported == "False"


def test_every_linker_module_is_imported_by_all_linkers() -> None:
    """A linker file nothing imports never registers: the list is checked against the folder."""
    from hypergumbo_core import all_linkers

    imported = {
        node.names[0].name.rsplit(".", 1)[1]
        for node in ast.parse(Path(all_linkers.__file__).read_text(encoding="utf-8")).body
        if isinstance(node, ast.Import)
        and node.names[0].name.startswith("hypergumbo_core.linkers.")
    }
    decorated = {
        path.stem for path in (CORE / "linkers").glob("*.py")
        if "@register_linker(" in path.read_text(encoding="utf-8") and path.stem != "registry"
    }
    assert decorated - imported == set()
    assert len(imported) > 60
