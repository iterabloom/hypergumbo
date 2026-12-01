# SPDX-License-Identifier: AGPL-3.0-or-later
"""Haskell: the import evidence handed to the shared lookup is a module's FILE (ADR-0064).

The lookup matches a hint against a holder's path. The analyzer handed it the
module NAME (``Data.Map``, dots), which matches no path, so a call to a name
two files declare stayed unresolved even when a qualifier or an import list
said which, and the caller's own namesake could take a qualified call. Module
``A.B.C`` is ``A/B/C.hs``: a qualifier (through an ``as`` alias) is the one
``path_hint``; a bare name's import scope (an import list naming it, an open
import, a ``hiding`` list not naming it) is the ``path_hints``.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_common.haskell import analyze_haskell

_TWO = {
    "Views/Status.hs": "module Views.Status (update, other) where\n\nupdate :: Int -> Int\nupdate x = x + 1\n\n"
                       "other :: Int -> Int\nother x = x\n",
    "Decoy.hs": "module Decoy (update, other) where\n\nupdate :: Int -> Int\nupdate x = x + 2\n\n"
                "other :: Int -> Int\nother x = x\n",
}


def _calls(root: Path, main: str, **extra: str) -> list:
    for rel, text in {**_TWO, **extra, "Main.hs": main}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return [e for e in analyze_haskell(root).edges
            if e.edge_type == "calls" and ":run:" in e.src and ":update:" in e.dst]


def _main(imports: str, call: str, own: str = "") -> str:
    return f"module Main where\n\n{imports}\n\n{own}run :: Int -> Int\nrun x = {call} x\n"


def test_a_call_through_an_alias_reaches_the_named_module(tmp_path: Path) -> None:
    (edge,) = _calls(tmp_path, _main("import qualified Views.Status as S", "S.update"))
    assert "Views/Status.hs" in edge.dst
    assert edge.resolved_by == "import"


def test_a_call_written_with_the_full_module_name_reaches_it(tmp_path: Path) -> None:
    (edge,) = _calls(tmp_path, _main("import qualified Views.Status", "Views.Status.update"))
    assert "Views/Status.hs" in edge.dst
    assert edge.resolved_by == "import"


def test_a_qualifier_is_never_overruled_by_the_callers_own_namesake(tmp_path: Path) -> None:
    own = "update :: Int -> Int\nupdate x = x\n\n"
    edges = _calls(tmp_path, _main("import qualified Elsewhere as E", "E.update", own))
    assert edges and all(e.is_resolved is False for e in edges)


def test_an_import_list_naming_the_name_chooses_its_module(tmp_path: Path) -> None:
    (edge,) = _calls(tmp_path, _main("import Views.Status (update)", "update"))
    assert "Views/Status.hs" in edge.dst
    assert edge.resolved_by == "import"


def test_an_open_import_chooses_its_module(tmp_path: Path) -> None:
    (edge,) = _calls(tmp_path, _main("import Views.Status", "update"))
    assert "Views/Status.hs" in edge.dst
    assert edge.resolved_by == "import"


def test_a_list_that_does_not_name_it_brings_no_evidence(tmp_path: Path) -> None:
    (edge,) = _calls(tmp_path, _main("import Views.Status (other)", "update"))
    assert edge.is_resolved is False


def test_a_hiding_list_naming_it_brings_no_evidence(tmp_path: Path) -> None:
    (edge,) = _calls(tmp_path, _main("import Views.Status hiding (update)", "update"))
    assert edge.is_resolved is False


def test_the_callers_own_declaration_beats_an_import_that_does_not_bring_it(tmp_path: Path) -> None:
    own = "update :: Int -> Int\nupdate x = x\n\n"
    (edge,) = _calls(tmp_path, _main("import Views.Status (other)", "update", own))
    assert edge.dst.startswith("haskell:Main.hs:")
    assert edge.resolved_by == "same_file"


def test_a_name_one_file_declares_binds_whatever_the_imports_say(tmp_path: Path) -> None:
    """The scope only chooses among several declarations: one binds as before."""
    for rel in ("Unrelated.hs",):
        (tmp_path / rel).write_text("module Unrelated (only) where\n\nonly :: Int -> Int\nonly x = x\n")
    (tmp_path / "Main.hs").write_text(_main("import Views.Status", "only"))
    (edge,) = [e for e in analyze_haskell(tmp_path).edges if e.edge_type == "calls" and ":only:" in e.dst]
    assert edge.dst.startswith("haskell:Unrelated.hs:")
    assert edge.resolved_by == "name"
    assert edge.resolution_score == 1.0


def test_a_qualified_class_reaches_the_named_module(tmp_path: Path) -> None:
    shape = "module {m} (Shape(..)) where\n\nclass Shape a where\n  area :: a -> Int\n"
    (tmp_path / "Geo").mkdir()
    (tmp_path / "Geo" / "Shapes.hs").write_text(shape.format(m="Geo.Shapes"))
    (tmp_path / "Other.hs").write_text(shape.format(m="Other"))
    (tmp_path / "Main.hs").write_text(
        "module Main where\n\nimport qualified Geo.Shapes as S\n\ndata Box = Box\n\n"
        "instance S.Shape Box where\n  area _ = 1\n"
    )
    (edge,) = [e for e in analyze_haskell(tmp_path).edges if e.edge_type == "implements"]
    assert "Geo/Shapes.hs" in edge.dst
