# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-scip-java/src/hypergumbo_lang_scip_java/translate.py
"""The preparations the scip-java translation makes before the shared importer runs.

Each is tested on a small index built here, in the shape the recorded
indexes have (``test_scip_java_recorded_fixtures`` holds them to the real
producer's bytes): positions in the typed range fields, Kotlin parameters as
global symbols, generated members defined at a declaration's name, a
top-level function declared a Method.
"""
from __future__ import annotations

from typing import Any, ClassVar, List, Optional

import pytest

from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.index import symbol_information_kind_values
from hypergumbo_lang_scip_java.translate import (
    adopt_typed_ranges,
    collapse_generated_members,
    declare_top_level_functions,
    drop_parameters_and_locals,
    drop_unplaced_occurrences,
    translate_scip_java_to_hg,
)

_gen: Any = scip_pb2
KIND = symbol_information_kind_values()
PKG = "scip-java maven . . "


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _typed(field: int, values: List[int]) -> bytes:
    body = b"".join(_varint((n << 3) | 0) + _varint(v) for n, v in enumerate(values, 1) if v)
    return _varint((field << 3) | 2) + _varint(len(body)) + body


def _occurrence(symbol: str, rng: List[int], *, roles: int = 0,
                enclosing: Optional[List[int]] = None) -> bytes:
    """An Occurrence's wire bytes with its positions in the TYPED fields only."""
    occ = _gen.Occurrence(symbol=symbol, symbol_roles=roles)
    data = occ.SerializeToString() + _typed(8 if len(rng) == 3 else 9, rng)
    if enclosing:
        data += _typed(10 if len(enclosing) == 3 else 11, enclosing)
    return data


def _document(path: str, language: str, symbols: List[tuple], occurrences: List[bytes]) -> Any:
    """A Document whose occurrences carry typed ranges (parsed from wire bytes)."""
    doc = _gen.Document(relative_path=path, language=language)
    for symbol, kind in symbols:
        doc.symbols.add(symbol=symbol, kind=KIND[kind])
    data = doc.SerializeToString() + b"".join(
        _varint((2 << 3) | 2) + _varint(len(o)) + o for o in occurrences)
    parsed = _gen.Document()
    parsed.ParseFromString(data)
    return parsed


def _index(*documents: Any) -> Any:
    index = _gen.Index()
    for doc in documents:
        index.documents.add().CopyFrom(doc)
    return index


def _kotlin_circle() -> Any:
    """``class Circle(private val radius: Double) { fun area() = radius }`` and
    ``class Client`` (no parameter list), as scip-java writes them."""
    circle, ctor = f"{PKG}sample/Circle#", f"{PKG}sample/Circle#`<init>`()."
    param, prop = f"{PKG}sample/Circle#`<init>`().(radius)", f"{PKG}sample/Circle#radius."
    getter, area = f"{PKG}sample/Circle#getRadius().", f"{PKG}sample/Circle#area()."
    client, client_ctor = f"{PKG}sample/Client#", f"{PKG}sample/Client#`<init>`()."
    return _document("Circle.kt", "kotlin", [
        (circle, "Class"), (ctor, "Constructor"), (param, "Parameter"), (prop, "Property"),
        (getter, "Method"), (area, "Method"), (client, "Class"), (client_ctor, "Constructor"),
    ], [
        _occurrence(circle, [0, 6, 12], roles=1, enclosing=[0, 0, 2, 1]),
        _occurrence(ctor, [0, 6, 12], roles=1, enclosing=[0, 6, 40]),
        _occurrence(param, [0, 25, 31], roles=1, enclosing=[0, 13, 39]),
        _occurrence(prop, [0, 25, 31], roles=1, enclosing=[0, 13, 39]),
        _occurrence(getter, [0, 25, 31], roles=1, enclosing=[0, 13, 39]),
        _occurrence(area, [1, 8, 12], roles=1, enclosing=[1, 4, 30]),
        _occurrence(getter, [1, 20, 26]),
        _occurrence(prop, [1, 20, 26]),
        _occurrence(client, [3, 6, 12], roles=1, enclosing=[3, 0, 5, 1]),
        _occurrence(client_ctor, [3, 6, 12], roles=1, enclosing=[3, 0, 5, 1]),
        _occurrence(ctor, [4, 12, 18]),
        _occurrence(client_ctor, [4, 22, 28]),
    ])


