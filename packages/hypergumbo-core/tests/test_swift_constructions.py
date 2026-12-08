# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/construction.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inherited_calls.py
"""A Swift construction is ``instantiates``, and reaches the initializer it
selects when no initializer the source does not declare may run instead
(WI-bajik).

Swift writes a construction as a call of the type's name (``Session()``).
Bound to a ``class``, ``struct`` or ``enum`` of the repository it is an
``instantiates`` edge to the type, at every site; a ``calls`` edge marked
``call_construct="constructor"``, same caller and line, goes to the ONE
declared ``init`` the call selects (``construction.chosen_initializer``).
The Swift analyzer, for a construction in the type's own file, still draws
that second edge as ``instantiates``: the in-file expectations below say so,
and change when the analyzer takes the pass's shape. Two Swift rules of the core
decide which inits are in question:

* the candidates (``construction.initializers_by_name``): an init written in
  a type's body is that type's (the innermost one around it); one written in
  an ``extension`` is the type's whose chain the extension names; where two
  types share that chain the holder is the one the call's file names (its
  own module's before an imported one's), an extension is the type's its own
  file names the same way, and none is chosen where the call's file names
  neither or both, or an extension whose type is undecided may be the
  holder's; an extension of a library type a repository type shadows gives
  no candidate;
* the competitor row (``construction._swift_undeclared_may_run``): a struct's
  memberwise init, a class's inherited ones, a macro's, and the ones a
  library protocol supplies, each by its own rule.

The unit tests read the two rules on symbols; the pass tests run the Swift
analyzer, the containment linker and the inherited-calls pass. Each has a
control.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from hypergumbo_core.construction import (
    _CONSTRUCTED_BY_A_CALL_LANGUAGES,
    ConstructionWorld,
    _swift_undeclared_may_run,
    chooses_initializer,
    initializers_by_name,
    undeclared_initializer_competes,
)
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.containment import link_containment
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.overload_arity import PARAMETERS_KEY, parameter_entry
from hypergumbo_lang_mainstream.swift import analyze_swift


def _type(name: str, kind: str = "struct", *, path: str = "T.swift", lines: tuple[int, int] = (1, 20),
          qualified: Optional[str] = None, bases: Optional[list[str]] = None,
          decorators: Optional[list[str]] = None) -> Symbol:
    meta: dict[str, Any] = {}
    if bases:
        meta["base_classes"] = bases
    if decorators:
        meta["decorators"] = [{"name": d} for d in decorators]
    return Symbol(
        id=f"swift:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name.rsplit(".", 1)[-1],
        kind=kind, language="swift", path=path, qualified_name=qualified or name,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run", meta=meta,
    )


def _init(owner: str, line: int, labels: list[Optional[str]], *, path: str = "T.swift",
          modifiers: Optional[list[str]] = None, types: Optional[list[str]] = None) -> Symbol:
    short = owner.rsplit(".", 1)[-1]
    return Symbol(
        id=f"swift:{path}:{line}-{line}:{short}.init:constructor", name=f"{short}.init",
        kind="constructor", language="swift", path=path, qualified_name=f"{owner}.init",
        span=Span(start_line=line, end_line=line, start_col=4, end_col=40),
        origin="test", origin_run_id="test-run", modifiers=modifiers or [],
        meta={"arg_labels": labels,
              PARAMETERS_KEY: [parameter_entry(label or f"p{i}", (types or [])[i] if types else "Int")
                               for i, label in enumerate(labels)]},
    )


def _world(*symbols: Symbol) -> ConstructionWorld:
    types: dict[str, list[Symbol]] = {}
    inits: dict[str, list[Symbol]] = {}
    for symbol in symbols:
        if symbol.kind == "constructor":
            owner = (symbol.qualified_name or "").rsplit(".", 1)[0]
            inits.setdefault(owner.rsplit(".", 1)[-1], []).append(symbol)
        else:
            types.setdefault(symbol.name, []).append(symbol)
    return ConstructionWorld(
        types_named=lambda name: types.get(name, []),
        initializers_named=lambda name: inits.get(name, []),
        chain=lambda symbol: symbol.qualified_name or symbol.name,
    )


def _call(*labels: Optional[str]) -> dict[str, Any]:
    arguments = [{"label": label} if label else {} for label in labels]
    return {"argument_count": len(arguments), "arguments": arguments}


def _competes(constructed: Symbol, inits: list[Symbol], stated: Any, *rest: Symbol) -> bool:
    return _swift_undeclared_may_run(constructed, inits, stated, _world(constructed, *inits, *rest))


def test_swift_constructs_by_a_call_and_chooses() -> None:
    assert "swift" in _CONSTRUCTED_BY_A_CALL_LANGUAGES
    assert chooses_initializer("swift")


class TestTheCompetitorRow:
    def test_a_struct_with_no_init_in_its_body_has_the_memberwise_one(self) -> None:
        s = _type("S")
        in_extension = _init("S", 30, ["text"], path="E.swift")
        assert _competes(s, [in_extension], _call("text"))
        # Control: an init in the body takes the memberwise one away.
        assert not _competes(s, [_init("S", 3, ["a"]), in_extension], _call("text"))

    def test_the_memberwise_init_takes_only_labelled_arguments(self) -> None:
        """The memberwise initializer labels every parameter: a call with an
        unlabelled argument that is not the trailing closure cannot run it."""
        s = _type("S")
        unlabelled = _init("S", 30, [None], path="E.swift")
        assert not _competes(s, [unlabelled], _call(None))
        trailing = {"argument_count": 2, "arguments": [
            {"label": "a"}, {"shape": "lambda", "trailing": True},
        ]}
        assert _competes(s, [unlabelled], trailing)
        # Controls: a call of no argument, and one whose arguments are not stated.
        assert _competes(s, [unlabelled], _call())
        assert _competes(s, [unlabelled], {"argument_count": 1})

    def test_a_class_with_no_designated_init_in_its_body_inherits(self) -> None:
        c = _type("C", "class", bases=["Base"])
        base = _type("Base", "class", path="B.swift")
        convenience = _init("C", 3, ["y"], modifiers=["convenience"])
        assert _competes(c, [convenience], _call("y"), base)
        assert _competes(c, [], _call(), base)
        # Control: a designated init in the body.
        assert not _competes(c, [_init("C", 4, ["x"]), convenience], _call("y"), base)

    def test_a_class_whose_first_supertype_may_be_a_library_class(self) -> None:
        designated = _init("C", 3, ["x"])
        assert _competes(_type("C", "class", bases=["NSObject"]), [designated], _call("x"))
        # Control: a known protocol first.
        assert not _competes(_type("C", "class", bases=["Equatable"]), [designated], _call("x"))

    def test_an_init_a_repository_ancestor_declares_competes(self) -> None:
        """A subclass may inherit its superclass's inits (its convenience ones
        once it overrides every designated one), which are not its own
        candidates: one whose labels the call binds competes. This replaces a
        control that held a class with a repository superclass and a
        designated init of its own as never refused: right only where the
        superclass declares no init the call can take."""
        designated = _init("C", 3, ["x"])
        base = _type("Base", "class", path="B.swift")
        grand = _type("Grand", "class", path="G.swift")
        c = _type("C", "class", bases=["Base"])
        takes_x = _init("Base", 2, ["x"], path="B.swift", modifiers=["convenience"])
        assert _competes(c, [designated], _call("x"), base, takes_x)
        # Up the chain: the superclass's superclass.
        mid = _type("Base", "class", path="B.swift", bases=["Grand"])
        assert _competes(c, [designated], _call("x"), mid, grand, _init("Grand", 2, ["x"], path="G.swift"))
        # Controls: no ancestor init the labels bind; no ancestor init.
        assert not _competes(c, [designated], _call("x"), base, _init("Base", 2, ["y"], path="B.swift"))
        assert not _competes(c, [designated], _call("x"), base)

    def test_an_ancestors_library_superclass_competes(self) -> None:
        """``class Mid: LibBase {}`` / ``class Leaf: Mid { override init(_ a:
        Int) }``: Leaf inherits LibBase's convenience inits, which the run
        does not see, as ``class Leaf0: LibBase`` would. The question the
        constructed type's first base is asked, each repository ancestor's is
        asked too."""
        own = _init("Leaf", 3, [None])
        leaf = _type("Leaf", "class", bases=["Mid"])
        mid = _type("Mid", "class", path="M.swift", bases=["LibBase"])
        assert _competes(leaf, [own], _call(None), mid)
        # Two levels up.
        upper = _type("Mid", "class", path="M.swift", bases=["Top"])
        top = _type("Top", "class", path="P.swift", bases=["UIButton"])
        assert _competes(leaf, [own], _call(None), upper, top)
        # Controls: the ancestor's first base a repository class with no init
        # the call takes; a known protocol; no base at all.
        a2 = _type("A2", "class", path="A.swift")
        assert not _competes(leaf, [own], _call(None),
                             _type("Mid", "class", path="M.swift", bases=["A2"]), a2,
                             _init("A2", 2, ["k"], path="A.swift"))
        assert not _competes(leaf, [own], _call(None),
                             _type("Mid", "class", path="M.swift", bases=["Equatable"]))
        assert not _competes(leaf, [own], _call(None), _type("Mid", "class", path="M.swift"))
        # A repository protocol first: no superclass, so no library init.
        assert not _competes(leaf, [own], _call(None),
                             _type("Mid", "class", path="M.swift", bases=["RepoP"]),
                             _type("RepoP", "protocol", path="P.swift"))

    def test_an_ancestors_conformance_is_the_subclasss(self) -> None:
        """A protocol extension's init reaches a subclass through its
        superclass's conformance, as through its own."""
        proto = _type("PE", "protocol", path="P.swift")
        from_extension = _init("PE", 30, [None], path="X.swift")
        base = _type("B5", "class", path="B.swift", bases=["PE"])
        d5 = _type("D5", "class", bases=["B5"])
        own = _init("D5", 3, [None])
        assert _competes(d5, [own], _call(None), base, proto, from_extension)
        # Control: the superclass conforms to nothing.
        assert not _competes(d5, [own], _call(None), _type("B5", "class", path="B.swift"))

    def test_an_attribute_not_the_languages_own_may_be_a_macro(self) -> None:
        own = _init("S", 3, ["c"])
        assert _competes(_type("S", decorators=["DependencyClient"]), [own], _call("c"))
        assert _competes(_type("S", decorators=["Observable", "MainActor"]), [own], _call("c"))
        # Controls: the language's own attributes, as ``language_attributes``
        # tables them (one the row did not list before, an underscored one).
        for attribute in ("available", "UIApplicationMain", "_alwaysEmitIntoClient"):
            assert not _competes(_type("S", decorators=[attribute]), [own], _call("c")), attribute

    def test_a_supplying_protocol_competes_where_its_labels_bind(self) -> None:
        coded = _type("S", bases=["Decodable"])
        own = _init("S", 3, ["v"])
        assert _competes(coded, [own], _call("from"))
        # Controls: labels the supplied init cannot take; a call stating no
        # arguments may be any; a written ``init(from:)`` of a ``Decoder``
        # answers the required one.
        assert not _competes(coded, [own], _call("v"))
        assert _competes(coded, [own], {"argument_count": 1})
        assert not _competes(coded, [own, _init("S", 4, ["from"], types=["Decoder"])], _call("from"))

    def test_a_required_shape_is_answered_only_by_an_init_of_its_type(self) -> None:
        """A declared init of a required shape's labels answers it only when
        its parameter is of the type the protocol demands; one of another
        type is an overload, and the synthesized one still competes."""
        coded = _type("S", bases=["Decodable"])
        for written in ("Decoder", "any Decoder", "Swift.Decoder", "any  Swift.Decoder"):
            assert not _competes(coded, [_init("S", 4, ["from"], types=[written])], _call("from")), written
        for written in ("Data", "some Decoder", ""):
            assert _competes(coded, [_init("S", 4, ["from"], types=[written])], _call("from")), written
        # An enum's ``init?(rawValue:)`` takes its raw type, the first name of its clause.
        level = _type("Level", "enum", bases=["Int", "Codable"])
        assert _competes(level, [_init("Level", 3, ["rawValue"], types=["String"])], _call("rawValue"))
        assert not _competes(level, [_init("Level", 3, ["rawValue"], types=["Int"])], _call("rawValue"))
        assert not _competes(level, [_init("Level", 3, ["rawValue"], types=["Swift.Int"])], _call("rawValue"))
        # The requirement's own name for the raw type is the raw type.
        for written in ("RawValue", "Self.RawValue"):
            assert not _competes(level, [_init("Level", 3, ["rawValue"], types=[written])],
                                 _call("rawValue")), written
        # A first name that is a repository protocol, or a library protocol
        # the row knows (``CodingKey``), is no raw type: the declared init is
        # the conformance's.
        proto = _type("P", "protocol", path="P.swift")
        late = _type("E", "enum", bases=["P", "Int"])
        assert not _competes(late, [_init("E", 3, ["rawValue"], types=["String"])],
                             _call("rawValue"), proto)
        keyed = _type("CK", "enum", bases=["CodingKey"])
        assert not _competes(keyed, [_init("CK", 3, ["rawValue"], types=["String"])], _call("rawValue"))
        # ``CodingKey`` supplies ``init?(stringValue:)`` and ``init?(intValue:)``:
        # a call of either competes where the enum declares neither, and a
        # declared one answers it.
        assert _competes(keyed, [], _call("stringValue"))
        assert _competes(keyed, [], _call("intValue"))
        assert not _competes(keyed, [_init("CK", 3, ["stringValue"], types=["String"])],
                             _call("stringValue"))
        # Where the protocol fixes no type (a struct's ``RawValue``, an enum
        # with no raw type conforming itself (swift-nio's ``HTTPMethod``), a
        # literal's associated type), the declared init decides it.
        raw = _type("M", bases=["RawRepresentable"])
        assert not _competes(raw, [_init("M", 3, ["rawValue"], types=["String"])], _call("rawValue"))
        method = _type("HTTPMethod", "enum", bases=["Equatable", "Sendable", "RawRepresentable"])
        assert not _competes(method, [_init("HTTPMethod", 3, ["rawValue"], types=["String"])],
                             _call("rawValue"))
        literal = _type("L", bases=["ExpressibleByStringLiteral"])
        assert not _competes(literal, [_init("L", 3, ["stringLiteral"], types=["String"])],
                             _call("stringLiteral"))

    def test_a_protocol_extensions_init_competes_whatever_is_declared(self) -> None:
        coll = _type("S", bases=["RangeReplaceableCollection"])
        own = [_init("S", 3, []), _init("S", 4, [None])]
        # ``init(_:)`` comes from the protocol's extension, beside a declared one.
        assert _competes(coll, own, _call(None))
        # ``init()`` is required: the declared one is it.
        assert not _competes(coll, own, _call())

    def test_through_a_repository_protocol_that_refines_one(self) -> None:
        refining = _type("Coded", "protocol", path="P.swift", bases=["Swift.Decodable"])
        s = _type("S", bases=["Coded"])
        own = _init("S", 3, ["v"])
        assert _competes(s, [own], _call("from"), refining)
        assert not _competes(s, [own], _call("v"), refining)

    def test_a_supertype_met_twice_is_read_once(self) -> None:
        # ``Decodable`` written on the type and refined by its protocol.
        refining = _type("Coded", "protocol", path="P.swift", bases=["Decodable"])
        s = _type("S", bases=["Coded", "Decodable"])
        own = _init("S", 3, ["v"])
        assert _competes(s, [own], _call("from"), refining)
        assert not _competes(s, [own], _call("v"), refining)

    def test_a_protocol_met_under_two_spellings_is_read_once(self) -> None:
        # ``struct S: P, Q`` with ``protocol Q: Mod.P``: the second spelling
        # finds the protocol already met, and its extension's init is read
        # once: ``S(p:)`` competes, ``S(q:)`` (the type's own) does not.
        proto = _type("P", "protocol", path="P.swift", lines=(1, 3))
        refining = _type("Q", "protocol", path="Q.swift", bases=["Mod.P"])
        from_extension = _init("P", 5, ["p"], path="P.swift")
        s = _type("S", bases=["P", "Q"])
        own = _init("S", 3, ["q"])
        assert _competes(s, [own], _call("p"), proto, refining, from_extension)
        assert not _competes(s, [own], _call("q"), proto, refining, from_extension)

    def test_an_ancestor_whose_initializers_cannot_be_placed_competes(self) -> None:
        # ``class Leaf: Mid`` where two classes of the chain ``Mid`` exist
        # (under ``#if``) beside an extension init of ``Mid``: which inits
        # ``Mid`` has, and so which ``Leaf`` may inherit, is not known, and
        # ``Leaf``'s own init is not chosen.
        own = _init("Leaf", 3, [None])
        leaf = _type("Leaf", "class", bases=["Mid"])
        twin = _type("Mid", "class", path="M.swift", lines=(1, 3))
        other = _type("Mid", "class", path="M.swift", lines=(5, 7))
        extension = _init("Mid", 9, ["k"], path="E.swift")
        assert _competes(leaf, [own], _call(None), twin, other, extension)
        # Control: one ``Mid``, whose extension's init does not take the call.
        assert not _competes(leaf, [own], _call(None), twin, extension)

    def test_an_integer_protocol_competes_with_any_call(self) -> None:
        own = _init("S", 3, ["v"])
        assert _competes(_type("S", bases=["FixedWidthInteger"]), [own], _call("v"))
        assert not _competes(_type("S", bases=["Hashable"]), [own], _call("v"))

    def test_an_enum_that_may_have_a_raw_type(self) -> None:
        raw = _type("E", "enum", bases=["String"])
        own = _init("E", 3, ["custom"])
        assert _competes(raw, [own], _call("rawValue"))
        assert not _competes(raw, [own], _call("custom"))
        # Control: an enum that conforms to a repository protocol only.
        proto = _type("P", "protocol", path="P.swift")
        assert not _competes(_type("E", "enum", bases=["P"]), [own], _call("rawValue"), proto)

    def test_an_init_a_repository_protocols_extension_declares(self) -> None:
        proto = _type("P", "protocol", path="P.swift", lines=(1, 3))
        from_extension = _init("P", 5, ["p"], path="P.swift")
        s = _type("S", bases=["P"])
        own = _init("S", 3, ["q"])
        assert _competes(s, [own], _call("p"), proto, from_extension)
        assert not _competes(s, [own], _call("q"), proto, from_extension)
        # Control: an init the protocol REQUIRES (in its body) is the type's
        # to declare.
        required = _init("P", 2, ["p"], path="P.swift")
        assert not _competes(s, [own], _call("p"), proto, required)

    def test_with_no_world_every_supertype_is_a_librarys(self) -> None:
        own = _init("S", 3, ["v"])
        assert undeclared_initializer_competes(_type("S", bases=["Codable"]), [own], _call("from"))
        assert not undeclared_initializer_competes(_type("S", bases=["Codable"]), [own], _call("v"))


