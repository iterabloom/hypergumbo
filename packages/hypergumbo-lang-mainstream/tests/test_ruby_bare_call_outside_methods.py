# SPDX-License-Identifier: AGPL-3.0-or-later
"""A bare Ruby call outside every method is anchored like any other call.

Ruby parses a receiverless call with no arguments and no parentheses
(``helper``) as a bare ``identifier``, the same node as a local-variable read;
the analyzer tells them apart by Ruby's own rule (a name is a local iff
something earlier in the scope binds it). A call in no method is anchored on
the class or module whose body holds it, else on the file (INV-bamij), and so
is a bare call: ``helper`` at the top of a script and ``setup`` in a class
body each emit the edge that ``helper()`` and ``setup()`` emit. A hash value
naming a method (``{on_success: notify}``) is anchored the same way.

The controls: a bare call inside a method keeps its method, and a local read
at the top of a file or in a class body emits nothing.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.ruby import analyze_ruby

_SOURCE = (
    "def helper; end\n"                  # 1
    "def notify; end\n"                  # 2
    "helper\n"                           # 3  bare, file level
    "helper()\n"                         # 4  parenthesised, file level
    "count = 1\n"                        # 5
    "count\n"                            # 6  a local read, file level
    "HANDLERS = {on_success: notify}\n"  # 7  a hash value naming a method
    "class App\n"                        # 8
    "  def self.setup; end\n"            # 9
    "  setup\n"                          # 10 bare, class body
    "  setup()\n"                        # 11 parenthesised, class body
    "  limit = 3\n"                      # 12
    "  limit\n"                          # 13 a local read, class body
    "  def run\n"                        # 14
    "    helper\n"                       # 15 bare, in a method
    "  end\n"                            # 16
    "end\n"                              # 17
)


def _edges(tmp_path: Path) -> list[tuple[int, str, str, str]]:
    """``(line, edge type, src kind, dst name)`` of every edge the analyzer
    emits, the src kind being the file pseudo-symbol's ``file`` for an edge
    anchored on the file."""
    (tmp_path / "app.rb").write_text(_SOURCE)
    result = analyze_ruby(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    return sorted(
        (
            e.line or 0,
            e.edge_type,
            by_id[e.src].kind if e.src in by_id else e.src.rsplit(":", 1)[-1],
            by_id[e.dst].name if e.dst in by_id else e.dst,
        )
        for e in result.edges
        if e.edge_type in ("calls", "references")
    )


def _at(edges: list[tuple[int, str, str, str]], line: int) -> list[tuple[str, str, str]]:
    return [edge[1:] for edge in edges if edge[0] == line]


def test_a_bare_call_at_file_level_is_anchored_on_the_file(tmp_path: Path) -> None:
    edges = _edges(tmp_path)
    assert _at(edges, 3) == [("calls", "file", "helper")], edges
    assert _at(edges, 3) == _at(edges, 4), "bare and parenthesised forms differ"


def test_a_bare_call_in_a_class_body_is_anchored_on_the_class(tmp_path: Path) -> None:
    edges = _edges(tmp_path)
    assert _at(edges, 10) == [("calls", "class", "App.setup")], edges
    assert _at(edges, 10) == _at(edges, 11), "bare and parenthesised forms differ"


def test_a_hash_value_naming_a_method_at_file_level_is_a_reference(tmp_path: Path) -> None:
    assert ("references", "file", "notify") in _at(_edges(tmp_path), 7)


def test_a_local_read_outside_every_method_emits_nothing(tmp_path: Path) -> None:
    edges = _edges(tmp_path)
    assert _at(edges, 6) == [] and _at(edges, 13) == [], edges


def test_a_bare_call_in_a_method_keeps_its_method(tmp_path: Path) -> None:
    """From a class's method, a top-level ``def`` is the callee only if no
    ancestor of the class defines the name, which the source does not say:
    the call is reported, from its method, unresolved."""
    [(edge_type, src_kind, dst)] = _at(_edges(tmp_path), 15)
    assert (edge_type, src_kind) == ("calls", "method")
    assert dst.endswith(":helper:unresolved"), dst
