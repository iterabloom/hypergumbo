# SPDX-License-Identifier: AGPL-3.0-or-later
"""Two anonymous classes of one label on one line are two nodes, each with
its own members, ``contains`` and ``dispatches_to``.

``(new T { def r = 3 }, new T { def r = 4 })`` in ``def one`` of ``class A``:
the first is ``A.one.new T``, the second ``A.one.new T@49``, its label
carrying the column it starts at, and so do the names of its members
(``A.one.new T@49.r``), which the name-based containment then puts under the
right class. An anonymous class that no other of its label precedes on its
line keeps the label without a column, so a tree without this shape keeps
every id.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hypergumbo_core.cli import run_behavior_map

_SRC = """\
package p

trait T { def r: Int }

class A {
  def one(): (T, T) = (new T { def r: Int = 3 }, new T { def r: Int = 4 })
  def two(): (T, T) = (new T { def r: Int = 5 },
    new T { def r: Int = 6 })
  def three(): T = { val u = new T { def r: Int = 7 }; new T { def r: Int = 8 } }
  def four(): T = new T { def r: Int = new T { def r: Int = 9 }.r }
}
"""


def _map(tmp_path: Path) -> dict[str, Any]:
    root = tmp_path / "repo"
    (root / "p").mkdir(parents=True)
    (root / "p" / "A.scala").write_text(_SRC)
    out = tmp_path / "map.json"
    run_behavior_map(root, out)
    data: dict[str, Any] = json.loads(out.read_text())
    return data


def test_two_on_one_line_are_two_nodes_each_with_its_own_member(tmp_path: Path) -> None:
    data = _map(tmp_path)
    nodes = {n["id"]: n for n in data["nodes"]}
    classes = sorted(n["name"] for n in data["nodes"] if n["name"].startswith("A.one.new"))
    assert classes == ["A.one.new T", "A.one.new T.r", "A.one.new T@49", "A.one.new T@49.r"]
    contains = {(nodes[e["src"]]["name"], nodes[e["dst"]]["name"])
                for e in data["edges"] if e["type"] == "contains" and e["src"] in nodes
                and e["dst"] in nodes}
    assert ("A.one.new T", "A.one.new T.r") in contains
    assert ("A.one.new T@49", "A.one.new T@49.r") in contains
    assert ("A.one.new T", "A.one.new T@49.r") not in contains
    dispatched = {nodes[e["dst"]]["name"] for e in data["edges"]
                  if e["type"] == "dispatches_to" and nodes.get(e["src"], {}).get("name") == "T.r"}
    assert {"A.one.new T.r", "A.one.new T@49.r"} <= dispatched


def test_one_per_line_keeps_the_label_without_a_column(tmp_path: Path) -> None:
    """``two``'s are on two lines, and ``four``'s inner one is in the outer
    one's ``def r``, another scope: each is the only one of its name on its
    line. ``three``'s second, in a block after a ``val``, is not."""
    names = {n["name"] for n in _map(tmp_path)["nodes"]}
    assert {"A.two.new T", "A.two.new T.r"} <= names
    assert not any(n.startswith("A.two.new T@") for n in names)
    three = sorted(n for n in names if n.startswith("A.three.new"))
    assert three == ["A.three.new T", "A.three.new T.r", "A.three.new T@55", "A.three.new T@55.r"]
    four = sorted(n for n in names if n.startswith("A.four.new"))
    assert four == ["A.four.new T", "A.four.new T.r", "A.four.new T.r.new T", "A.four.new T.r.new T.r"]