class TestTheCandidates:
    def test_the_body_and_the_extensions_of_the_one_type_of_the_chain(self) -> None:
        bag = _type("Bag")
        own = _init("Bag", 3, ["items"])
        extension = _init("Bag", 2, ["count"], path="E.swift")
        assert initializers_by_name(bag, _world(bag, own, extension)) == [own, extension]

    def test_an_extension_of_a_shadowed_library_type_is_no_candidate(self) -> None:
        # ``extension Result`` extends Swift's ``Result``: the repository's
        # ``PathMonitor.Result`` is written whole by any extension of it.
        nested = _type("PathMonitor.Result", lines=(2, 4))
        own = _init("PathMonitor.Result", 3, ["r"])
        library = _init("Result", 1, ["z"], path="E.swift")
        assert initializers_by_name(nested, _world(nested, own, library)) == [own]

    def test_two_types_of_one_chain_with_an_extension_init_choose_nothing(self) -> None:
        twin = _type("Twin", lines=(2, 4))
        other = _type("Twin", lines=(6, 8))
        extension = _init("Twin", 1, ["x"], path="E.swift")
        assert initializers_by_name(twin, _world(twin, other, extension)) is None
        # Control: no extension declares one: each body's are its own.
        own = _init("Twin", 3, ["a"])
        assert initializers_by_name(twin, _world(twin, other, own)) == [own]

    def test_two_types_of_one_chain_the_call_sees_one_of(self) -> None:
        """Two modules each declare ``FileType`` and an extension init of it
        (swift-nio's ``NIOFS`` and ``_NIOFileSystem``). The call's file sees
        one of them (its own module, or one it imports): that one's inits,
        its extension's included. Seeing both, or none: nothing."""
        mine = _type("FileType", path="A/T.swift", lines=(1, 3))
        theirs = _type("FileType", path="B/T.swift", lines=(1, 3))
        own = _init("FileType", 2, [None], path="A/T.swift")
        extension = _init("FileType", 5, ["mode"], path="A/T.swift")
        other_own = _init("FileType", 2, [None], path="B/T.swift")
        other_extension = _init("FileType", 5, ["mode"], path="B/T.swift")
        # ``X`` extends ``A``'s type; only a file importing ``X`` runs its init.
        elsewhere = _init("FileType", 1, ["raw"], path="X/E.swift")
        imports = {"C/U.swift": {"A", "B"}, "D/U.swift": {"A"}, "E/U.swift": set(),
                   "X/E.swift": {"A"}, "Y/U.swift": {"A", "X"}}

        def sees(path: str, declared: str) -> bool:
            module = declared.split("/")[0]
            return path.split("/")[0] == module or module in imports.get(path, set())

        world = _world(
            mine, theirs, own, extension, other_own, other_extension, elsewhere,
        )._replace(
            sees=sees,
            same_module=lambda path, declared: path.split("/")[0] == declared.split("/")[0],
        )
        for caller in ("A/U.swift", "D/U.swift"):
            assert initializers_by_name(mine, world, caller) == [own, extension], caller
        assert initializers_by_name(mine, world, "Y/U.swift") == [own, extension, elsewhere]
        assert initializers_by_name(theirs, world, "B/U.swift") == [other_own, other_extension]
        # Controls: a file that imports both modules, or neither; a caller
        # not stated; a world that cannot tell who sees what.
        assert initializers_by_name(mine, world, "C/U.swift") is None
        assert initializers_by_name(mine, world, "E/U.swift") is None
        assert initializers_by_name(mine, world) is None
        assert initializers_by_name(mine, world._replace(sees=None), "A/U.swift") is None

    def test_a_modules_own_type_shadows_an_imported_one(self) -> None:
        """Swift resolves a name to the file's own module's type before an
        imported one: for the CALL (which type it constructs) and for an
        EXTENSION (which type it extends). ``A``'s ``Ext.swift`` imports
        ``B`` and still extends ``A``'s ``FileType``; ``E`` declares its own
        and imports ``A``, so its calls construct ``E``'s. An extension in
        ``C``, which declares none and imports both, extends a type the run
        cannot tell: a call that sees it chooses nothing."""
        mine = _type("FileType", path="A/T.swift", lines=(1, 3))
        theirs = _type("FileType", path="B/T.swift", lines=(1, 3))
        local = _type("FileType", path="E/T.swift", lines=(1, 3))
        own = _init("FileType", 2, [None], path="A/T.swift")
        extension = _init("FileType", 3, [None], path="A/Ext.swift")
        their_own = _init("FileType", 2, ["raw"], path="B/T.swift")
        local_own = _init("FileType", 2, ["e"], path="E/T.swift")
        undecided = _init("FileType", 4, ["c"], path="C/E.swift")
        imports = {"A/Ext.swift": {"B"}, "D/U.swift": {"A"}, "E/U.swift": {"A"},
                   "C/E.swift": {"A", "B"}, "F/U.swift": {"A", "C"}}

        def module(path: str) -> str:
            return path.split("/")[0]

        def same_module(path: str, declared: str) -> bool:
            return module(path) == module(declared)

        def sees(path: str, declared: str) -> bool:
            return same_module(path, declared) or module(declared) in imports.get(path, set())

        world = _world(
            mine, theirs, local, own, extension, their_own, local_own, undecided,
        )._replace(sees=sees, same_module=same_module)
        # The extension in ``A`` extends ``A``'s type, for a caller in ``A``
        # and for one importing ``A`` alone.
        for caller in ("A/U.swift", "D/U.swift"):
            assert initializers_by_name(mine, world, caller) == [own, extension], caller
        # A caller whose module declares the name constructs its own type.
        assert initializers_by_name(local, world, "E/U.swift") == [local_own]
        assert initializers_by_name(mine, world, "E/U.swift") is None
        # ``C``'s extension may extend ``A``'s type: a call seeing it
        # chooses nothing, whatever it states.
        assert initializers_by_name(mine, world, "F/U.swift") is None
        # Controls: without ``same_module`` no own module is known, and a
        # file seeing two types decides nothing.
        assert initializers_by_name(
            mine, world._replace(same_module=None), "D/U.swift",
        ) is None

    def test_an_init_belongs_to_the_innermost_type_around_it(self) -> None:
        outer = _type("Inner", lines=(1, 10))
        inner = _type("Inner.Inner", lines=(3, 6))
        deep = _init("Inner.Inner", 4, ["d"])
        top = _init("Inner", 8, ["t"])
        world = _world(outer, inner, deep, top)
        assert initializers_by_name(inner, world) == [deep]
        assert initializers_by_name(outer, world) == [top]


