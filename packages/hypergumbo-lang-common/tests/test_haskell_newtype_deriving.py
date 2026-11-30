# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/haskell.py
"""A ``newtype`` and a standalone ``deriving instance`` are declarations too.

``newtype N = N Int`` declares a type exactly as ``data`` does (one
constructor, one field), and ``deriving instance Eq Foo`` declares an instance
exactly as ``instance Eq Foo where`` does, only with a compiler-written body.
Both used to emit nothing. (history: WI-kovoj-lurit, the no-bump half)
"""
from pathlib import Path

from hypergumbo_lang_common.haskell import analyze_haskell

SOURCE = """\
module Foo where

class Yesod a where
  ymethod :: a -> Int

data Foo = Foo deriving (Show, Eq)
newtype N = N Int deriving Show
newtype R a = R { unR :: a }
  deriving stock (Eq)

instance Yesod Foo where
  ymethod _ = 3

deriving instance Ord Foo
deriving stock instance Yesod N
deriving newtype instance Num N
"""


def _symbols(tmp_path: Path, source: str = SOURCE) -> list:
    (tmp_path / "Foo.hs").write_text(source)
    return analyze_haskell(tmp_path).symbols


def _by(symbols: list, kind: str) -> dict:
    return {s.name: s for s in symbols if s.kind == kind}


def test_newtype_is_a_data_symbol(tmp_path: Path) -> None:
    data = _by(_symbols(tmp_path), "data")
    # Control: a ``data`` declaration was always a symbol.
    assert "Foo" in data
    assert {"N", "R"} <= set(data)
    assert data["N"].span.start_line == 7
    assert data["R"].span.start_line == 8
    assert data["R"].span.end_line == 9
    assert data["N"].qualified_name == "Foo.N"
    assert data["N"].stable_id and data["N"].stable_id != data["R"].stable_id


def test_standalone_deriving_instance_is_an_instance(tmp_path: Path) -> None:
    instances = _by(_symbols(tmp_path), "instance")
    # Control: the ordinary instance keeps its name.
    assert "Yesod Foo" in instances
    assert {"Ord Foo", "Yesod N", "Num N"} <= set(instances)
    assert instances["Ord Foo"].span.start_line == 14
    # The deriving strategy is not part of the head: the class is read.
    assert instances["Yesod N"].meta == {"base_classes": ["Yesod"]}
    assert instances["Num N"].meta == {"base_classes": ["Num"]}


def test_deriving_instance_implements_its_class(tmp_path: Path) -> None:
    (tmp_path / "Foo.hs").write_text(SOURCE)
    result = analyze_haskell(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    implements = {
        (by_id[e.src].name, by_id[e.dst].name)
        for e in result.edges
        if e.edge_type == "implements" and e.src in by_id and e.dst in by_id
    }
    # Control: the ordinary instance's edge.
    assert ("Yesod Foo", "Yesod") in implements
    assert ("Yesod N", "Yesod") in implements


def test_applied_deriving_instance_never_displaces_an_instance(
    tmp_path: Path,
) -> None:
    # A deriving instance whose type is applied would be named by its class
    # alone, the name an applied ``instance`` below it already holds: it must
    # not take that name (and drop the instance) before the instance's name
    # carries its type.
    source = """\
module Foo where

import Cls

data App a = App a

deriving instance Yesod (App Int)

instance Yesod (App a) where
  ymethod _ = 1
"""
    instances = [s for s in _symbols(tmp_path, source) if s.kind == "instance"]
    assert [(s.name, s.span.start_line) for s in instances] == [("Yesod", 9)]
