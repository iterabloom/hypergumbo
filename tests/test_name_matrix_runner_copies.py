# SPDX-License-Identifier: AGPL-3.0-or-later
"""The name-resolution fixture's runner is the same text in every package that has it (WI-pahig).

A package's tests cannot import another package's, so ``_name_matrix_fixture_<package>.py``
is written once per language package (a module name of its own each, since
one pytest run may import all of them) and each copy carries the runner between
two markers. This test reads the files as text (it imports nothing of the
project) and fails when two copies differ, so a fix to the runner cannot land
in one package and be missed in another.
"""
# covers: packages/hypergumbo-lang-mainstream/tests/_name_matrix_fixture_mainstream.py
# covers: packages/hypergumbo-lang-common/tests/_name_matrix_fixture_common.py
# covers: packages/hypergumbo-lang-extended1/tests/_name_matrix_fixture_extended1.py
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BEGIN = "# --- RUNNER (identical in every package's copy) "
END = "# --- END RUNNER "


def _runner(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    assert text.count(BEGIN) == 1 and text.count(END) == 1, path
    return text[text.index(BEGIN):text.index(END)]


def test_every_copy_of_the_runner_is_the_same_text() -> None:
    copies = sorted(ROOT.glob("packages/*/tests/_name_matrix_fixture_*.py"))
    assert len(copies) >= 3, "fewer copies of the fixture found: the glob is wrong or the fixture moved"
    runners = {path.relative_to(ROOT).as_posix(): _runner(path) for path in copies}
    first_path, first = next(iter(runners.items()))
    differing = [path for path, text in runners.items() if text != first]
    assert not differing, f"runner differs from {first_path} in: {differing}"
