# SPDX-License-Identifier: AGPL-3.0-or-later
"""This package's conftest restores the environment after each test, too.

The repository-root ``conftest.py`` holds ``_hg_environment_restored_after_test``
(``tests/test_environment_restored_after_each_test.py`` proves that one). A run
of this package's tests alone does not load it: this package's
``pyproject.toml`` has a ``[tool.pytest.ini_options]`` table, so pytest stops
looking for conftest files at ``packages/hypergumbo-core``. That is the shape of
the per-package CI job, of ``scripts/check-package-coverage`` and of the
each-package-alone step of ``scripts/prepr``. In such a run a test that calls
``main(["--backend", ...])`` in-process left its backend variable set for
every later test of its xdist worker: with ``HYPERGUMBO_SCIP_TYPESCRIPT=1``
left behind and the indexer installed, the substrate ratchet of
``test_validation_report_empty.py`` analysed its corpus with the backend on.

This module has NO fixture of its own that restores the environment, on
purpose. The tests below change it and return. The module-scoped probe's
teardown runs after the last test of this module on this worker -- after every
function-scoped teardown, the conftest's included -- and fails if anything
they set is still there. Remove the fixture from this package's conftest and
this module errors in a run of this package alone.
"""

# covers: packages/hypergumbo-core/tests/conftest.py
from __future__ import annotations

import os
from typing import Iterator
from unittest.mock import patch

import pytest

from hypergumbo_core.backend_selection import (
    RUST_ANALYZER_ENV_VAR,
    SCIP_GO_ENV_VAR,
    SCIP_JAVA_ENV_VAR,
    SCIP_PYTHON_ENV_VAR,
    SCIP_TYPESCRIPT_ENV_VAR,
)
from hypergumbo_core.cli import main

_SET_HERE = ("HG_PACKAGE_LEAK_PROBE_SET", RUST_ANALYZER_ENV_VAR, SCIP_PYTHON_ENV_VAR,
             SCIP_TYPESCRIPT_ENV_VAR, SCIP_GO_ENV_VAR, SCIP_JAVA_ENV_VAR)


@pytest.fixture(scope="module")
def _probe_after_module() -> Iterator[None]:
    # Read here, not at import: the conftest's session fixture has set its own by now.
    before = {name: os.environ.get(name) for name in _SET_HERE}
    yield
    after = {name: os.environ.get(name) for name in _SET_HERE}
    assert after == before, f"the environment leaked past its test: {after} != {before}"


@pytest.mark.usefixtures("_probe_after_module")
def test_a_test_that_sets_a_variable_and_returns() -> None:
    os.environ["HG_PACKAGE_LEAK_PROBE_SET"] = "1"


@pytest.mark.usefixtures("_probe_after_module")
def test_the_backend_flag_called_in_process() -> None:
    """``--backend tree-sitter`` writes an explicit off for every opt-in
    backend, for the rest of the process."""
    with patch("hypergumbo_core.cli.cmd_cache_status", return_value=0):
        assert main(["--backend", "tree-sitter", "cache-status", "--quiet"]) == 0
    assert os.environ.get(SCIP_TYPESCRIPT_ENV_VAR) == "0"
    assert os.environ.get(SCIP_JAVA_ENV_VAR) == "0"
    assert os.environ.get(SCIP_GO_ENV_VAR) == "0"


def test_the_fixture_is_this_packages_own() -> None:
    """A run from the repository root would be covered by the root conftest
    whether or not this package had the fixture: pin where it is defined."""
    conftest = (os.path.join(os.path.dirname(__file__), "conftest.py"))
    with open(conftest, encoding="utf-8") as handle:
        assert "def _hg_environment_restored_after_test(" in handle.read()


def test_the_scip_typescript_backend_is_off_unless_a_test_asks() -> None:
    """The conftest pins the default-on backend off, so no test's result
    depends on whether this machine has the binary."""
    assert os.environ.get(SCIP_TYPESCRIPT_ENV_VAR) == "0"


def test_the_scip_go_backend_is_off_unless_a_test_asks() -> None:
    assert os.environ.get(SCIP_GO_ENV_VAR) == "0"
