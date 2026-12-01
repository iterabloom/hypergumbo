# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which declaration a name means when two files declare it, per analyzer (WI-pahig).

``_name_matrix_fixture_common.py`` writes one small program per language: a helper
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

The languages with classes are in the mainstream package's
``test_call_resolution_matrix.py``; ``NOT_COVERED`` names the analyzers of
this package's list that have no row here, each with its reason.
"""
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/clojure.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/commonlisp.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/cuda.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/dart.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/elixir.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/elm.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/erlang.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/fortran.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/fsharp.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/glsl.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/haskell.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/hlsl.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/julia.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/matlab.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/nix.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/ocaml.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/purescript.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/r_lang.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/racket.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/robot.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/scheme.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/starlark.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/wgsl.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/symbol_resolution.py
from __future__ import annotations

from pathlib import Path

import pytest

import _name_matrix_fixture_common as fx

SHAPES = [shape for shape, _, _ in fx.SHAPES]

#: language -> cells, in the order of ``SHAPES``: import, own, bare.
MATRIX: dict[str, tuple[str, ...]] = {
    "clojure": ("right", "right", "unresolved"),
    "commonlisp": ("order:right/decoy", "order:right/decoy", "picked"),
    "cuda": ("unresolved", "right", "unresolved"),
    "dart": ("order:right/decoy", "order:right/decoy", "picked"),
    "elixir": ("right", "right", "unresolved"),
    "elm": ("order:right/decoy", "order:right/decoy", "picked"),
    "erlang": ("right", "right", "unresolved"),
    "fortran": ("order:right/decoy", "order:right/decoy", "picked"),
    "fsharp": ("order:right/decoy", "right", "picked"),
    "glsl": ("unresolved", "right", "unresolved"),
    "haskell": ("order:right/decoy", "order:right/decoy", "picked"),
    "hlsl": ("right", "order:right/decoy", "picked"),
    "julia": ("order:right/decoy", "right", "picked"),
    "matlab": ("order:right/decoy", "order:right/decoy", "picked"),
    "nix": ("order:right/decoy", "order:right/decoy", "picked"),
    "ocaml": ("right", "right", "unresolved"),
    "purescript": ("unresolved", "right", "unresolved"),
    "r_lang": ("right", "right", "unresolved"),
    "racket": ("order:right/decoy", "order:right/decoy", "picked"),
    "robot": ("right", "right", "unresolved"),
    "scheme": ("order:right/decoy", "order:right/decoy", "picked"),
    "starlark": ("order:right/decoy", "order:right/decoy", "picked"),
    "wgsl": ("n/a", "order:right/decoy", "picked"),
}

#: language -> what scoped the choice behind each cell (``resolved_by``; ``-`` where no edge was resolved).
MARKS: dict[str, tuple[str, ...]] = {
    "clojure": ("import", "same_module", "-"),
    "commonlisp": ("name", "name", "name"),
    "cuda": ("-", "same_file", "-"),
    "dart": ("name", "name", "name"),
    "elixir": ("import", "same_module", "-"),
    "elm": ("name", "name", "name"),
    "erlang": ("import", "same_module", "-"),
    "fortran": ("name", "name", "name"),
    "fsharp": ("name", "lexical_scope", "name"),
    "glsl": ("-", "same_file", "-"),
    "haskell": ("name", "name", "name"),
    "hlsl": ("name", "name", "name"),
    "julia": ("name", "same_file", "name"),
    "matlab": ("name", "name", "name"),
    "nix": ("name", "name", "name"),
    "ocaml": ("import", "lexical_scope", "-"),
    "purescript": ("-", "same_module", "-"),
    "r_lang": ("import", "same_file", "-"),
    "racket": ("name", "name", "name"),
    "robot": ("import", "same_file", "-"),
    "scheme": ("name", "name", "name"),
    "starlark": ("name", "name", "name"),
    "wgsl": ("-", "name", "name"),
}

#: (language, shape) -> the cell with a third holder of the name, where it differs from ``MATRIX``.
THIRD: dict[tuple[str, str], str] = {
    ("matlab", "import"): "order:?/decoy",
}

#: Every guess of ``MATRIX`` and ``THIRD``, with the open item that owns it.
GUESSES: dict[tuple[str, str], str] = {
    ("commonlisp", "import"): "WI-bujih",
    ("commonlisp", "own"): "WI-bujih",
    ("commonlisp", "bare"): "WI-bujih",
    ("dart", "import"): "WI-bujih",
    ("dart", "own"): "WI-bujih",
    ("dart", "bare"): "WI-bujih",
    ("elm", "import"): "WI-bujih",
    ("elm", "own"): "WI-bujih",
    ("elm", "bare"): "WI-bujih",
    ("fortran", "import"): "WI-bujih",
    ("fortran", "own"): "WI-bujih",
    ("fortran", "bare"): "WI-bujih",
    ("fsharp", "import"): "WI-bujih",
    ("fsharp", "bare"): "WI-bujih",
    ("haskell", "import"): "WI-bujih",
    ("haskell", "own"): "WI-bujih",
    ("haskell", "bare"): "WI-bujih",
    ("hlsl", "own"): "WI-bujih",
    ("hlsl", "bare"): "WI-bujih",
    ("julia", "import"): "WI-bujih",
    ("julia", "bare"): "WI-bujih",
    ("matlab", "import"): "WI-bujih",
    ("matlab", "own"): "WI-bujih",
    ("matlab", "bare"): "WI-bujih",
    ("nix", "import"): "WI-bujih",
    ("nix", "own"): "WI-bujih",
    ("nix", "bare"): "WI-bujih",
    ("racket", "import"): "WI-bujih",
    ("racket", "own"): "WI-bujih",
    ("racket", "bare"): "WI-bujih",
    ("scheme", "import"): "WI-bujih",
    ("scheme", "own"): "WI-bujih",
    ("scheme", "bare"): "WI-bujih",
    ("starlark", "import"): "WI-bujih",
    ("starlark", "own"): "WI-bujih",
    ("starlark", "bare"): "WI-bujih",
    ("wgsl", "own"): "WI-bujih",
    ("wgsl", "bare"): "WI-bujih",
}

#: Declarations the analyzer gives no symbol: language -> ``{"<name>:<right|decoy>"}``.
NO_SYMBOL: dict[str, set[str]] = {}

#: Callers not written for a language (the shape does not exist there).
NOT_WRITTEN: dict[str, set[str]] = {
    # WGSL has no import: a module is one shader source, so a call to another
    # file's function cannot be made visible and ``via_import`` would be ``via_bare``.
    "wgsl": {"via_import"},
}

#: Analyzers of this package's list with no row, and why.
NOT_COVERED: dict[str, str] = {}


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