class TestTypedRanges:
    def test_the_typed_fields_become_the_deprecated_arrays(self) -> None:
        index = _index(_kotlin_circle())
        assert all(not len(o.range) for o in index.documents[0].occurrences), "reach: typed only"
        assert adopt_typed_ranges(index) == 12 + 8  # 12 ranges, 8 enclosing ranges
        first = index.documents[0].occurrences[0]
        assert list(first.range) == [0, 6, 12]
        assert list(first.enclosing_range) == [0, 0, 2, 1]

    def test_a_typed_range_wins_over_a_deprecated_one(self) -> None:
        occ = _gen.Occurrence(symbol="s", range=[9, 9, 9])
        parsed = _gen.Occurrence()
        parsed.ParseFromString(occ.SerializeToString() + _typed(8, [1, 2, 3]))
        doc = _gen.Document(relative_path="a.java")
        doc.occurrences.add().CopyFrom(parsed)
        index = _index(doc)
        adopt_typed_ranges(index)
        assert list(index.documents[0].occurrences[0].range) == [1, 2, 3]

    def test_an_unknown_field_that_is_not_a_range_is_left_alone(self) -> None:
        parsed = _gen.Occurrence()
        parsed.ParseFromString(_gen.Occurrence(symbol="s").SerializeToString()
                               + _varint((12 << 3) | 0) + _varint(5))
        doc = _gen.Document(relative_path="a.java")
        doc.occurrences.add().CopyFrom(parsed)
        index = _index(doc)
        assert adopt_typed_ranges(index) == 0
        assert not len(index.documents[0].occurrences[0].range)

    def test_an_occurrence_with_no_position_is_dropped_and_counted(self) -> None:
        doc = _gen.Document(relative_path="a.java")
        doc.occurrences.add(symbol="kept", range=[0, 1, 2])
        doc.occurrences.add(symbol="unplaced")
        index = _index(doc)
        assert drop_unplaced_occurrences(index) == 1
        assert [o.symbol for o in index.documents[0].occurrences] == ["kept"]
        assert drop_unplaced_occurrences(index) == 0


class TestParametersAndGeneratedMembers:
    def _prepared(self) -> Any:
        index = _index(_kotlin_circle())
        adopt_typed_ranges(index)
        return index

    def test_parameters_lose_their_records_and_definitions(self) -> None:
        index = self._prepared()
        assert drop_parameters_and_locals(index) == 1
        doc = index.documents[0]
        assert not any(s.symbol.endswith("(radius)") for s in doc.symbols)
        assert not any(o.symbol.endswith("(radius)") for o in doc.occurrences)
        assert drop_parameters_and_locals(index) == 0

    def test_a_symbol_string_that_does_not_parse_is_not_a_parameter(self) -> None:
        doc = _gen.Document(relative_path="a.kt")
        doc.symbols.add(symbol="not a scip symbol", kind=KIND["Method"])
        doc.symbols.add(symbol=f"{PKG}A#f().(x)", kind=KIND["Parameter"])
        index = _index(doc)
        assert drop_parameters_and_locals(index) == 1
        assert [s.symbol for s in index.documents[0].symbols] == ["not a scip symbol"]

    def test_a_variable_a_method_declares_is_dropped_like_a_parameter(self) -> None:
        """javac gives a try-with-resources variable a global symbol under its
        method (``A#f().c.``); jedis has 561 of them. A field is a term under a
        TYPE and stays (the control)."""
        doc = _gen.Document(relative_path="A.java")
        method, local, field = f"{PKG}A#f().", f"{PKG}A#f().c.", f"{PKG}A#c."
        doc.symbols.add(symbol=method, kind=KIND["Method"])
        doc.symbols.add(symbol=local, kind=KIND["Variable"])
        doc.symbols.add(symbol=field, kind=KIND["Field"])
        doc.occurrences.add(symbol=local, symbol_roles=1)
        doc.occurrences.add(symbol=local, symbol_roles=0)
        doc.occurrences.add(symbol=field, symbol_roles=1)
        index = _index(doc)
        assert drop_parameters_and_locals(index) == 1
        assert [s.symbol for s in index.documents[0].symbols] == [method, field]
        assert [(o.symbol, o.symbol_roles) for o in index.documents[0].occurrences] == [
            (local, 0), (field, 1)]

    def test_generated_members_fold_into_the_declaration_at_their_name(self) -> None:
        index = self._prepared()
        drop_parameters_and_locals(index)
        rewrite = collapse_generated_members(index)
        assert rewrite == {
            f"{PKG}sample/Circle#getRadius().": f"{PKG}sample/Circle#radius.",
            f"{PKG}sample/Client#`<init>`().": f"{PKG}sample/Client#",
        }
        doc = index.documents[0]
        kept = {s.symbol for s in doc.symbols}
        # The primary constructor has an extent of its own: written in the source.
        assert f"{PKG}sample/Circle#`<init>`()." in kept
        assert not kept & set(rewrite)
        references = [o.symbol for o in doc.occurrences if not o.symbol_roles & 1]
        assert references == [
            f"{PKG}sample/Circle#radius.", f"{PKG}sample/Circle#radius.",
            f"{PKG}sample/Circle#`<init>`().", f"{PKG}sample/Client#",
        ]

    def test_an_implicit_constructor_without_an_extent_folds_into_its_class(self) -> None:
        """javac's default constructor: defined at the class name, no extent."""
        app, ctor = f"{PKG}sample/App#", f"{PKG}sample/App#`<init>`()."
        doc = _document("App.java", "java", [(app, "Class"), (ctor, "Constructor")], [
            _occurrence(app, [2, 13, 16], roles=1, enclosing=[2, 0, 9, 1]),
            _occurrence(ctor, [2, 13, 16], roles=1),
        ])
        index = _index(doc)
        adopt_typed_ranges(index)
        assert collapse_generated_members(index) == {ctor: app}

    def test_nothing_shares_a_position_nothing_changes(self) -> None:
        doc = _gen.Document(relative_path="a.java")
        doc.symbols.add(symbol=f"{PKG}A#", kind=KIND["Class"])
        doc.occurrences.add(symbol=f"{PKG}A#", range=[0, 6, 7], symbol_roles=1)
        doc.occurrences.add(symbol="local 0", range=[0, 6, 7], symbol_roles=1)
        doc.occurrences.add(symbol=f"{PKG}A#", range=[0, 6, 7], symbol_roles=1)
        index = _index(doc)
        assert collapse_generated_members(index) == {}
        assert len(index.documents[0].occurrences) == 3


