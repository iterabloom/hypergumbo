# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/haskell.py
"""An instance whose type is applied or bracketed is named with that type.

``instance Yesod (App a)`` and ``instance Yesod [Foo]`` were both named by the
class alone (``Yesod``): the second instance of one class in a file was
dropped as a duplicate name, and with the class declared in the same file
none was emitted at all (the class holds the name). The instance is now named
``Yesod (App a)``, its type patterns written layout-free, and an instance
whose first pattern is a bare type keeps the name it had (``Yesod Foo``).
(history: WI-kovoj-lurit, stable-id scheme v21)
"""
from pathlib import Path

from hypergumbo_lang_common.haskell import analyze_haskell


def _instances(tmp_path: Path, source: str, name: str = "Foo.hs") -> dict:
    (tmp_path / name).write_text(source)
    return {
        s.name: s for s in analyze_haskell(tmp_path).symbols if s.kind == "instance"
    }


SAME_FILE_CLASS = """\
module Foo where

class Yesod a where
  ymethod :: a -> Int

data App a = App a
data Foo = Foo

instance Yesod (App a) where
  ymethod _ = 1

instance Yesod [Foo] where
  ymethod _ = 2

instance Yesod Foo where
  ymethod _ = 3

instance Yesod (Maybe Foo) where
  ymethod _ = 4
"""


def test_applied_instances_are_named_with_their_type(tmp_path: Path) -> None:
    inst = _instances(tmp_path, SAME_FILE_CLASS)
    assert set(inst) == {
        "Yesod (App a)", "Yesod [Foo]", "Yesod Foo", "Yesod (Maybe Foo)",
    }
    assert inst["Yesod (App a)"].span.start_line == 9
    assert inst["Yesod (Maybe Foo)"].meta == {"base_classes": ["Yesod"]}
    assert len({s.stable_id for s in inst.values()}) == 4


def test_each_applied_instance_implements_its_class(tmp_path: Path) -> None:
    (tmp_path / "Foo.hs").write_text(SAME_FILE_CLASS)
    result = analyze_haskell(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    implements = sorted(
        by_id[e.src].name for e in result.edges
        if e.edge_type == "implements" and by_id.get(e.dst) and by_id[e.dst].name == "Yesod"
    )
    assert implements == [
        "Yesod (App a)", "Yesod (Maybe Foo)", "Yesod Foo", "Yesod [Foo]",
    ]


def test_the_name_is_layout_free(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    spaced = _instances(
        tmp_path / "a",
        "module Foo where\nimport Cls\ninstance Yesod ( App   a ) where\n"
        "  ymethod _ = 1\ninstance Yesod [ {- list -} Foo ] where\n  ymethod _ = 2\n",
    )
    tight = _instances(
        tmp_path / "b",
        "module Foo where\nimport Cls\ninstance Yesod (App a) where\n"
        "  ymethod _ = 1\ninstance Yesod [Foo] where\n  ymethod _ = 2\n",
    )
    assert set(spaced) == set(tight) == {"Yesod (App a)", "Yesod [Foo]"}
    assert {n: s.stable_id for n, s in spaced.items()} == {
        n: s.stable_id for n, s in tight.items()
    }


def test_multi_parameter_heads(tmp_path: Path) -> None:
    inst = _instances(
        tmp_path,
        "module Foo where\nimport Cls\n"
        "instance MonadState s (StateT s m) where\n  get = undefined\n"
        "instance RenderMessage App FormMessage where\n  renderMessage = undefined\n",
    )
    # A variable first: the patterns name it. Control: a bare type first
    # keeps the name it always had (the first bare type).
    assert set(inst) == {"MonadState s (StateT s m)", "RenderMessage App"}


def test_applied_standalone_deriving_instance(tmp_path: Path) -> None:
    inst = _instances(
        tmp_path,
        "module Foo where\nimport Cls\ndata R a = R a\n"
        "deriving instance Eq (R Int)\n"
        "instance Eq (R Bool) where\n  _ == _ = True\n",
    )
    assert set(inst) == {"Eq (R Int)", "Eq (R Bool)"}
    assert inst["Eq (R Int)"].span.start_line == 4


def test_type_level_operators_and_ticks_keep_their_tokens(tmp_path: Path) -> None:
    """A promoted list and a primed type name stay two names; an operator is
    one token. (Their stable ids are not asserted: the id formula writes the
    name through core's ``layout_free``, which spaces ``Context '[]`` and
    ``Context' []`` alike, so these two tie before the occurrence split.)"""
    inst = _instances(
        tmp_path,
        "module Foo where\nimport Cls\n"
        "instance Show (Context '[]) where\n  show _ = \"\"\n"
        "instance Show (Context' []) where\n  show _ = \"\"\n"
        "instance HasServer (a :<|> b) ctx where\n  route = undefined\n",
    )
    assert set(inst) == {
        "Show (Context '[])", "Show (Context' [])", "HasServer (a :<|> b) ctx",
    }
