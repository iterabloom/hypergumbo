# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/scala.py
"""An import written inside a block binds its names in that block.

Scala scopes an ``import`` to the block, class or object body that holds it.
The analyzer kept one import table per file, filled in walk order, so two
methods that imported one name from two places shared whichever came last: a
call to ``scala.util.Random.nextInt`` under ``import ...{nextInt => pick}`` was
named ``scala.math.abs`` because another method imported ``abs`` as ``pick``.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.scala import _extract_import_hints, analyze_scala

_SOURCE = """\
import scala.collection.mutable.ListBuffer
object M {
  def context(): Int = {
    import scala.util.Random.{nextInt => pick}
    pick(3)
  }
  def field(): Int = {
    import scala.math.{abs => pick}
    pick(-3)
  }
  def mixed(): Int = {
    import scala.math.{max => only}
    ListBuffer(1)
    only(1, 2)
  }
}
"""


def _calls(tmp_path: Path) -> dict[tuple[str, int], str]:
    (tmp_path / "M.scala").write_text(_SOURCE)
    result = analyze_scala(tmp_path)
    return {
        (e.src.split(":")[-2], e.line): e.dst
        for e in result.edges if e.edge_type == "calls"
    }


def test_each_block_sees_its_own_import(tmp_path: Path) -> None:
    calls = _calls(tmp_path)
    assert calls[("M.context", 5)].startswith("scala:scala.util.Random.nextInt:"), calls
    assert calls[("M.field", 9)].startswith("scala:scala.math.abs:"), calls


def test_top_level_and_unambiguous_block_imports_still_name_their_path(tmp_path: Path) -> None:
    """Control: a top-level import, and a block's import whose name means one
    thing in the file, name their path as before."""
    calls = _calls(tmp_path)
    assert calls[("M.mixed", 13)].startswith("scala:scala.collection.mutable.ListBuffer:"), calls
    assert calls[("M.mixed", 14)].startswith("scala:scala.math.max:"), calls


def test_the_file_table_leaves_out_a_name_two_blocks_disagree_on() -> None:
    import tree_sitter
    import tree_sitter_scala

    source = _SOURCE.encode()
    tree = tree_sitter.Parser(tree_sitter.Language(tree_sitter_scala.language())).parse(source)
    hints = _extract_import_hints(tree, source)
    assert "pick" not in hints, hints
    assert hints.get("only") == "scala.math.max", hints
    assert hints.get("ListBuffer") == "scala.collection.mutable.ListBuffer", hints