class TestTopLevelFunctions:
    def test_a_method_outside_every_type_is_a_function(self) -> None:
        doc = _gen.Document(relative_path="a.kt")
        doc.symbols.add(symbol=f"{PKG}sample/run().", kind=KIND["Method"])
        doc.symbols.add(symbol=f"{PKG}sample/A#run().", kind=KIND["Method"])
        doc.symbols.add(symbol=f"{PKG}sample/helper().", kind=KIND["StaticMethod"])
        doc.symbols.add(symbol="local 1", kind=KIND["Method"])
        doc.symbols.add(symbol="not a symbol", kind=KIND["Method"])
        index = _index(doc)
        assert declare_top_level_functions(index) == 2
        kinds = [s.kind for s in index.documents[0].symbols]
        assert kinds == [KIND["Function"], KIND["Method"], KIND["Function"], KIND["Method"],
                         KIND["Method"]]


class TestExtension:
    """SCIP has one flag for every supertype; the syntax arms and the
    inheritance-linker say ``extends`` when a type extends its own kind, and
    the translation says what they say: the shared importer types the flag
    from the kinds scip-java declares."""

    #: (name, SCIP kind) of the types and methods, one per line.
    DECLARED: ClassVar[List[tuple]] = [
        ("B#", "Class"), ("C#", "Class"), ("I#", "Interface"), ("J#", "Interface"),
        ("E#", "Enum"), ("O#", "Object"), ("C#m().", "Method"), ("B#m().", "Method"),
    ]

    @classmethod
    def _translated(cls, related: List[tuple]) -> List[tuple]:
        """Translate a document declaring :attr:`DECLARED` whose symbols carry
        the ``(source, target, flags)`` relationships given; return each
        edge's ``(source name, target name, type, flag)``."""
        names = {f"{PKG}{name}": name for name, _ in cls.DECLARED}
        doc = _document("Types.java", "java", [(f"{PKG}{n}", k) for n, k in cls.DECLARED], [
            _occurrence(f"{PKG}{name}", [line, 0, 1], roles=1, enclosing=[line, 0, 2])
            for line, (name, _) in enumerate(cls.DECLARED)])
        infos = {info.symbol: info for info in doc.symbols}
        for src, dst, flags in related:
            infos[f"{PKG}{src}"].relationships.add(
                symbol=dst if ":" in dst else f"{PKG}{dst}", **dict.fromkeys(flags, True))
        symbols, edges = translate_scip_java_to_hg(_index(doc).SerializeToString(), run_id="r")
        scip_of = {s.id: s.meta["scip_symbol"] for s in symbols}
        return [(names[scip_of[e.src]], names[scip_of[e.dst]], e.edge_type,
                 (e.meta or {}).get("scip_relationship_flag")) for e in edges]

    def test_the_label_follows_the_supertypes_kind(self) -> None:
        implementation = ("is_implementation",)
        pairs = [("C#", "B#"), ("J#", "I#"), ("O#", "B#"), ("C#", "I#"), ("E#", "I#"),
                 ("C#m().", "B#m()."), ("I#", "J#")]
        assert sorted(self._translated([(s, d, implementation) for s, d in pairs])) == sorted([
            ("C#", "B#", "extends", "is_implementation"),
            ("J#", "I#", "extends", "is_implementation"),
            ("O#", "B#", "extends", "is_implementation"),
            ("C#", "I#", "implements", "is_implementation"),
            ("E#", "I#", "implements", "is_implementation"),
            ("C#m().", "B#m().", "overrides", "is_implementation"),
            ("I#", "J#", "extends", "is_implementation"),
        ])

    def test_a_supertype_outside_the_repository_is_no_edge(self) -> None:
        assert self._translated([("C#", "scip-java maven jdk 21 java/lang/Thread#",
                                  ("is_implementation",))]) == []

    def test_another_flag_is_left_alone(self) -> None:
        """A reference flag between two classes stays ``references``; set
        beside the implementation flag, it adds no edge of its own."""
        assert self._translated([("C#", "B#", ("is_reference",))]) == [
            ("C#", "B#", "references", "is_reference")]
        assert self._translated([("C#", "B#", ("is_implementation", "is_reference"))]) == [
            ("C#", "B#", "extends", "is_implementation")]


