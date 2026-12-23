# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every analyzer of this package that lets its passes run in forked workers
(``keeps_no_pass_state`` or ``declares_pass1_state``) gives its serial
output with three workers, on the trees its own unit tests write
(``hypergumbo_core.parallel_parity``). An analyzer that later starts to
keep state between files fails here, not on a large codebase."""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core import parallel_parity

PACKAGE = "hypergumbo_lang_mainstream"

OPTED_IN = [
    cls for cls in parallel_parity.tree_sitter_analyzers()
    if cls.__module__.startswith(PACKAGE + ".") and parallel_parity.opted_in(cls)
]


def test_the_package_has_analyzers_that_opt_in() -> None:
    assert OPTED_IN


@pytest.mark.parametrize("cls", OPTED_IN, ids=lambda cls: cls.__name__)
def test_forked_passes_give_the_serial_output(cls: type, tmp_path: Path) -> None:
    files = parallel_parity.test_files_of(cls)
    assert sum(parallel_parity.harvest(t, tmp_path) for t in files)
    report = parallel_parity.check(cls, tmp_path, (3,), name=cls.__name__)
    assert report.verdict == "same", report.describe()