def _linked(
    tmp_path: Path, files: dict[str, str], others: tuple[Symbol, ...] = (),
) -> tuple[dict[str, Symbol], list[Edge]]:
    """The Swift analyzer, then the containment linker and the inherited-calls
    pass; ``others``: symbols of other languages in the same run."""
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    result = analyze_swift(tmp_path)
    edges = list(result.edges)
    symbols = [*result.symbols, *others]
    for link in (link_containment, link_inherited_calls):
        edges += link(LinkerContext(
            repo_root=tmp_path, symbols=symbols, edges=edges,
            import_scopes=result.import_scopes,
        )).edges
    return {s.id: s for s in result.symbols}, edges


def _drawn(symbols: dict[str, Symbol], edges: list[Edge], line: int) -> list[tuple[str, str, int]]:
    """``(edge type, target name, target line)`` of every resolved call-family
    edge ``use`` has at ``line``, by target name (the type before its
    ``init``)."""
    return sorted(
        ((e.edge_type, symbols[e.dst].name, symbols[e.dst].span.start_line)
         for e in edges
         if e.is_resolved and e.edge_type in ("calls", "instantiates") and e.dst in symbols
         and symbols[e.src].name == "use" and e.line == line),
        key=lambda d: (d[1], d[2], d[0]),
    )


