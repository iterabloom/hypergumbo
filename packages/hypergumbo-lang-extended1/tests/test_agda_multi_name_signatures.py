# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/agda.py
"""``t f : B`` declares two functions, ``t`` and ``f``.

A type signature may name several declarations of one type. The analyzer
emitted ONE function named ``t f`` (a name with a space in it), so neither
``t`` nor ``f`` existed for a reference to bind, and the clauses ``t = ...``
and ``f = ...`` found no declaration to anchor their references on. The same
shape in a ``data`` body declares several constructors, in a ``postulate``
several postulates, and ``field x y : B`` several fields (only ``x`` was
emitted). (history: WI-joful-ropar, stable-id scheme v21)
"""
from pathlib import Path

from hypergumbo_lang_extended1.agda import analyze_agda

SOURCE = """\
module M where

data B : Set where
  tt ff : B

t f : B
t = tt
f = ff

g : B
g = t

record R : Set where
  field
    x y : B

postulate
  p q : B
"""


def _result(tmp_path: Path):
    (tmp_path / "M.agda").write_text(SOURCE)
    return analyze_agda(tmp_path)


def test_each_name_of_a_signature_is_a_function(tmp_path: Path) -> None:
    syms = _result(tmp_path).symbols
    functions = sorted((s.name, s.span.start_line) for s in syms if s.kind == "function")
    assert functions == [
        ("f", 6), ("ff", 4), ("g", 10), ("p", 18), ("q", 18), ("t", 6), ("tt", 4),
    ]
    by_name = {s.name: s for s in syms if s.kind == "function"}
    # Control: a one-name signature is as it was.
    assert by_name["g"].signature == ": B"
    assert by_name["t"].signature == by_name["f"].signature == ": B"
    assert by_name["tt"].meta == {"is_constructor": True}
    assert by_name["q"].meta == {"is_postulate": True}
    assert len({s.stable_id for s in by_name.values()}) == len(by_name)
    assert len({s.id for s in by_name.values()}) == len(by_name)


def test_each_name_of_a_field_signature_is_a_field(tmp_path: Path) -> None:
    fields = sorted(s.name for s in _result(tmp_path).symbols if s.kind == "field")
    assert fields == ["R.x", "R.y"]


def test_clauses_and_signatures_reference_from_their_own_name(tmp_path: Path) -> None:
    result = _result(tmp_path)
    by_id = {s.id: s.name for s in result.symbols}
    refs = sorted(
        (by_id[e.src], by_id[e.dst]) for e in result.edges
        if e.edge_type == "references" and e.src in by_id and e.dst in by_id
    )
    # The clauses ``t = tt`` / ``f = ff``, and the shared signature's ``B``
    # for both names. Control: ``g``'s clause and signature.
    assert ("t", "tt") in refs and ("f", "ff") in refs
    assert ("t", "B") in refs and ("f", "B") in refs
    assert ("g", "t") in refs and ("g", "B") in refs


def test_a_misread_signature_keeps_its_one_name(tmp_path: Path) -> None:
    """A ``field app : ∀ i → ...`` the grammar misreads (agda-stdlib's
    Data/Vec/Relation/Binary/Pointwise/Extensional.agda, cut to the lines that
    keep the misread) gives one ``signature`` whose field names are ``:``,
    ``∀``, ``i``, ``→``, ... It does not become a run of symbols: the
    signature keeps the one name it always had."""
    (tmp_path / "E.agda").write_text(
        "import Relation.Nullary.Decidable as Dec\n"
        "                 where\n"
        "  constructor ext\n"
        "  field app : ∀ i → lookup xs i \u223c lookup ys i\n"
        "head : ∀ {_\u223c_ : REL A B \u2113} {n x y xs} {ys : Vec B n} →\n"
        "       Pointwise _\u223c_ (x ∷ xs) (y ∷ ys) → x \u223c y\n"
    )
    fields = [s.name for s in analyze_agda(tmp_path).symbols if s.kind == "field"]
    # Reach: the misread signature is emitted (as one field, as before).
    assert len(fields) == 1, fields


def test_a_dash_line_read_as_a_name_is_no_symbol(tmp_path: Path) -> None:
    """A dash-line comment the grammar reads as a name atom of the next
    signature (agda-stdlib's Data/List/Zipper/Properties.agda, cut to the
    lines that keep the misread): no function named ``----...``. The one
    function keeps the name it always had, the whole misread text (a
    misparse of its own, not this rule's)."""
    (tmp_path / "Z.agda").write_text(
        "  using (reverse-++; unfold-reverse; ++-assoc; reverse-involutive; map-++\n"
        "        ; reverse-map; foldr-++; reverse-foldr)\n"
        "  using (Zipper; toList; left; right; mkZipper; reverse; _ˡ++_; _ʳ++_\n"
        "        ; _++ˡ_; _++ʳ_; map; foldr)\n"
        + "-" * 72 + "\n"
        " toList-ˡ++ : ∀ xs (zp : Zipper A) → toList (xs ˡ++ zp) ≡ xs List.++ toList zp\n"
    )
    functions = [s.name for s in analyze_agda(tmp_path).symbols if s.kind == "function"]
    assert len(functions) == 1, functions
    assert "-" * 72 not in functions
