# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which declaration a name means when two files declare it, per analyzer (WI-pahig).

``_name_matrix_fixture_mainstream.py`` writes one small program per language: a helper
made visible by an import, a function of the caller's own file with a namesake
elsewhere, and a call to a name nothing makes visible, each with a decoy in a
file read before or after the others. This module pins what each analyzer and
the shared passes make of it. Read the fixture's docstring for the program,
the arms and the cells.

``MATRIX`` is the behaviour MEASURED when a row was last edited, not a
statement that it is right. A cell that is a GUESS (``order:...``: the
destination depends on which file is read first; ``picked``: a name nothing
makes visible is bound anyway; ``decoy``: the wrong declaration) names its
open tracker item in ``GUESSES``. ``unresolved`` under ``bare`` is the right
answer where the language requires a name to be made visible.

HOW TO CHANGE IT. A fix moves a cell: the language's test fails and shows the
measured row. Edit the row and its marks, and delete the ``GUESSES`` entry
when the guess is gone (``test_every_guess_names_its_item`` fails until you
do). A cell may never move TO a guess without a tracker item of its own.

The reach assertion comes first: a cell is read only after the program's
declarations and callers are found in the map, so a missing symbol cannot pass
for ``unresolved``.

The mainstream languages with classes are in ``test_call_resolution_matrix.py``;
``NOT_COVERED`` names the call-emitting analyzers of this package that neither
fixture has a row for, each with its reason.
"""
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/bash.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/c.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cmake.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/make.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/powershell.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/sql.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/symbol_resolution.py
from __future__ import annotations

from pathlib import Path

import pytest

import _name_matrix_fixture_mainstream as fx

SHAPES = [shape for shape, _, _ in fx.SHAPES]

#: language -> cells, in the order of ``SHAPES``: import, own, bare.
MATRIX: dict[str, tuple[str, ...]] = {
    "bash": ("unresolved", "right", "unresolved"),
    "c": ("right", "right", "right"),
    "cmake": ("right", "right", "unresolved"),
    "makefile": ("right", "right", "unresolved"),
    "powershell": ("unresolved", "right", "unresolved"),
    "sql": ("right", "right", "right"),
}

#: language -> what scoped the choice behind each cell (``resolved_by``; ``-`` where no edge was resolved).
MARKS: dict[str, tuple[str, ...]] = {
    "bash": ("-", "same_file", "-"),
    "c": ("name", "same_file", "name"),
    "cmake": ("import", "same_file", "-"),
    "makefile": ("import", "same_file", "-"),
    "powershell": ("-", "same_file", "-"),
    "sql": ("same_module", "same_file", "same_module"),
}

#: (language, shape) -> the cell with a third holder of the name, where it differs from ``MATRIX``.
THIRD: dict[tuple[str, str], str] = {
    # The spare's ``helper(integer)`` is an overload: two holders, nothing in
    # the caller's file chooses (argument types are not read).
    ("sql", "import"): "unresolved",
    ("sql", "bare"): "unresolved",
}

#: Every guess of ``MATRIX`` and ``THIRD``, with the open item that owns it.
GUESSES: dict[tuple[str, str], str] = {
}

#: Declarations the analyzer gives no symbol: language -> ``{"<name>:<right|decoy>"}``.
NO_SYMBOL: dict[str, set[str]] = {}

#: Callers not written for a language (the shape does not exist there).
NOT_WRITTEN: dict[str, set[str]] = {}

#: Call-emitting analyzers of this package with a row in neither fixture, and why.
NOT_COVERED: dict[str, str] = {
    "jupyter": "a notebook's cells are Python read through the Python analyzer; it has no second file form "
               "of its own to hold a decoy",
}


def _is_guess(cell: str) -> bool:
    return cell.startswith("order:") or cell == "picked" or "decoy" in cell


def test_the_tables_cover_every_language_and_shape() -> None:
    for table in (MATRIX, MARKS):
        assert set(table) == set(fx.LANGS)
        assert all(len(row) == len(SHAPES) for row in table.values())
    assert not set(NOT_COVERED) & set(fx.LANGS)


@pytest.mark.parametrize("lang", sorted(fx.LANGS))
def test_the_language_is_as_measured(lang: str, tmp_path: Path) -> None:
    """One measurement (four surveys), three readings, reach first."""
    got = fx.measure(tmp_path, lang)

    # Reach: the callers and both declarations of each callee have symbols.
    assert got.absent_callers == NOT_WRITTEN.get(lang, set()), lang
    assert got.missing == NO_SYMBOL.get(lang, set()), lang

    row = tuple(got.cells[shape] for shape in SHAPES)
    assert row == MATRIX[lang], (
        f"{lang}: the measured row differs from the table. If a fix moved a cell, edit the row "
        f"(and GUESSES when a guess is gone). Measured: {dict(zip(SHAPES, row, strict=True))}"
    )
    marks = tuple(got.marks[shape] for shape in SHAPES)
    assert marks == MARKS[lang], f"{lang}: measured marks: {dict(zip(SHAPES, marks, strict=True))}"

    moved = {shape: got.third[shape] for shape in SHAPES if got.third[shape] != got.cells[shape]}
    listed = {shape: cell for (language, shape), cell in THIRD.items() if language == lang}
    assert moved == listed, f"{lang}: cells a third holder moved: {moved}"


def test_every_guess_names_its_item() -> None:
    guesses = {(lang, shape) for lang, row in MATRIX.items()
               for shape, cell in zip(SHAPES, row, strict=True) if _is_guess(cell)}
    guesses |= {key for key, cell in THIRD.items() if _is_guess(cell)}
    assert guesses == set(GUESSES)


def test_a_mark_stands_only_behind_a_bound_edge() -> None:
    for lang, row in MATRIX.items():
        for cell, mark in zip(row, MARKS[lang], strict=True):
            if cell in ("unresolved", "no_edge", "n/a"):
                assert mark == "-", (lang, cell, mark)
