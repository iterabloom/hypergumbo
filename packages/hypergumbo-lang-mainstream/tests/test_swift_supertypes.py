# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/swift.py
"""What a Swift type states of its supertypes (``meta["base_classes"]``).

A supertype name is read whole, its dotted qualifier kept: ``Swift.Decodable``
is not ``Swift``, a module name no reader can tell from a supertype.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.swift import analyze_swift


def _types(tmp_path: Path, files: dict[str, str]) -> dict[str, dict]:
    """Analyse ``files`` and return each type's meta by its name."""
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    result = analyze_swift(tmp_path)
    return {
        s.name: dict(s.meta or {}) for s in result.symbols
        if s.kind in ("class", "struct", "enum", "protocol")
    }


class TestASupertypeNameIsReadWhole:
    def test_a_qualified_name_keeps_its_qualifier(self, tmp_path: Path) -> None:
        types = _types(tmp_path, {"A.swift": (
            "struct S: Swift.Decodable, Outer.Inner {}\n"
            "enum Outer { protocol Inner {} }\n"
        )})
        assert "S" in types
        assert types["S"]["base_classes"] == ["Swift.Decodable", "Outer.Inner"]

    def test_control_a_plain_and_a_generic_name_read_as_before(self, tmp_path: Path) -> None:
        types = _types(tmp_path, {"A.swift": (
            "class Base<T> {}\n"
            "protocol P {}\n"
            "class D: Base<Int>, P {}\n"
        )})
        assert types["D"]["base_classes"] == ["Base", "P"]


_DECLARED = """\
public protocol Shape { func area() -> Int }
extension Shape { public func describe() -> String { "s" } }
public struct Bag: Equatable {
    var items: [Int]
    public init(items: [Int]) { self.items = items }
}
public enum Plain { case a, b }
public enum Outer { public struct Inner {} }
enum Holder { struct Result {} }
public struct Result {}
"""

_EXTENDED = """\
extension Bag: RangeReplaceableCollection, Equatable {
    public init() { self.items = [] }
}
extension Bag: Decodable where Element: Decodable {}
extension Plain: Shape { public func area() -> Int { 1 } }
extension Outer.Inner: Hashable {}
extension Result: Sendable {}
extension Optional: Shape { public func area() -> Int { 0 } }
extension Shape: CustomStringConvertible {}
"""


class TestAnExtensionsConformanceIsTheTypes:
    def test_conformances_join_after_the_declarations_own(self, tmp_path: Path) -> None:
        types = _types(tmp_path, {"Decl.swift": _DECLARED, "Ext.swift": _EXTENDED})
        assert "Bag" in types
        # The declaration's own first, then each extension's in order, each
        # name once; a conditional conformance like any other.
        assert types["Bag"]["base_classes"] == [
            "Equatable", "RangeReplaceableCollection", "Decodable",
        ]
        assert types["Plain"]["base_classes"] == ["Shape"]

    def test_a_dotted_extension_name_is_the_nested_type(self, tmp_path: Path) -> None:
        for name, text in {"Decl.swift": _DECLARED, "Ext.swift": _EXTENDED}.items():
            (tmp_path / name).write_text(text)
        result = analyze_swift(tmp_path)
        bases = {s.qualified_name: (s.meta or {}).get("base_classes") for s in result.symbols
                 if s.kind == "struct"}
        assert bases["Outer.Inner"] == ["Hashable"]
        # A top-level ``extension Result`` is the top-level Result, never the
        # nested ``Holder.Result``.
        assert bases["Result"] == ["Sendable"]
        assert bases["Holder.Result"] is None

    def test_control_nothing_is_stated_without_exactly_one_type(self, tmp_path: Path) -> None:
        types = _types(tmp_path, {
            "Decl.swift": _DECLARED,
            "Ext.swift": _EXTENDED,
            # Twice under #if: two declarations answer, so neither states it.
            "Twin.swift": "#if os(Linux)\nstruct Twin {}\n#else\nstruct Twin {}\n#endif\n"
                          "extension Twin: Hashable {}\n",
        })
        twins = [s for s in analyze_swift(tmp_path).symbols if s.name == "Twin"]
        assert len(twins) == 2
        assert all("base_classes" not in (s.meta or {}) for s in twins)
        # A protocol's extension writes no conformance it could carry.
        assert "base_classes" not in types["Shape"]

    def test_an_extension_of_a_typealias_states_nothing(self, tmp_path: Path) -> None:
        # The type a typealias stands for is not read.
        types = _types(tmp_path, {"A.swift": (
            "struct Bag {}\ntypealias Sack = Bag\nextension Sack: Hashable {}\n"
            "extension Bag: Equatable {}\n"
        )})
        assert types["Bag"]["base_classes"] == ["Equatable"]

    def test_a_leading_module_name_is_the_module(self, tmp_path: Path) -> None:
        (tmp_path / "Package.swift").write_text("// swift-tools-version:5.9\n")
        lib = tmp_path / "Sources" / "Lib"
        tests = tmp_path / "Tests" / "LibTests"
        lib.mkdir(parents=True)
        tests.mkdir(parents=True)
        (lib / "H.swift").write_text("public struct Headers {}\n")
        (tests / "T.swift").write_text(
            "import Lib\nstruct Headers {}\nextension Lib.Headers: Decodable {}\n",
        )
        result = analyze_swift(tmp_path)
        bases = {s.path: (s.meta or {}).get("base_classes") for s in result.symbols
                 if s.name == "Headers"}
        assert bases == {"Sources/Lib/H.swift": ["Decodable"], "Tests/LibTests/T.swift": None}

    def test_an_extension_states_only_what_it_can_see(self, tmp_path: Path) -> None:
        """A conformance is tied to a type only when the EXTENSION's file can
        name the type: its own module, or a module it imports. ``High``
        imports ``Low``, so ``High`` sees ``Low``'s extension of ``Result``;
        that extension cannot see ``High.Result`` (it extends Swift's), and
        states nothing on it. A same-module conformance is not lost to a
        namesake in a module that imports this one."""
        _modules(tmp_path, {
            "Low/Ext.swift": "public protocol LowP {}\nextension Result: LowP {}\n",
            "High/Types.swift": "import Low\npublic enum Result { case a }\n",
            "A/T.swift": "public struct Thing {}\npublic protocol AP {}\nextension Thing: AP {}\n",
            "B/T.swift": "import A\npublic struct Thing {}\n",
            "C/E.swift": "import A\npublic protocol CP {}\nextension Thing: CP {}\n",
        })
        bases = {s.qualified_name: (s.meta or {}).get("base_classes")
                 for s in analyze_swift(tmp_path).symbols if s.kind in ("struct", "enum")}
        assert bases == {"High.Result": None, "A.Thing": ["AP", "CP"], "B.Thing": None}

    def test_control_an_extension_in_an_importing_module_states_it(
        self, tmp_path: Path,
    ) -> None:
        _modules(tmp_path, {
            "Low/T.swift": "public enum Result { case a }\n",
            "High/Ext.swift": "import Low\npublic protocol HighP {}\nextension Result: HighP {}\n",
        })
        bases = {s.qualified_name: (s.meta or {}).get("base_classes")
                 for s in analyze_swift(tmp_path).symbols if s.kind == "enum"}
        assert bases == {"Low.Result": ["HighP"]}

    def test_the_analyzers_own_walk_reads_them(self, tmp_path: Path) -> None:
        # In place before Pass 2: what ``p.describe()`` returns is found
        # through the protocol ``Plain`` conforms to in an extension, so the
        # local ``d`` is typed and its call states the receiver's type.
        use = ("func use(p: Plain) -> String {\n    let d = p.describe()\n"
               "    return d.uppercased()\n}\n")
        for name, text in {"Decl.swift": _DECLARED, "Ext.swift": _EXTENDED, "Use.swift": use}.items():
            (tmp_path / name).write_text(text)
        assert _hint_of(tmp_path, "uppercased") == "String"

    def test_control_without_the_extension_nothing_types_the_local(self, tmp_path: Path) -> None:
        use = ("func use(p: Plain) -> String {\n    let d = p.describe()\n"
               "    return d.uppercased()\n}\n")
        for name, text in {"Decl.swift": _DECLARED, "Use.swift": use}.items():
            (tmp_path / name).write_text(text)
        assert _hint_of(tmp_path, "uppercased") is None