#: The label of the edge to the chosen init: the pass's (across files) and
#: the Swift analyzer's (in the type's own file), until the analyzer takes
#: the pass's shape.
ACROSS, IN_FILE = "calls", "instantiates"


_TYPES = """\
import Foundation
struct Own {
    init(a: Int) {}
}
struct Memberwise { let a: Int }
extension Memberwise { init(b: Int) { self.init(a: b) } }
class Designated { init(x: Int) {} }
class FromObjC: NSObject { init(z: Int) { super.init() } }
struct Coded { init(v: Int) {} }
extension Coded: Decodable {}
@DependencyClient struct Client { init(c: Int) {} }
struct Grown {
    init(g: Int) {}
}
"""

_MORE = """\
extension Grown { init(h: String) { self.init(g: 0) } }
"""

_USE = """\
func use(decoder: Decoder) throws {
    _ = Own(a: 1)
    _ = Memberwise(b: 1)
    _ = Designated(x: 1)
    _ = FromObjC(z: 1)
    _ = Coded(v: 1)
    _ = try Coded(from: decoder)
    _ = Client(c: 1)
    _ = Grown(h: "s")
}
"""


class TestThePassDrawsTheConstruction:
    def test_across_files(self, tmp_path: Path) -> None:
        symbols, edges = _linked(tmp_path, {"Types.swift": _TYPES, "More.swift": _MORE,
                                            "Use.swift": _USE})
        assert _drawn(symbols, edges, 2) == [("instantiates", "Own", 2), (ACROSS, "Own.init", 3)]
        (chosen,) = [e for e in edges if e.line == 2 and e.dst.endswith(":Own.init:constructor")]
        assert chosen.meta == {"call_construct": "constructor"}
        # An extension's init, in another file, of the one type of its chain.
        assert _drawn(symbols, edges, 9) == [
            ("instantiates", "Grown", 12), (ACROSS, "Grown.init", 1),
        ]
        assert _drawn(symbols, edges, 4) == [
            ("instantiates", "Designated", 7), (ACROSS, "Designated.init", 7),
        ]
        assert _drawn(symbols, edges, 6) == [
            ("instantiates", "Coded", 9), (ACROSS, "Coded.init", 9),
        ]
        # The row refuses: the memberwise init, a library superclass, a
        # supplied ``init(from:)``, a macro.
        for line, name in ((3, "Memberwise"), (5, "FromObjC"), (7, "Coded"), (8, "Client")):
            assert [d[1] for d in _drawn(symbols, edges, line)] == [name], line

    def test_in_one_file_the_analyzer_draws_the_same(self, tmp_path: Path) -> None:
        """The same calls in the types' own file: the analyzer's in-file
        construction asks the same chooser, so every site lands on the same
        targets (the analyzer's label for the init: ``IN_FILE``)."""
        symbols, edges = _linked(tmp_path, {"Types.swift": _TYPES + _USE, "More.swift": _MORE})
        shift = _TYPES.count("\n")
        across = {
            2: [("instantiates", "Own", 2), (IN_FILE, "Own.init", 3)],
            4: [("instantiates", "Designated", 7), (IN_FILE, "Designated.init", 7)],
            6: [("instantiates", "Coded", 9), (IN_FILE, "Coded.init", 9)],
            9: [("instantiates", "Grown", 12), (IN_FILE, "Grown.init", 1)],
        }
        for line, expected in across.items():
            assert _drawn(symbols, edges, line + shift) == expected, line
        for line, name in ((3, "Memberwise"), (5, "FromObjC"), (7, "Coded"), (8, "Client")):
            assert [d[1] for d in _drawn(symbols, edges, line + shift)] == [name], line

    def test_a_definite_mismatch_drops_the_last_init(self, tmp_path: Path) -> None:
        # A closure is no ``Int`` (``argument_fit``: a builtin value type):
        # the lone init is not what ran, so the type edge stands alone.
        files = {
            "T.swift": "struct Foo {\n    init(_ v: Int) {}\n}\n"
                       "struct Bar {\n    init(_ f: () -> Int) {}\n}\n",
            "U.swift": "func use() {\n    _ = Foo { 1 }\n    _ = Bar { 1 }\n}\n",
        }
        symbols, edges = _linked(tmp_path, files)
        assert [d[1] for d in _drawn(symbols, edges, 2)] == ["Foo"]
        # Control: a function-typed parameter takes it.
        assert [d[1] for d in _drawn(symbols, edges, 3)] == ["Bar", "Bar.init"]

    def test_two_types_of_one_chain_beside_an_extension_init_choose_nothing(
        self, tmp_path: Path,
    ) -> None:
        # A Kotlin class of the same name in the run is no holder of it.
        kotlin = Symbol(
            id="kotlin:K.kt:1-3:Twin:class", name="Twin", kind="class", language="kotlin",
            path="K.kt", qualified_name="Twin",
            span=Span(start_line=1, end_line=3, start_col=0, end_col=0),
            origin="test", origin_run_id="test-run",
        )
        twins = ("#if os(Linux)\nstruct Twin { init(a: Int) {} }\n#else\n"
                 "struct Twin { init(a: Int) {} }\n#endif\n")
        use = {"U.swift": "func use() {\n    _ = Twin(a: 1)\n}\n"}
        symbols, edges = _linked(tmp_path / "ext", {
            "T.swift": twins, "E.swift": "extension Twin { init(b: Int) { self.init(a: b) } }\n",
            **use,
        }, (kotlin,))
        assert [d[:2] for d in _drawn(symbols, edges, 2)] == [("instantiates", "Twin")]
        # Control: no extension declares one, and each body's init is its own.
        symbols, edges = _linked(tmp_path / "plain", {"T.swift": twins, **use}, (kotlin,))
        assert _drawn(symbols, edges, 2) == [
            ("instantiates", "Twin", 2), (ACROSS, "Twin.init", 2),
        ]

    def test_two_modules_of_one_type_name_the_calls_file_sees_one(
        self, tmp_path: Path,
    ) -> None:
        """swift-nio's shape: modules ``A`` and ``B`` each declare
        ``FileType``, with an init in its body and one in an extension. A
        call in ``A`` (in the type's file, or another), or in a module that
        imports only ``A``, runs ``A``'s; one in a module importing both
        chooses nothing."""
        twin = ("public struct FileType {\n    init(_ w: Int) {}\n}\n"
                "extension FileType {\n    public init(mode: Int) { self.init(0) }\n"
                "    static let one = FileType(1)\n}\n")
        use = "func use() {\n    _ = FileType(mode: 1)\n}\n"
        files = {
            "Package.swift": (
                "// swift-tools-version:5.9\nimport PackageDescription\n"
                "let package = Package(name: \"Q\", targets: [\n"
                "  .target(name: \"A\"), .target(name: \"B\"),\n"
                "  .target(name: \"C\", dependencies: [\"A\", \"B\"]),\n"
                "  .target(name: \"D\", dependencies: [\"A\"]),\n])\n"
            ),
            "Sources/A/T.swift": twin, "Sources/B/T.swift": twin,
            "Sources/A/U.swift": use, "Sources/D/U.swift": "import A\n" + use,
            "Sources/C/U.swift": "import A\nimport B\n" + use,
        }
        symbols, edges = _linked(tmp_path, files)

        def drawn(path: str, line: int) -> list[tuple[str, str]]:
            return sorted(
                (symbols[e.dst].path, f"{symbols[e.dst].name}@{symbols[e.dst].span.start_line}")
                for e in edges
                if e.is_resolved and e.edge_type in ("calls", "instantiates") and e.dst in symbols
                and e.src.split(":")[1] == path and e.line == line
            )

        for module in ("A", "B"):
            # In the type's own file (the analyzer's in-file construction).
            assert drawn(f"Sources/{module}/T.swift", 6) == [
                (f"Sources/{module}/T.swift", "FileType.init@2"),
                (f"Sources/{module}/T.swift", "FileType@1"),
            ], module
        # Across files: its own module, and one importing only ``A``.
        assert drawn("Sources/A/U.swift", 2) == [
            ("Sources/A/T.swift", "FileType.init@5"), ("Sources/A/T.swift", "FileType@1"),
        ]
        assert drawn("Sources/D/U.swift", 3) == [
            ("Sources/A/T.swift", "FileType.init@5"), ("Sources/A/T.swift", "FileType@1"),
        ]
        # Control: a file importing both modules runs no init the run can name.
        assert not [d for d in drawn("Sources/C/U.swift", 4) if ".init@" in d[1]]

    def test_a_modules_own_type_shadows_an_imported_one(self, tmp_path: Path) -> None:
        """The re-check's shape: ``A`` declares ``FileType { init(_ w: Int) }``
        and, in a file that imports ``B``, ``extension FileType { init(_ s:
        String); init(text s: String) }``; ``B`` declares a ``FileType`` too.
        ``A``'s own type shadows ``B``'s, so the extension is ``A``'s, in
        ``A``'s own file and in a module importing ``A``: ``FileType(text:
        s)`` runs its init, and ``FileType(s)`` is ``init(_ w:)`` or ``init(_
        s:)``, which a Swift call's arguments (no stated types) do not tell
        apart, so neither is chosen. ``E`` declares its own ``FileType`` and
        imports ``A``: its call runs ``E``'s. ``C`` imports both and declares
        none: its extension's type is undecided, and a call that sees it
        chooses nothing, one its init could take or not."""
        use = ("func use(s: String) {\n    _ = FileType(s)\n    _ = FileType(text: s)\n}\n")
        files = {
            "Package.swift": (
                "// swift-tools-version:5.9\nimport PackageDescription\n"
                "let package = Package(name: \"Q\", targets: [\n"
                "  .target(name: \"B\"), .target(name: \"A\", dependencies: [\"B\"]),\n"
                "  .target(name: \"D\", dependencies: [\"A\"]),\n"
                "  .target(name: \"E\", dependencies: [\"A\"]),\n"
                "  .target(name: \"C\", dependencies: [\"A\", \"B\"]),\n"
                "  .target(name: \"F\", dependencies: [\"A\", \"C\"]),\n])\n"
            ),
            "Sources/B/T.swift": "public struct FileType {\n    public init(raw: Int) {}\n}\n",
            "Sources/A/T.swift": "public struct FileType {\n    public init(_ w: Int) {}\n}\n" + use,
            "Sources/A/Ext.swift": (
                "import B\nextension FileType {\n    public init(_ s: String) { self.init(0) }\n"
                "    public init(text s: String) { self.init(0) }\n}\n"
            ),
            "Sources/D/U.swift": "import A\n" + use,
            "Sources/E/T.swift": (
                "import A\npublic struct FileType {\n    public init(e: Int) {}\n}\n"
                "func use() {\n    _ = FileType(e: 1)\n}\n"
            ),
            "Sources/E/U.swift": "import A\nfunc use() {\n    _ = FileType(e: 1)\n}\n",
            "Sources/C/E.swift": (
                "import A\nimport B\nextension FileType {\n    public init(c: Int) {}\n}\n"
            ),
            "Sources/F/U.swift": (
                "import A\nimport C\nfunc use() {\n    _ = FileType(c: 1)\n"
                "    _ = FileType(text: \"t\")\n}\n"
            ),
        }
        symbols, edges = _linked(tmp_path, files)

        def inits(path: str, line: int) -> list[str]:
            return sorted(
                f"{symbols[e.dst].path}:{symbols[e.dst].span.start_line}"
                for e in edges
                if e.is_resolved and e.edge_type in ("calls", "instantiates") and e.dst in symbols
                and e.src.split(":")[1] == path and e.line == line
                and symbols[e.dst].kind == "constructor"
            )

        for path, line in (("Sources/A/T.swift", 5), ("Sources/D/U.swift", 3)):
            assert inits(path, line) == [], path
            assert inits(path, line + 1) == ["Sources/A/Ext.swift:4"], path
        for path, line in (("Sources/E/T.swift", 6), ("Sources/E/U.swift", 3)):
            assert inits(path, line) == ["Sources/E/T.swift:3"], path
        # ``C``'s extension may be ``A``'s: no init, for a call its init
        # could take (``c:``) and for one it could not (``text:``).
        assert inits("Sources/F/U.swift", 4) == []
        assert inits("Sources/F/U.swift", 5) == []

    def test_two_apps_of_one_type_name_each_runs_its_own(self, tmp_path: Path) -> None:
        """swift-composable-architecture's shape: two Xcode apps each declare
        ``Transcription`` with an extension init. Each app's call runs its
        own app's init, in the type's file and in another."""
        types = ("struct Transcription {\n    var text: String\n}\n"
                 "extension Transcription {\n    init(_ r: Int) { self.text = \"\" }\n}\n"
                 "func make(r: Int) -> Transcription { Transcription(r) }\n")
        files: dict[str, str] = {}
        for app in ("AppOne", "AppTwo"):
            files[f"{app}/{app}.xcodeproj/project.pbxproj"] = (
                "/* Begin PBXNativeTarget section */\n"
                f"\t\tAAA /* {app} */ = {{\n\t\t\tisa = PBXNativeTarget;\n"
                f"\t\t\tbuildPhases = (\n\t\t\t);\n\t\t\tname = {app};\n\t\t}};\n"
            )
            files[f"{app}/{app}/Models.swift"] = types
            files[f"{app}/{app}/Use.swift"] = "func use(r: Int) {\n    _ = Transcription(r)\n}\n"
        symbols, edges = _linked(tmp_path, files)
        for app in ("AppOne", "AppTwo"):
            models = f"{app}/{app}/Models.swift"
            for path, line in ((models, 7), (f"{app}/{app}/Use.swift", 2)):
                assert sorted(
                    (symbols[e.dst].path, symbols[e.dst].name)
                    for e in edges
                    if e.is_resolved and e.edge_type in ("calls", "instantiates") and e.dst in symbols
                    and symbols[e.src].path == path and e.line == line
                ) == [(models, "Transcription"), (models, "Transcription.init")], (path, line)

    def test_a_disfavoured_init_decides_no_construction(self, tmp_path: Path) -> None:
        """Across files the pass's initializer screen does not read
        ``@_disfavoredOverload`` either: an argument of unknown type ties."""
        files = {
            "T.swift": "struct Del {\n    init(a: Int) {}\n"
                       "    @_disfavoredOverload init(a: String) {}\n}\n",
            "U.swift": "func use(q: Q) {\n    _ = Del(a: q)\n    _ = Del(a: 1)\n}\n",
        }
        symbols, edges = _linked(tmp_path, files)
        assert _drawn(symbols, edges, 2) == [("instantiates", "Del", 1)]

    def test_a_disfavoured_init_alone_taking_the_labels_is_chosen(self, tmp_path: Path) -> None:
        """Control of the rule above: ``@_disfavoredOverload`` only loses to
        another init that takes the call; one that ALONE takes the labels
        runs, in one file and across files."""
        types = ("struct D1 {\n    init(a: Int) {}\n"
                 "    @_disfavoredOverload init(b: String) {}\n}\n")
        use = 'func use() {\n    _ = D1(b: "x")\n}\n'
        for files, shift in (({"T.swift": types, "U.swift": use}, 0),
                             ({"T.swift": types + use}, types.count("\n"))):
            symbols, edges = _linked(tmp_path / str(shift), files)
            assert _drawn(symbols, edges, 2 + shift) == [
                ("instantiates", "D1", 1), (IN_FILE if shift else ACROSS, "D1.init", 3),
            ]

    def test_an_inherited_init_refuses_in_file_and_across(self, tmp_path: Path) -> None:
        """The review's shapes: ``D3("s")`` runs ``B3``'s convenience init,
        which ``D3`` inherits by overriding every designated one; ``D5(v)``
        may run ``PE``'s extension init through ``B5``'s conformance."""
        types = ("class B3 { init(_ a: Int) {}\n"
                 "    convenience init(_ s: String) { self.init(0) } }\n"
                 "class D3: B3 { override init(_ a: Int) { super.init(a) } }\n"
                 "protocol PE { init() }\n"
                 "extension PE { init(_ v: Int) { self.init() } }\n"
                 "class B5: PE { required init() {} }\n"
                 "class D5: B5 { init(_ s: String) { super.init() }\n"
                 "    required init() { super.init() } }\n"
                 "class B6 { init(k: Int) {} }\n"
                 "class D6: B6 { init(_ s: String) { super.init(k: 0) } }\n")
        use = 'func use(v: V) {\n    _ = D3("s")\n    _ = D5(v)\n    _ = D6("s")\n}\n'
        for files, shift in (({"T.swift": types, "U.swift": use}, 0),
                             ({"T.swift": types + use}, types.count("\n"))):
            symbols, edges = _linked(tmp_path / str(shift), files)
            assert [d[1] for d in _drawn(symbols, edges, 2 + shift)] == ["D3"]
            assert [d[1] for d in _drawn(symbols, edges, 3 + shift)] == ["D5"]
            # Control: no ancestor init the labels bind.
            assert [d[1] for d in _drawn(symbols, edges, 4 + shift)] == ["D6", "D6.init"]

    def test_an_ancestors_library_superclass_refuses_in_file_and_across(
        self, tmp_path: Path,
    ) -> None:
        """The review's shape: ``Leaf: Mid: LibBase`` (a library class).
        Leaf, overriding the designated init it inherits, inherits
        LibBase's convenience inits, so ``Leaf(1)`` chooses no init (the declared one takes the
        argument too); with a
        repository grandparent (``Leaf2: Mid2: A2``) whose inits the labels
        do not take, the declared one is chosen."""
        types = ("class Mid: LibBase {}\n"
                 "class Leaf: Mid {\n    override init(_ a: Int) { super.init(a) }\n}\n"
                 "class A2 { init(k: Int) {} }\n"
                 "class Mid2: A2 {}\n"
                 "class Leaf2: Mid2 {\n    init(_ a: Int) { super.init(k: a) }\n}\n")
        use = "func use() {\n    _ = Leaf(1)\n    _ = Leaf2(1)\n}\n"
        for files, shift in (({"T.swift": types, "U.swift": use}, 0),
                             ({"T.swift": types + use}, types.count("\n"))):
            symbols, edges = _linked(tmp_path / str(shift), files)
            assert [d[1] for d in _drawn(symbols, edges, 2 + shift)] == ["Leaf"]
            assert [d[1] for d in _drawn(symbols, edges, 3 + shift)] == ["Leaf2", "Leaf2.init"]

    def test_a_generic_parameter_named_like_a_type_constructs_nothing(
        self, tmp_path: Path,
    ) -> None:
        """Another file's ``struct Value``, and ``Value`` a generic parameter
        where the call is written: no stub is reported, so the pass binds
        nothing to the struct."""
        types = "struct Value {\n    init() {}\n    init(v: Int) {}\n}\n"
        use = ("func make<Value>(_ t: Value.Type) -> Value {\n"
               "    let a = Value.init()\n    let b: Value = .init()\n    let c = Value()\n"
               "    _ = (b, c)\n    return a\n}\n"
               "struct Cache<Value> {\n    func fresh() -> Value { Value.init() }\n}\n"
               "func use() {\n    _ = Value.init()\n}\n")
        symbols, edges = _linked(tmp_path, {"T.swift": types, "U.swift": use})

        def at(line: int) -> list[tuple[str, str]]:
            return sorted(
                (e.edge_type, e.dst.split(":")[-2]) for e in edges
                if e.edge_type in ("calls", "instantiates") and e.line == line
                and e.src.split(":")[1] == "U.swift"
            )

        for line in (2, 3, 4, 9):
            assert at(line) == [], line
        # Control: ``use`` has no parameter of that name.
        assert [d[:2] for d in _drawn(symbols, edges, 12)] == [
            ("instantiates", "Value"), (ACROSS, "Value.init"),
        ]

    def test_an_unlabelled_call_is_no_memberwise_one(self, tmp_path: Path) -> None:
        types = ("struct M { let a: Int; let f: () -> Void }\n"
                 "extension M { init(_ v: Int) { self.init(a: v, f: {}) } }\n")
        use = "func use() {\n    _ = M(1)\n    _ = M(a: 1) { }\n}\n"
        symbols, edges = _linked(tmp_path, {"T.swift": types, "U.swift": use})
        assert [d[1] for d in _drawn(symbols, edges, 2)] == ["M", "M.init"]
        # Control: labelled, with a trailing closure: the memberwise one may run.
        assert [d[1] for d in _drawn(symbols, edges, 3)] == ["M"]

    def test_the_shapes_the_review_found_untested(self, tmp_path: Path) -> None:
        """An actor, an ``OptionSet``, a function reference, a local function
        named as a type, a closure no init takes: what each draws in one
        file and across files."""
        types = ("actor Z1 { var v = 0\n    init(v: Int) { self.v = v } }\n"
                 "actor Z2 { var v = 0 }\n"
                 "struct M1: OptionSet { let rawValue: Int\n"
                 "    init(rawValue: Int) { self.rawValue = rawValue } }\n"
                 "struct S1 { init(x: Int) {} }\n"
                 "struct R1 { init(a: Int) {} }\n"
                 "struct Cfg {}\n"
                 "struct W2 { init(_ c: Cfg) {} }\n")
        use = ("func use() {\n    _ = Z1(v: 1)\n    _ = Z2()\n    _ = M1(rawValue: 1)\n"
               "    _ = M1()\n    let f = S1.init(x:)\n    _ = S1.init(x: 2)\n"
               "    func R1(a: Int) -> Int { a }\n    _ = R1(a: 1)\n    _ = W2({ })\n}\n")
        shift = types.count("\n")
        across = _linked(tmp_path / "across", {"T.swift": types, "U.swift": use})
        in_file = _linked(tmp_path / "in", {"T.swift": types + use})
        for linked, at, label in ((across, 0, ACROSS), (in_file, shift, IN_FILE)):
            def drawn(line: int, linked=linked, at=at) -> list[tuple[str, str]]:
                return [d[:2] for d in _drawn(*linked, line + at)]
            # An actor is constructed as a class is; one with no init has ``init()``.
            assert drawn(2) == [("instantiates", "Z1"), (label, "Z1.init")]
            assert drawn(3) == [("instantiates", "Z2")]
            # ``OptionSet`` supplies ``init()``: only the labels of a declared init choose.
            assert drawn(4) == [("instantiates", "M1"), (label, "M1.init")]
            assert drawn(5) == [("instantiates", "M1")]
        # A function reference names an init without running it: no
        # construction (across files it is reported, unbound).
        assert [d[:2] for d in _drawn(*in_file, 6 + shift)] == [("calls", "S1.init")]
        # Across files the reference is reported (a stub at the line), unbound.
        assert [
            e for e in across[1]
            if not e.is_resolved and e.line == 6 and e.src.split(":")[1] == "U.swift"
            and e.edge_type == "calls"
        ]
        assert _drawn(*across, 6) == []
        for linked, at, label in ((across, 0, ACROSS), (in_file, shift, IN_FILE)):
            assert [d[:2] for d in _drawn(*linked, 7 + at)] == [
                ("instantiates", "S1"), (label, "S1.init"),
            ]
        # A local function named as a type: Swift calls the function. In one
        # file the analyzer's declared-name rule answers the file's type
        # (a pin of that rule's answer, not of the construction's); across
        # files the local function is called.
        assert [d[:2] for d in _drawn(*in_file, 9 + shift)] == [
            ("instantiates", "R1"), (IN_FILE, "R1.init"),
        ]
        assert [d[:2] for d in _drawn(*across, 9)] == [("calls", "R1")]
        # A closure, which ``init(_ c: Cfg)`` cannot take (the input does not
        # compile): in one file the analyzer knows ``Cfg`` is a struct and
        # chooses no init; across files the pass does not, and chooses it.
        assert [d[:2] for d in _drawn(*in_file, 10 + shift)] == [("instantiates", "W2")]
        assert [d[:2] for d in _drawn(*across, 10)] == [
            ("instantiates", "W2"), (ACROSS, "W2.init"),
        ]

    def test_a_construction_the_syntax_shows_across_files(self, tmp_path: Path) -> None:
        """``T<X>(..)``, ``T.init(..)`` and ``let x: T = .init(..)`` of
        another file's type are reported as ``instantiates`` stubs, which the
        pass binds as a bare ``T(..)``: the type, and the init it selects."""
        types = ("struct Box<V> { init(v: V) {} }\n"
                 "struct Plain { init(a: Int) {} }\n"
                 "func takes(_ p: Plain) {}\n")
        use = ("func use() {\n    _ = Box<Int>(v: 1)\n    _ = Plain.init(a: 2)\n"
               "    let p: Plain = .init(a: 3)\n    takes(.init(a: 4))\n}\n")
        symbols, edges = _linked(tmp_path, {"T.swift": types, "U.swift": use})
        assert [d[1] for d in _drawn(symbols, edges, 2)] == ["Box", "Box.init"]
        assert [d[1] for d in _drawn(symbols, edges, 3)] == ["Plain", "Plain.init"]
        assert [d[1] for d in _drawn(symbols, edges, 4)] == ["Plain", "Plain.init"]
        # Control: an implicit ``.init`` in argument position states no type:
        # it is reported (a stub at the line), and only ``takes`` is drawn.
        assert [
            e.dst.split(":")[-2] for e in edges
            if not e.is_resolved and e.line == 5 and e.src.split(":")[1] == "U.swift"
            and e.edge_type in ("calls", "instantiates")
        ].count("init") == 1
        assert _drawn(symbols, edges, 5) == [("calls", "takes", 3)]

