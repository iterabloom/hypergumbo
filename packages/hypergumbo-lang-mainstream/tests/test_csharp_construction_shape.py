# SPDX-License-Identifier: AGPL-3.0-or-later
"""A C# ``new X(..)`` lands on the type it constructs, and runs one constructor.

Every construction site has ONE ``instantiates`` edge, to the constructed
type. Where the analyzer finds exactly one constructor (its file's
``Type.Type``, or the one the type arity and the argument count leave), a
``calls`` edge from the same caller at the same line goes to it, marked
``call_construct="constructor"``; no ``instantiates`` edge lands on a
constructor. A tie stays an unresolved stub naming the type (the shared pass
binds it); a type that declares no constructor gets the type edge alone.

The type a construction names is a type: a property, field or method that
shares its name is no target (WI-hovul: Polly's
``new ExceptionPredicates()`` landed on the property
``PolicyBuilder.ExceptionPredicates``).
"""
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/csharp.py
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.csharp import analyze_csharp

_FILES = {
    "A.cs": (
        "namespace App {\n"                                                    # 1
        "    public class One { public One(int a) {} }\n"                      # 2
        "    public class Two { public Two(int a) {} public Two(string s) {} }\n"  # 3
        "    public class Bare { }\n"                                          # 4
        "    public class PolicyBuilder {\n"                                   # 5
        "        public ExceptionPredicates ExceptionPredicates { get; } = new ExceptionPredicates();\n"  # 6
        "    }\n"                                                              # 7
        "    public class User {\n"                                            # 8
        "        public void Use() {\n"                                        # 9
        "            var a = new One(1);\n"                                    # 10
        "            var b = new Two(2);\n"                                    # 11
        "            var c = new Bare();\n"                                    # 12
        "            var d = new ExceptionPredicates();\n"                     # 13
        "            var e = new Far(1, 2);\n"                                 # 14
        "        }\n"
        "    }\n"
        "}\n"
    ),
    "B.cs": (
        "namespace App {\n"
        "    public class ExceptionPredicates { }\n"
        "    public struct Far { public Far(int a) {} public Far(int a, int b) {} }\n"
        "}\n"
    ),
}


def _at(tmp_path: Path) -> dict[int, list[tuple[str, str, str, object]]]:
    """``(edge type, target name or stub, target kind, call_construct)`` of
    each ``instantiates`` / ``calls`` edge, by line."""
    for name, text in _FILES.items():
        (tmp_path / name).write_text(text)
    result = analyze_csharp(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    out: dict[int, list[tuple[str, str, str, object]]] = {}
    for e in result.edges:
        if e.edge_type not in ("instantiates", "calls") or e.line is None:
            continue
        dst = by_id.get(e.dst)
        out.setdefault(e.line, []).append((
            e.edge_type,
            dst.name if dst else e.dst,
            dst.kind if dst else "unresolved",
            (e.meta or {}).get("call_construct"),
        ))
    return {line: sorted(edges) for line, edges in out.items()}


def test_one_constructor_found_is_a_marked_call_beside_the_type_edge(tmp_path: Path) -> None:
    at = _at(tmp_path)
    # Reach: the constructor is reached by the marked call, the type by
    # ``instantiates``, in the file's own table and across files by count.
    assert at[10] == [
        ("calls", "One.One", "constructor", "constructor"),
        ("instantiates", "One", "class", "constructor"),
    ]
    assert at[14] == [
        ("calls", "Far.Far", "constructor", "constructor"),
        ("instantiates", "Far", "struct", "constructor"),
    ]
    # Controls: a tie stays the stub of the type; no constructor declared
    # gives the type edge alone.
    assert at[11] == [
        ("instantiates", "csharp:external:0-0:Two:unresolved", "unresolved", "constructor"),
    ]
    assert at[12] == [("instantiates", "Bare", "class", "constructor")]


def test_no_instantiates_edge_lands_on_a_constructor(tmp_path: Path) -> None:
    for edges in _at(tmp_path).values():
        for edge_type, _name, kind, construct in edges:
            assert not (edge_type == "instantiates" and kind == "constructor"), edges
            if edge_type == "calls" and kind == "constructor":
                assert construct == "constructor", edges


def test_a_member_named_like_the_type_is_no_construction_target(tmp_path: Path) -> None:
    """WI-hovul: the property ``PolicyBuilder.ExceptionPredicates`` shares the
    constructed type's name; the construction lands on the class, from the
    property's initializer and from a method."""
    at = _at(tmp_path)
    assert at[13] == [("instantiates", "ExceptionPredicates", "class", "constructor")]
    assert at[6] == [("instantiates", "ExceptionPredicates", "class", "constructor")]


_ARITY = {
    "Builder.cs": (
        "namespace App {\n"                                                  # 1
        "    public class Builder { public void Build() {} }\n"              # 2
        "    public class Builder<T> { public Builder() {} public void Build() {} }\n"  # 3
        "}\n"
    ),
    "Use.cs": (
        "namespace App {\n"                                                  # 1
        "    public class Use {\n"                                           # 2
        "        public void Go() {\n"                                       # 3
        "            var a = new Builder();\n"                               # 4
        "            var b = new Builder<int>();\n"                          # 5
        "        }\n"
        "    }\n"
        "}\n"
    ),
}


def test_a_construction_lands_on_the_type_of_the_arity_it_writes(tmp_path: Path) -> None:
    """Polly's ``new ResiliencePipelineBuilder()`` beside
    ``ResiliencePipelineBuilder<TResult>``, whose constructor is the only one
    of the name: the generic type's constructor is not what a non-generic
    ``new`` runs, and the generic type is not what it makes. The type of the
    arity written is constructed, with no constructor of its own declared."""
    for name, text in _ARITY.items():
        (tmp_path / name).write_text(text)
    result = analyze_csharp(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    at: dict[int, list[tuple[str, str, object]]] = {}
    for e in result.edges:
        if e.edge_type in ("instantiates", "calls") and e.dst in by_id and by_id[e.src].name == "Use.Go":
            dst = by_id[e.dst]
            at.setdefault(e.line or 0, []).append(
                (e.edge_type, dst.kind, (dst.meta or {}).get("type_arity")),
            )
    # Control first: the generic construction reaches the generic type and
    # its constructor.
    assert sorted(at[5]) == [("calls", "constructor", None), ("instantiates", "class", 1)]
    # The plain one: the plain type alone.
    assert at[4] == [("instantiates", "class", 0)]
