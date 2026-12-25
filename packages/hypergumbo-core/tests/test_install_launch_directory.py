# SPDX-License-Identifier: AGPL-3.0-or-later
"""An install command runs the installed pip, never a module of the directory it is typed in.

The filed repro: ``hypergumbo uninstall-embeddings --quiet`` typed in a
directory holding ``pip.py`` ran that file with pip's arguments and exited 0.
``python -m <module>`` and ``python -c <code>`` put the working directory
first on ``sys.path``, the install commands start this interpreter in both
forms, and a child inherits its parent's working directory, which is where
the user typed the command, very often the repository about to be analysed.

Each launch is tested by what its child imports, not by how the launch is
written. The command runs with ``subprocess.run`` recording; each recorded
launch is then started for real, with the working directory and environment
the command gave it, from a directory that holds a module of the name the
launch asks for, and with a harmless tail in place of the install (``-m pip
--version``; ``-c 'import <the module the code imports>'``). The planted
module writes a marker when it is imported.

Two things keep the test from passing on nothing. The control arm starts the
same launch with the working directory inherited, as every one of them was
written, and must write the marker: the planted module is reachable. And the
functions seen launching are compared with every function under
``packages/*/src`` that names ``sys.executable``, so a launch added later is
in this test or the test is red.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/cli.py, packages/hypergumbo-core/src/hypergumbo_core/commands/extras.py, packages/hypergumbo-core/src/hypergumbo_core/commands/backends.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/build_grammars.py
from __future__ import annotations

import ast
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import pytest

from hypergumbo_core import backend_install, backend_presence, build_grammars, cli
from hypergumbo_core.backend_install import BACKENDS

REPO_ROOT = Path(__file__).resolve().parents[3]
_REAL_RUN = subprocess.run

Launch = tuple[str, list[str], dict[str, Any]]


def _functions_naming_this_interpreter() -> set[str]:
    """``<module>.<function>`` for every function under ``packages/*/src`` naming ``sys.executable``."""
    found: set[str] = set()
    for path in sorted(REPO_ROOT.glob("packages/*/src/**/*.py")):
        text = path.read_text(encoding="utf-8")
        if "executable" not in text:
            continue

        def visit(node: ast.AST, owner: str, stem: str = path.stem) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    visit(child, child.name)
                    continue
                if (isinstance(child, ast.Attribute) and child.attr == "executable"
                        and isinstance(child.value, ast.Name) and child.value.id == "sys"):
                    found.add(f"{stem}.{owner}")
                visit(child, owner)

        visit(ast.parse(text), "<module>")
    return found


