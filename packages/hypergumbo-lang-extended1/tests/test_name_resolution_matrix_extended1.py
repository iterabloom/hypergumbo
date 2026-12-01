# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which declaration a name means when two files declare it, per extended1 analyzer (WI-giroz).

``_name_matrix_fixture_extended1.py`` writes one small program per language: a helper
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

This package has no class fixture; ``NOT_COVERED`` names the analyzers of
this package's list that have no row here, each with its reason.
"""
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/ada.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/apex.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/asm.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/circom.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/d_lang.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/fennel.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/fish.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/gdscript.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/gleam.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/hack.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/haxe.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/janet.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/llvm_ir.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/luau.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/nim.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/odin.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/pascal.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/pony.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/solidity.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/tcl.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/v_lang.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/verilog.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/zig.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/symbol_resolution.py
from __future__ import annotations

from pathlib import Path

import pytest

import _name_matrix_fixture_extended1 as fx

SHAPES = [shape for shape, _, _ in fx.SHAPES]

ORDER = "order:right/decoy"

#: language -> cells, in the order of ``SHAPES``: import, own, bare.
MATRIX: dict[str, tuple[str, ...]] = {
    "ada": (ORDER, ORDER, "picked"),
    "apex": ("right", "right", "unresolved"),
    "asm": ("unresolved", "right", "unresolved"),
    "circom": ("right", "right", "picked"),
    "d_lang": ("right", "unresolved", "picked"),
    "fennel": (ORDER, ORDER, "picked"),
    "fish": (ORDER, ORDER, "picked"),
    "gdscript": ("no_edge", ORDER, "picked"),
    "gleam": (ORDER, ORDER, "picked"),
    "hack": ("unresolved", "right", "unresolved"),
    "haxe": ("unresolved", "right", "unresolved"),
    "janet": (ORDER, ORDER, "picked"),
    "llvm_ir": (ORDER, "right", "picked"),
    "luau": (ORDER, "right", "picked"),
    "nim": ("right", "right", "unresolved"),
    "odin": ("unresolved", ORDER, "picked"),
    "pascal": ("unresolved", "right", "unresolved"),
    "pony": ("right", "right", "unresolved"),
    "solidity": (ORDER, "right", "picked"),
    "tcl": ("unresolved", "right", "unresolved"),
    "v_lang": ("unresolved", ORDER, "picked"),
    "verilog": ("right", "right", "no_edge"),
    "zig": (ORDER, ORDER, "picked"),
}

#: language -> what scoped the choice behind each cell (``resolved_by``; ``-`` where no edge was resolved).
MARKS: dict[str, tuple[str, ...]] = {
    "ada": ("name", "name", "name"),
    "apex": ("qualified", "own_type", "-"),
    "asm": ("-", "same_file", "-"),
    "circom": ("import", "same_file", "name"),
    "d_lang": ("import|name", "-", "name"),
    "fennel": ("name", "name", "name"),
    "fish": ("name", "name", "name"),
    "gdscript": ("-", "name", "name"),
    "gleam": ("name", "name", "name"),
    "hack": ("-", "same_module", "-"),
    "haxe": ("-", "own_type", "-"),
    "janet": ("name", "name", "name"),
    "llvm_ir": ("name", "same_file", "name"),
    "luau": ("name", "same_file", "name"),
    "nim": ("import", "same_module", "-"),
    "odin": ("-", "name", "name"),
    "pascal": ("-", "same_module", "-"),
    "pony": ("qualified", "own_type", "-"),
    "solidity": ("name", "same_file", "name"),
    "tcl": ("-", "same_module", "-"),
    "v_lang": ("-", "name", "name"),
    "verilog": ("import", "lexical_scope", "-"),
    "zig": ("name", "name", "name"),
}

#: (language, shape) -> the cell with a third holder of the name, where it differs from ``MATRIX``.
THIRD: dict[tuple[str, str], str] = {}

#: Every guess of ``MATRIX`` and ``THIRD``, with the open item that owns it.
GUESSES: dict[tuple[str, str], str] = {
    ("ada", "import"): "WI-giroz",
    ("ada", "own"): "WI-giroz",
    ("ada", "bare"): "WI-giroz",
    ("circom", "bare"): "WI-giroz",
    ("d_lang", "bare"): "WI-giroz",
    ("fennel", "import"): "WI-giroz",
    ("fennel", "own"): "WI-giroz",
    ("fennel", "bare"): "WI-giroz",
    ("fish", "import"): "WI-giroz",
    ("fish", "own"): "WI-giroz",
    ("fish", "bare"): "WI-giroz",
    ("gdscript", "own"): "WI-giroz",
    ("gdscript", "bare"): "WI-giroz",
    ("gleam", "import"): "WI-giroz",
    ("gleam", "own"): "WI-giroz",
    ("gleam", "bare"): "WI-giroz",
    ("janet", "import"): "WI-giroz",
    ("janet", "own"): "WI-giroz",
    ("janet", "bare"): "WI-giroz",
    ("llvm_ir", "import"): "WI-giroz",
    ("llvm_ir", "bare"): "WI-giroz",
    ("luau", "import"): "WI-giroz",
    ("luau", "bare"): "WI-giroz",
    ("odin", "own"): "WI-giroz",
    ("odin", "bare"): "WI-giroz",
    ("solidity", "import"): "WI-giroz",
    ("solidity", "bare"): "WI-giroz",
    ("v_lang", "own"): "WI-giroz",
    ("v_lang", "bare"): "WI-giroz",
    ("zig", "import"): "WI-giroz",
    ("zig", "own"): "WI-giroz",
    ("zig", "bare"): "WI-giroz",
}

#: Declarations the analyzer gives no symbol: language -> ``{"<name>:<right|decoy>"}``.
NO_SYMBOL: dict[str, set[str]] = {}

#: Callers not written for a language (the shape does not exist there).
NOT_WRITTEN: dict[str, set[str]] = {}

#: Call-emitting analyzers of this package's list with no row, and why.
NOT_COVERED: dict[str, str] = {
    "agda": "it draws a dependency between definitions as a references edge, never a calls edge, and the "
            "fixture's runner reads calls edges only, so every cell would be no_edge whatever it resolved",
    "cobol": "neither COBOL's user-defined words nor tree-sitter-cobol accept an underscore (VIA_OWN. is an "
             "ERROR node), and the runner finds the callers and callees by the names via_own, local_fn, ...",
    "jsonnet": "every call edge starts at the file's node, not at the field or local that holds the call, and "
               "the runner reads only edges whose source is a declared caller named via_*",
    "lean": "it draws a dependency between definitions as a references edge, never a calls edge, and the "
            "fixture's runner reads calls edges only, so every cell would be no_edge whatever it resolved",
    "tlaplus": "it draws a dependency between operators as a references edge, never a calls edge, and the "
               "fixture's runner reads calls edges only, so every cell would be no_edge whatever it resolved",
    "wolfram": "an underscore in Wolfram Language is pattern syntax (local_fn is the pattern local with head "
               "fn), so no symbol can be named local_fn or via_*, which the runner matches by name",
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
