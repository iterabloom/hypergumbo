# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-scip-java/src/hypergumbo_lang_scip_java/translate.py
"""A call the index resolves outside the repository is a ``calls`` edge.

The compiler knows which library member a call reaches; without an edge for
it the survey holds only the syntax arm's stub, which names no module, and
nothing downstream can say what kind of call it is. The rule, on small
hand-built indexes: which symbols are outside callables and what module each
names; which references are written by the callee's name; and how the edge is
written for the language of the calling file. The same rule on the real
producer's output is in ``test_scip_java_recorded_fixtures.py``.
"""
from __future__ import annotations

from typing import Any, List, Optional, Tuple

import pytest

from hypergumbo_core.ir import Edge
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.index import symbol_information_kind_values
from hypergumbo_lang_scip_java.translate import (
    _outside_callable,
    _width,
    drop_outside_calls_not_written_by_name,
    translate_scip_java_to_hg,
)

_gen: Any = scip_pb2
KIND = symbol_information_kind_values()
PKG = "scip-java maven . . "
JDK = "scip-java maven jdk 21 "


@pytest.mark.parametrize(("symbol", "expected"), [
    (JDK + "java/io/PrintStream#println(+8).",
     ("java.io.PrintStream", "println", False, "java.io")),
    (JDK + "java/util/ArrayList#`<init>`(+1).",
     ("java.util.ArrayList", "ArrayList", True, "java.util")),
    (JDK + "java/util/Map#Entry#getKey().",
     ("java.util.Map.Entry", "getKey", False, "java.util")),
    (PKG + "kotlin/collections/listOf(+1).", ("kotlin.collections", "listOf", False, None)),
    (PKG + "Top#run().", ("Top", "run", False, None)),       # a type in no package
    (JDK + "java/lang/System#out.", None),                   # a field
    (JDK + "java/lang/String#", None),                       # a type
    (JDK + "java/io/PrintStream#println().(x)", None),       # a parameter
    (PKG + "run().", None),                                  # nothing declares it
    (PKG + "kotlin/`<init>`().", None),                      # a constructor of no type
    (PKG + "a/B#c().d().", None),                            # a method under a method
    (PKG + "A#b/c().", None),                                # a package under a type
    ("local 3", None),
    ("not a symbol", None),
])
def test_which_symbols_are_outside_callables(
    symbol: str, expected: Optional[Tuple[str, str, bool, Optional[str]]],
) -> None:
    assert _outside_callable(symbol) == expected


@pytest.mark.parametrize(("span", "expected"), [
    ([4, 10, 17], 7), ([4, 10, 4, 17], 7), ([4, 10, 5, 2], None), ([], None),
])
def test_the_width_of_an_occurrence(span: List[int], expected: Optional[int]) -> None:
    assert _width(_gen.Occurrence(range=span)) == expected


def _file(path: str, language: str, lines: List[Tuple[str, List[int]]]) -> Any:
    """A Document that defines ``Main#run().`` on line 0 and refers, inside
    it, to each ``(symbol, range)``."""
    doc = _gen.Document(relative_path=path, language=language)
    doc.symbols.add(symbol=f"{PKG}Main#", kind=KIND["Class"])
    doc.symbols.add(symbol=f"{PKG}Main#run().", kind=KIND["Method"])
    doc.symbols.add(symbol=f"{PKG}Main#helper().", kind=KIND["Method"])
    doc.occurrences.add(symbol=f"{PKG}Main#", range=[0, 6, 10], symbol_roles=1,
                        enclosing_range=[0, 0, 40, 1])
    doc.occurrences.add(symbol=f"{PKG}Main#run().", range=[1, 9, 12], symbol_roles=1,
                        enclosing_range=[1, 4, 30, 5])
    doc.occurrences.add(symbol=f"{PKG}Main#helper().", range=[32, 9, 15], symbol_roles=1,
                        enclosing_range=[32, 4, 34, 5])
    for symbol, span in lines:
        doc.occurrences.add(symbol=symbol, range=span)
    return doc


def _translate(*documents: Any) -> Tuple[List[Any], List[Edge]]:
    index = _gen.Index()
    for doc in documents:
        index.documents.add().CopyFrom(doc)
    return translate_scip_java_to_hg(index.SerializeToString(), run_id="r")


def _leaving(edges: List[Edge]) -> List[Tuple[str, int, str, str]]:
    return sorted((e.edge_type, e.line, e.dst, e.dst_ref.name)
                  for e in edges if e.dst_ref is not None)


