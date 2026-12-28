# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/backend_selection.py
"""Every type backend the registry holds is in every list core keeps of them.

Core cannot import the optional backend packages, so it names the backends
by hand in several places: the names a survey's passes carry, the set that
keys the results cache, what ``--backend`` accepts, what ``install-backend``
installs, the install steps, the presence probes. A backend left off one of
them is not an error anywhere: the worst case is the cache key, where a run
with the backend on and a run with it off would share cached results.

The registry is the one list nobody keeps by hand (a backend is an analyzer
that declares the origin it emits), so each table is held to it. Each test
names its table, so a failure says which list to add the backend to.
"""
from __future__ import annotations

from pathlib import Path
from typing import Set

import pytest

from hypergumbo_core import backend_install, backend_presence, backend_selection, install_steps
from hypergumbo_core.analyze.registry import ensure_discovered, get_all_analyzers
from hypergumbo_core.commands import backends as backends_command


def _registered() -> Set[str]:
    """The pass ids of the type backends: the analyzers that declare an emitted origin."""
    ensure_discovered()
    return {a.name for a in get_all_analyzers() if a.emits_origin is not None}


def _flag(name: str) -> str:
    """A pass id as ``--backend`` and ``install-backend`` spell it."""
    return name.replace("_", "-")


def test_the_registry_holds_the_five_backends_this_file_was_written_for() -> None:
    """Reach: with no backend discovered every test below would pass on an empty set."""
    assert {"rust_analyzer", "scip_go", "scip_java", "scip_python", "scip_typescript"} <= _registered()


def test_backend_names_lists_every_registered_backend() -> None:
    assert set(backend_selection.BACKEND_NAMES) == _registered()


def test_the_cache_key_set_can_name_every_registered_backend(tmp_path: Path) -> None:
    """``resolved_backend_set`` with every backend switched on and present.

    A backend with no clause there is never in the results-cache key. One
    whose clause this test does not feed a probe answers from the machine,
    and the test then says so: give it its probe here.
    """
    environ = {f"HYPERGUMBO_{name.upper()}": "1" for name in _registered()}
    names = backend_selection.resolved_backend_set(
        repo_root=tmp_path, environ=environ,
        is_available=lambda: True, is_scip_python_available=lambda: True,
        is_scip_typescript_available=lambda: True, is_scip_go_available=lambda: True,
        is_scip_java_available=lambda: True,
    )
    assert set(names) == _registered()


def test_the_backend_flag_accepts_every_registered_backend() -> None:
    assert set(backends_command.BACKEND_CHOICES) - {"tree-sitter"} == {_flag(n) for n in _registered()}


def test_every_registered_backend_says_what_it_reads() -> None:
    assert set(backends_command._BACKEND_LANGUAGES) == {_flag(n) for n in _registered()}


def test_install_backend_knows_every_registered_backend() -> None:
    assert set(backend_install.BACKENDS) == {_flag(n) for n in _registered()}


@pytest.mark.parametrize("name", sorted(_registered()))
def test_every_registered_backend_has_install_steps_and_presence_probes(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """These three tables are dictionaries inside functions: a missing name is a KeyError."""
    monkeypatch.setenv("PATH", str(tmp_path))  # the probes find no program; they must still answer
    assert isinstance(install_steps.steps_by_hand(_flag(name)), str)
    assert isinstance(backend_presence.has_package(_flag(name)), bool)
    assert isinstance(backend_presence.has_program(_flag(name), repo_root=tmp_path), bool)