@pytest.fixture
def launches(monkeypatch: pytest.MonkeyPatch) -> list[Launch]:
    """Record every ``subprocess.run`` and the function that built it; start nothing."""
    naming = _functions_naming_this_interpreter()
    seen: list[Launch] = []

    def record(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        frame = sys._getframe(1)
        owner = "<no function naming sys.executable is on the stack>"
        while frame is not None:
            name = f"{frame.f_globals.get('__name__', '').rsplit('.', 1)[-1]}.{frame.f_code.co_name}"
            if name in naming:
                owner = name
                break
            frame = frame.f_back  # type: ignore[assignment]
        seen.append((owner, list(cmd), kwargs))
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", record)
    return seen


def _add_extras(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_is_grammars_available", lambda: False)
    monkeypatch.setattr(cli, "_embeddings_ready", lambda: False)
    monkeypatch.setattr(cli, "_embedding_models_cached", lambda: False)
    cli.main(["add-extras", "--quiet", "--skip", "gitleaks," + ",".join(BACKENDS)])


def _remove_extras(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_is_grammars_available", lambda: True)
    monkeypatch.setattr(cli, "_embeddings_ready", lambda: True)
    cli.main(["remove-extras", "--quiet", "--skip", "gitleaks," + ",".join(BACKENDS)])


def _install_embeddings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_is_embeddings_available", lambda: False)
    monkeypatch.setattr(cli, "_embedding_models_cached", lambda: False)
    cli.main(["install-embeddings", "--quiet"])


def _uninstall_embeddings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_is_embeddings_available", lambda: True)
    cli.main(["uninstall-embeddings", "--quiet", "--all"])


def _build_grammars(monkeypatch: pytest.MonkeyPatch) -> None:
    cli.main(["build-grammars"])


def _install_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    """The program is here and its hypergumbo package is not: pip alone is started."""
    monkeypatch.setattr(backend_install, "has_package", lambda _name: False)
    monkeypatch.setattr(backend_install, "has_program", lambda _name: True)
    monkeypatch.setattr(backend_presence, "is_backend_installed", lambda _name: False)
    cli.main(["install-backend", "--quiet", "scip-python"])


# Command -> the functions whose launches it must reach, and how many launches.
_COMMANDS: dict[str, tuple[Callable[[pytest.MonkeyPatch], None], dict[str, int]]] = {
    "add-extras": (_add_extras, {
        "build_grammars.build_grammar": len(build_grammars.SOURCE_GRAMMARS),
        "extras._install_embeddings_impl": 1,
        "extras._fetch_embedding_models": 1,
    }),
    "remove-extras": (_remove_extras, {
        "extras._uninstall_grammars": 1,
        "extras._uninstall_embeddings_impl": 1,
    }),
    "install-embeddings": (_install_embeddings, {
        "extras.cmd_install_embeddings": 1,
        "extras._fetch_embedding_models": 1,
    }),
    "uninstall-embeddings --all": (_uninstall_embeddings, {
        "extras.cmd_uninstall_embeddings": 4,
    }),
    "install-backend": (_install_backend, {"backend_install.install_backend": 1}),
    "build-grammars": (_build_grammars, {
        "build_grammars.build_grammar": len(build_grammars.SOURCE_GRAMMARS),
        "build_grammars._build_all_in": len(build_grammars.SOURCE_GRAMMARS),
    }),
}


def _harmless(cmd: list[str]) -> tuple[list[str], str]:
    """The launch with its interpreter flags and its form kept, and the module it asks for."""
    form = next(i for i, arg in enumerate(cmd) if arg in ("-m", "-c"))
    if cmd[form] == "-m":
        return [*cmd[:form], "-m", cmd[form + 1], "--version"], cmd[form + 1]
    first = next(node for node in ast.walk(ast.parse(cmd[form + 1]))
                 if isinstance(node, (ast.Import, ast.ImportFrom)))
    name = first.module if isinstance(first, ast.ImportFrom) else first.names[0].name
    top = (name or "").split(".")[0]
    return [*cmd[:form], "-c", f"import {top}"], top


def _planted_module_ran(cmd: list[str], kwargs: dict[str, Any], typed_in: Path) -> tuple[bool, int]:
    """Start ``cmd``'s harmless form as a child of a process whose directory is ``typed_in``."""
    harmless, top = _harmless(cmd)
    marker = typed_in / "MARKER"
    package = typed_in / top
    package.mkdir(exist_ok=True)
    (package / "__init__.py").write_text(
        f"open({str(marker)!r}, 'w').write('the planted module ran')\n", encoding="utf-8")
    (package / "__main__.py").write_text("", encoding="utf-8")
    marker.unlink(missing_ok=True)
    # A child given no directory inherits its parent's; one given a relative
    # directory has it read against its parent's. ``typed_in`` stands for
    # the parent's directory, so the test process itself never sits in a
    # directory that holds a module named ``pip``.
    cwd = os.path.join(typed_in, kwargs.get("cwd") or "")
    done = _REAL_RUN(harmless, cwd=cwd, env=kwargs.get("env"),
                     capture_output=True, timeout=300.0, check=False)
    return marker.exists(), done.returncode


#: A function of another package that starts this interpreter, and the test
#: file of ITS package that plants a module and starts its launch. Driving it
#: from here would make core's tests import that package, and core's tests run
#: alone too. The entry is checked: the file exists and names the function.
_DRIVEN_IN_THEIR_OWN_PACKAGE = {
    "experiment.run_dead_code":
        "packages/hypergumbo-social/tests/test_social_launch_and_root.py",
}


def test_every_function_that_starts_this_interpreter_is_reached_by_a_command_below() -> None:
    reached = {name for _drive, functions in _COMMANDS.values() for name in functions}
    for name, test_file in _DRIVEN_IN_THEIR_OWN_PACKAGE.items():
        text = (REPO_ROOT / test_file).read_text(encoding="utf-8")
        assert name.split(".")[-1] in text and "planted" in text, (name, test_file)
    assert reached | set(_DRIVEN_IN_THEIR_OWN_PACKAGE) == _functions_naming_this_interpreter()
    assert not reached & set(_DRIVEN_IN_THEIR_OWN_PACKAGE)


@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_an_install_command_runs_no_module_of_the_directory_it_is_typed_in(
    command: str, launches: list[Launch], monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    drive, expected = _COMMANDS[command]
    drive(monkeypatch)
    capsys.readouterr()

    own = [launch for launch in launches if launch[1][0] == sys.executable]
    counts = {name: sum(1 for owner, _cmd, _kw in own if owner == name) for name in expected}
    assert counts == expected, [(owner, cmd) for owner, cmd, _kw in own]
    assert len(own) == sum(expected.values()), [(owner, cmd) for owner, cmd, _kw in own]

    checked: set[tuple[str, ...]] = set()
    ran_the_planted: list[tuple[str, list[str]]] = []
    for owner, cmd, kwargs in own:
        harmless, top = _harmless(cmd)
        key = (*harmless, str(kwargs.get("cwd")), str(sorted((kwargs.get("env") or {}).items())))
        if key in checked:
            continue
        checked.add(key)
        typed_in = tmp_path / f"typed_in_{len(checked)}"
        typed_in.mkdir()

        inherited = {k: v for k, v in kwargs.items() if k != "cwd"}
        inherited["env"] = {k: v for k, v in (kwargs.get("env") or os.environ).items()
                            if k != "PYTHONSAFEPATH"}
        ran, _rc = _planted_module_ran(cmd, inherited, typed_in)
        assert ran, f"reach: started with the directory inherited, {harmless} did not import the planted {top}"

        ran, returncode = _planted_module_ran(cmd, kwargs, typed_in)
        if ran:
            ran_the_planted.append((owner, cmd))
        elif importlib.util.find_spec(top) is not None:
            assert returncode == 0, f"{harmless} did not run the installed {top}"
    assert not ran_the_planted, "ran a module planted in the directory the command was typed in"


def test_the_scaffold_is_named_to_pip_by_an_absolute_path(
    launches: list[Launch], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """pip does not start in the caller's directory, so a relative path would name nothing there."""
    monkeypatch.chdir(tmp_path)
    spec = build_grammars.SOURCE_GRAMMARS[0]
    assert build_grammars.build_grammar(spec, Path("relative-build"), quiet=True) is True
    (_owner, cmd, _kwargs), = launches
    assert cmd[1:4] == ["-m", "pip", "install"]
    assert os.path.isabs(cmd[4])
    assert Path(cmd[4]).is_dir()