PRINTLN = JDK + "java/io/PrintStream#println(+8)."
NEW_FILE = JDK + "java/io/File#`<init>`(+2)."
GET_NAME = JDK + "java/io/File#getName()."


def test_a_java_file_s_library_calls() -> None:
    _, edges = _translate(_file("Main.java", "java", [
        (PRINTLN, [3, 19, 26]),      # System.out.println(..)
        (NEW_FILE, [4, 21, 25]),     # new File(..)
        (GET_NAME, [5, 10, 17]),     # f.getName()
    ]))
    assert _leaving(edges) == [
        ("calls", 4, "java:java.io.PrintStream:0-0:println:unresolved", "println"),
        ("calls", 6, "java:java.io.File:0-0:getName:unresolved", "getName"),
        ("instantiates", 5, "java:java.io.File:0-0:File:unresolved", "File"),
    ]
    assert all(e.is_resolved is False and e.resolved_by is None
               for e in edges if e.dst_ref is not None)


def test_from_kotlin_the_same_callees_are_kotlin_references_and_a_construction_is_a_call() -> None:
    _, edges = _translate(_file("Main.kt", "kotlin", [
        (PRINTLN, [3, 19, 26]),
        (NEW_FILE, [4, 12, 16]),     # File(..)
        (GET_NAME, [5, 10, 14]),     # f.name: the getter, not written by its name
    ]))
    assert _leaving(edges) == [
        ("calls", 4, "kotlin:java.io.PrintStream:0-0:println:unresolved", "println"),
        ("calls", 5, "kotlin:java.io.File:0-0:File:unresolved", "File"),
    ]


def test_one_library_member_called_from_both_languages_is_named_in_each() -> None:
    _, edges = _translate(
        _file("Main.java", "java", [(PRINTLN, [3, 19, 26])]),
        _file("Other.kt", "kotlin", [(PRINTLN, [3, 19, 26])]),
    )
    # ``Main#run().`` is defined in both files, so each reference resolves in
    # its own Document (the shared resolver's rule).
    assert sorted(e.dst_ref.lang for e in edges if e.dst_ref is not None) == ["java", "kotlin"]


def test_a_file_in_a_language_with_no_syntax_arm_here_makes_no_outside_edge() -> None:
    _, edges = _translate(_file("Main.scala", "scala", [(PRINTLN, [3, 19, 26])]))
    assert _leaving(edges) == []


def test_a_reference_to_an_outside_type_or_field_makes_no_edge() -> None:
    _, edges = _translate(_file("Main.java", "java", [
        (JDK + "java/lang/System#", [3, 8, 14]),
        (JDK + "java/lang/System#out.", [3, 15, 18]),
        (JDK + "java/lang/Override#", [0, 1, 9]),
    ]))
    assert [e for e in edges if e.dst_ref is not None] == []
    assert all(e.edge_type != "references" or not e.dst.startswith("\x00") for e in edges)


def test_an_in_repository_call_is_unchanged_by_the_width_rule() -> None:
    """``this.helper()`` reached through a reference one column wide (an
    operator the repository defines) stays an edge: the rule is about
    symbols no Document defines."""
    _, edges = _translate(_file("Main.kt", "kotlin", [
        (f"{PKG}Main#helper().", [3, 10, 11]),
    ]))
    assert [(e.edge_type, e.line) for e in edges if e.edge_type == "calls"] == [("calls", 4)]


def test_the_drop_counts_what_it_removes_and_leaves_the_rest() -> None:
    doc = _file("Main.kt", "kotlin", [
        (PKG + "kotlin/Double#times(+5).", [3, 10, 11]),          # a * b
        (PKG + "kotlin/Double#times(+5).", [4, 10, 15]),          # a.times(b)
        (PKG + "kotlin/Double#times(+5).", [5, 10, 6, 3]),        # over two lines
        (NEW_FILE, [6, 12, 17]),                                  # super(..)
        (NEW_FILE, [7, 12, 16]),                                  # File(..)
        (JDK + "java/lang/System#out.", [8, 15, 18]),             # a field: not this rule's
        ("local 4", [9, 1, 2]),
    ])
    index = _gen.Index()
    index.documents.add().CopyFrom(doc)
    before = len(index.documents[0].occurrences)
    assert drop_outside_calls_not_written_by_name(index) == 3
    left = index.documents[0].occurrences
    assert len(left) == before - 3
    assert [list(o.range) for o in left if o.symbol.endswith("times(+5).")] == [[4, 10, 15]]
    assert [list(o.range) for o in left if o.symbol == NEW_FILE] == [[7, 12, 16]]
    assert drop_outside_calls_not_written_by_name(index) == 0