class TestTheTranslation:
    def test_a_construction_through_the_primary_constructor_is_a_call(self) -> None:
        index = _index(_kotlin_circle())
        logged: List[str] = []
        symbols, edges = translate_scip_java_to_hg(index.SerializeToString(), run_id="r",
                                                   log=logged.append)
        names = sorted((s.kind, s.name) for s in symbols)
        assert names == [("class", "Circle"), ("class", "Client"), ("constructor", "<init>"),
                         ("method", "area"), ("property", "radius")]
        assert all(s.origin_run_id == "r" for s in symbols)
        by_id = {s.id: s for s in symbols}
        # ``Circle(..)`` inside ``Client`` reaches the primary constructor;
        # ``Client()`` (no declared constructor) folds into the class and,
        # being inside it, is a self-reference the importer does not emit;
        # both reads of ``radius`` (one through the getter) reach the property.
        assert sorted((e.edge_type, by_id[e.src].name, by_id[e.dst].name) for e in edges) == [
            ("calls", "Client", "<init>"),
            ("references", "area", "radius"),
            ("references", "area", "radius"),
        ]
        assert logged == []

    def test_unplaced_occurrences_are_reported_once(self) -> None:
        doc = _gen.Document(relative_path="a.java", language="java")
        doc.symbols.add(symbol=f"{PKG}A#", kind=KIND["Class"])
        doc.occurrences.add(symbol=f"{PKG}A#", range=[0, 6, 7], symbol_roles=1)
        doc.occurrences.add(symbol=f"{PKG}A#")
        logged: List[str] = []
        symbols, _ = translate_scip_java_to_hg(_index(doc).SerializeToString(), run_id="r",
                                               log=logged.append)
        assert [s.name for s in symbols] == ["A"]
        assert logged == ["scip-java: 1 occurrences carried no position and were left out"]

    def test_without_a_log_nothing_is_reported_and_nothing_fails(self) -> None:
        doc = _gen.Document(relative_path="a.java", language="java")
        doc.occurrences.add(symbol=f"{PKG}A#")
        assert translate_scip_java_to_hg(_index(doc).SerializeToString(), run_id="r") == ([], [])

    def test_an_ambiguous_endpoint_is_reported(self) -> None:
        """Two Documents define one string: a reference from a third resolves to
        neither, and the resolver's report reaches the log."""
        twin = f"{PKG}dup/A#"
        docs = []
        for path in ("x/A.java", "y/A.java"):
            doc = _gen.Document(relative_path=path, language="java")
            doc.symbols.add(symbol=twin, kind=KIND["Class"])
            doc.occurrences.add(symbol=twin, range=[0, 6, 7], symbol_roles=1)
            docs.append(doc)
        user = _gen.Document(relative_path="z/B.java", language="java")
        user.symbols.add(symbol=f"{PKG}B#", kind=KIND["Class"])
        user.occurrences.add(symbol=f"{PKG}B#", range=[0, 6, 7], symbol_roles=1,
                             enclosing_range=[0, 0, 3, 1])
        user.occurrences.add(symbol=twin, range=[1, 4, 5])
        logged: List[str] = []
        _, edges = translate_scip_java_to_hg(_index(*docs, user).SerializeToString(), run_id="r",
                                             log=logged.append)
        assert edges == []
        assert len(logged) == 1 and "names several records" in logged[0] and "dup/A#" in logged[0]


@pytest.mark.parametrize("bad", [b"\x42\x02\x08"])
def test_a_typed_range_that_is_not_varints_raises(bad: bytes) -> None:
    parsed = _gen.Occurrence()
    parsed.ParseFromString(_gen.Occurrence(symbol="s").SerializeToString() + bad + b"\x80")
    doc = _gen.Document(relative_path="a.java")
    doc.occurrences.add().CopyFrom(parsed)
    with pytest.raises(IndexError):
        adopt_typed_ranges(_index(doc))