def _modules(tmp_path: Path, files: dict[str, str]) -> None:
    """A SwiftPM tree: each ``<Module>/<file>`` under ``Sources``."""
    (tmp_path / "Package.swift").write_text("// swift-tools-version:5.9\n")
    for rel, text in files.items():
        target = tmp_path / "Sources" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def _hint_of(tmp_path: Path, callee: str) -> object:
    """The ``receiver_type_hint`` the call of ``callee`` states (it must exist)."""
    calls = [e for e in analyze_swift(tmp_path).edges if e.edge_type == "calls"
             and (e.meta or {}).get("callee_name") == callee]
    assert calls
    return (calls[0].meta or {}).get("receiver_type_hint")


class TestATypesAttributesAreItsDecorators:
    def test_each_type_kind_states_its_attributes(self, tmp_path: Path) -> None:
        types = _types(tmp_path, {"A.swift": (
            "@DependencyClient\nstruct Client { var fetch: () -> Int }\n"
            "@available(iOS 13, *) public final class K: Base {}\n"
            "@objc protocol P {}\n"
            "@frozen enum E { case a }\n"
            "class Base {}\n"
        )})
        assert "Client" in types
        assert types["Client"]["decorators"] == [{"name": "DependencyClient"}]
        assert types["K"] == {"base_classes": ["Base"], "decorators": [{"name": "available"}]}
        assert types["P"]["decorators"] == [{"name": "objc"}]
        assert types["E"]["decorators"] == [{"name": "frozen"}]

    def test_a_type_and_a_callable_write_one_attribute_alike(self, tmp_path: Path) -> None:
        """The attribute's name alone, its dotted qualifier kept: no argument
        list, no type arguments; a type and a callable write it the same."""
        written = ["@Generic<Int>", "@objc(NameX)", "@Reducer(state: .equatable)",
                   "@available(iOS 13, *)", "@Foo.Bar", "@Outer<A>.Inner<B>"]
        text = "".join(f"{a} struct T{i} {{}}\n" for i, a in enumerate(written))
        text += "struct Fns {\n" + "".join(
            f"    {a} func f{i}() {{}}\n" for i, a in enumerate(written)) + "}\n"
        (tmp_path / "A.swift").write_text(text)
        names = {s.name: [d["name"] for d in (s.meta or {}).get("decorators", [])]
                 for s in analyze_swift(tmp_path).symbols}
        expected = ["Generic", "objc", "Reducer", "available", "Foo.Bar", "Outer.Inner"]
        assert [names[f"T{i}"] for i in range(len(written))] == [[n] for n in expected]
        assert [names[f"Fns.f{i}"] for i in range(len(written))] == [[n] for n in expected]

    def test_control_a_type_with_no_attribute_states_none(self, tmp_path: Path) -> None:
        types = _types(tmp_path, {"A.swift": "public struct S {}\nclass Base {}\n"})
        assert "S" in types
        assert "decorators" not in types["S"]
        assert "decorators" not in types["Base"]
