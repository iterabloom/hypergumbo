# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/catalog.py
"""The pass-id and language catalogues hold the linkers' values on the first
call of a process.

Linkers register when ``hypergumbo_core.cli`` imports their modules. A
catalogue that reads the linker registry without that import sees only the
analyzers in a process that has not imported the CLI (a script reading a
saved behavior map, a test run alone): ``validate_ir`` then judged every
linker pass id unknown on its first call and not on its second, as
``test_finalize.py::test_referential_integrity_extends_violations`` showed
when run by itself. The fresh process is a subprocess here (which gives no
coverage), and the same relations are asserted in this process."""
from __future__ import annotations

import os
import subprocess
import sys

from hypergumbo_core.catalog import (
    all_known_languages,
    all_known_pass_ids,
    all_linker_pass_ids,
)
from hypergumbo_core.linkers.registry import _LINKER_REGISTRY

_FIRST_CALL = """
from hypergumbo_core.catalog import all_known_languages, all_known_pass_ids, all_linker_pass_ids
first_ids, first_languages = all_known_pass_ids(), all_known_languages()
linker_ids = all_linker_pass_ids()
assert linker_ids, "no linker registered"
assert linker_ids <= first_ids, sorted(linker_ids - first_ids)[:5]
assert all_known_pass_ids() == first_ids
assert all_known_languages() == first_languages
print(len(first_ids), len(first_languages))
"""


def test_a_fresh_process_sees_the_linkers_on_its_first_call() -> None:
    done = subprocess.run(
        [sys.executable, "-c", _FIRST_CALL], capture_output=True, text=True,
        env=os.environ.copy(), timeout=300, check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]


def test_the_catalogues_hold_every_linkers_values() -> None:
    pass_ids = all_known_pass_ids()
    assert all_linker_pass_ids() <= pass_ids
    assert set(_LINKER_REGISTRY) <= pass_ids
    languages = all_known_languages()
    for linker in _LINKER_REGISTRY.values():
        assert set(linker.languages) <= languages
