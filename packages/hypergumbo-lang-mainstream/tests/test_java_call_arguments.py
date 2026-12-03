# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a Java call's own code states about each argument (``meta["arguments"]``).

Every unresolved call and construction stub whose argument count is known
lists one entry per argument (:mod:`hypergumbo_core.arguments`), so that the
shared pass can choose among overloads by the arguments' types
(``argument_fit``, ``overload_arity.best_by_arguments``; ADR-0064 step 1):

* ``type``: a literal's type in Java's own name; a parameter, local or field
  of the declared type, as written (array dimensions and type arguments
  kept); ``new T(..)``, ``new T[..]``, a cast, ``this``, a class literal, a
  string concatenation, a comparison, a ternary of one type, a call whose
  return type the analyzer knows;
* ``shape``: ``"null"`` for the null literal, ``"lambda"`` for a lambda or a
  method reference;
* ``origin``: a call's result the analyzer did not type, stated by the same
  function that states a receiver's origin;
* ``{}``: anything else, and a name whose type the analyzer does not know
  (a ``var`` of an untyped value, an untyped lambda parameter, a pattern
  variable), which also hides a field of that name.

The first half pins what the analyzer states; the second runs the whole
pipeline and reads which overload each call binds.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.java import analyze_java


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _stubs(tmp_path: Path, files: dict[str, str], caller: str) -> list[Edge]:
    """The unresolved call / construction stubs the analyzer emits from
    ``caller``, in line then column order."""
    result = analyze_java(_write(tmp_path, files))
    src = next(s.id for s in result.symbols if s.name == caller)
    return [
        e for e in result.edges
        if e.edge_type in ("calls", "instantiates") and e.src == src and not e.is_resolved
    ]


def _arguments(tmp_path: Path, body: str, members: str = "", callee: str = "g") -> list[Any]:
    """``meta["arguments"]`` of every stub of ``callee`` written in ``body``
    (the body of ``A.f``), in order."""
    edges = _stubs(tmp_path, {"p/A.java": (
        "package p;\n"
        "import java.util.List;\n"
        "class A {\n"
        f"{members}"
        "    void f(String s, byte[] bs, int n, List<String> xs, String... rest) {\n"
        f"        {body}\n"
        "    }\n"
        "}\n"
    )}, "A.f")
    found = [e.meta.get("arguments") for e in edges if (e.meta or {}).get("callee_name") == callee]
    assert found, [(e.meta or {}).get("callee_name") for e in edges]
    return found


def _types(entries: list[dict[str, Any]]) -> list[Any]:
    """Each entry's one fact: its type, its shape, ``origin``, or ``None``."""
    return [
        e.get("type") or e.get("shape") or ("origin" if "origin" in e else None)
        for e in entries
    ]


# ----------------------------------------------------------- literals


def test_a_literal_is_stated_by_its_type_in_javas_own_name(tmp_path: Path) -> None:
    (args,) = _arguments(tmp_path, (
        'g("a", """\n  text""", 1, 1L, 0x1fL, 0b1, 017, 1.0, 1f, 2d, 0x1p3, '
        "'c', true, false);"
    ))
    assert _types(args) == [
        "String", "String", "int", "long", "long", "int", "int", "double", "float",
        "double", "double", "char", "boolean", "boolean",
    ]


def test_null_and_a_lambda_are_shapes(tmp_path: Path) -> None:
    (args,) = _arguments(tmp_path, "g(null, x -> x, (a, b) -> a, A::f, String::new);")
    assert args == [{"shape": "null"}] + [{"shape": "lambda"}] * 4


def test_an_argument_nothing_is_known_about_is_an_empty_entry(tmp_path: Path) -> None:
    """A name nothing binds, a field of an untyped value, an increment: ``{}``.
    The list is still one entry per argument (its length is the count)."""
    args, = _arguments(tmp_path, "g(unknown, unknown.field, n++);")
    assert args == [{}, {}, {}]


def test_a_call_with_no_arguments_states_the_empty_list(tmp_path: Path) -> None:
    (args,) = _arguments(tmp_path, "g();")
    assert args == []


# ----------------------------------------------- declared names


def test_parameters_are_stated_by_their_type_as_written(tmp_path: Path) -> None:
    """Array dimensions and type arguments are kept; a varargs parameter is an
    array inside its method."""
    (args,) = _arguments(tmp_path, "g(s, bs, n, xs, rest);")
    assert _types(args) == ["String", "byte[]", "int", "List<String>", "String[]"]


def _fields_after() -> str:
    return (
        "    void f(String s) { long l = 1; char c[] = null;"
        " java.util.Map<String, Integer> m = null;"
        " g(l, c, m, count, this.count, keys, CONST); }\n"
        "    private int count;\n"
        "    byte[][] keys;\n"
        "    static final String CONST = \"k\";\n"
    )


def test_locals_and_fields_declared_anywhere_in_the_class(tmp_path: Path) -> None:
    """A field declared AFTER the method types it (a class body's fields are in
    scope throughout); dimensions written after a declarator's name count."""
    edges = _stubs(tmp_path, {"p/A.java": f"package p;\nclass A {{\n{_fields_after()}}}\n"}, "A.f")
    (g,) = [e for e in edges if e.meta["callee_name"] == "g"]
    assert _types(g.meta["arguments"]) == [
        "long", "char[]", "java.util.Map<String, Integer>", "int", "int", "byte[][]", "String",
    ]


def test_a_local_hides_a_field_and_closes_with_its_block(tmp_path: Path) -> None:
    """A local of another type shadows a field of the name until its block
    ends; a ``var`` of an untyped value, an untyped lambda parameter and a
    pattern variable hide the field without typing the name; a pattern
    variable, whose scope follows the flow (JLS 6.3.1), for the rest of the
    block it is written in."""
    edges = _stubs(tmp_path, {"p/A.java": (
        "package p;\n"
        "class A {\n"
        "    String k;\n"
        "    void f(Object o, java.util.List<String> xs) {\n"
        "        { byte[] k = null; g(k); }\n"
        "        g(k);\n"
        "        { var k = make(); g(k); }\n"
        "        xs.forEach(k -> g(k));\n"
        "        xs.forEach((String k) -> g(k));\n"
        "        switch (o) { case Integer k -> g(k); default -> g(k); }\n"
        "        { if (o instanceof Integer k) { g(k); } g(k); }\n"
        "        for (var k : xs) { g(k); }\n"
        "        try (java.io.Reader k = open()) { g(k); } catch (RuntimeException k) { g(k); }\n"
        "        g(k);\n"
        "    }\n"
        "}\n"
    )}, "A.f")
    got = [_types(e.meta["arguments"]) for e in edges if e.meta["callee_name"] == "g"]
    assert got == [
        ["byte[]"], ["String"], ["origin"], [None], ["String"], [None], ["String"],
        [None], [None], [None],
        ["java.io.Reader"], ["RuntimeException"], ["String"],
    ]


def test_a_var_takes_the_type_its_initializer_states(tmp_path: Path) -> None:
    (args,) = _arguments(
        tmp_path, 'var a = "x"; var b = new java.util.ArrayList<String>(); var c = (Number) null; '
        "g(a, b, c);",
    )
    assert _types(args) == ["String", "java.util.ArrayList<String>", "Number"]


def test_fields_of_a_nested_and_an_anonymous_class_are_their_own(tmp_path: Path) -> None:
    """A nested type's field closes with its body: the outer type's field of
    the name is what a sibling method sees."""
    edges = _stubs(tmp_path, {"p/A.java": (
        "package p;\n"
        "class A {\n"
        "    String v;\n"
        "    static class In { byte[] v; void h() { g(v); } }\n"
        "    void f() { g(v); Runnable r = new Runnable() { int v; public void run() { g(v); } }; g(v); }\n"
        "}\n"
    )}, "A.f")
    got = [_types(e.meta["arguments"]) for e in edges if e.meta["callee_name"] == "g"]
    assert got == [["String"], ["String"]]
    inner = _stubs(tmp_path / "again", {"p/A.java": (
        "package p;\n"
        "class A {\n"
        "    String v;\n"
        "    static class In { byte[] v; void h() { g(v); } }\n"
        "}\n"
    )}, "A.In.h")
    assert [_types(e.meta["arguments"]) for e in inner] == [["byte[]"]]


def test_a_record_component_and_an_enum_constant(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, {"p/R.java": (
        "package p;\n"
        "record R(long id, String name) {\n"
        "    enum Color { RED, BLUE; void paint() { g(RED); } }\n"
        "    void f() { g(id, name); }\n"
        "}\n"
    )}, "R.f")
    (g,) = [e for e in edges if e.meta["callee_name"] == "g"]
    assert _types(g.meta["arguments"]) == ["long", "String"]
    paint = _stubs(tmp_path / "again", {"p/R.java": (
        "package p;\n"
        "record R(long id) {\n"
        "    enum Color { RED, BLUE; void paint() { g(RED); } }\n"
        "}\n"
    )}, "R.Color.paint")
    assert [_types(e.meta["arguments"]) for e in paint] == [["Color"]]


# ------------------------------------------------- expressions


def test_constructions_casts_and_this(tmp_path: Path) -> None:
    (args,) = _arguments(
        tmp_path,
        "g(new java.util.HashMap<String, Integer>(), new byte[n], new int[]{1}, "
        "new String[2][], (CharSequence) s, (String & Comparable<String>) s, this, A.class);",
    )
    assert _types(args) == [
        "java.util.HashMap<String, Integer>", "byte[]", "int[]", "String[][]",
        "CharSequence", None, "A", "java.lang.Class",
    ]


def test_this_inside_an_anonymous_class_is_not_the_named_type(tmp_path: Path) -> None:
    """Nor inside an enum constant's body, whose node names the constant."""
    result = analyze_java(_write(tmp_path, {"p/A.java": (
        "package p;\n"
        "class A {\n"
        "    void f() { Runnable r = new Runnable() { int v; public void run() { g(this); g(this.v); } }; g(this); }\n"
        "    enum E { RED { void h() { g(this); } } }\n"
        "}\n"
    )}))
    got = sorted(
        json.dumps(e.meta["arguments"]) for e in result.edges
        if e.edge_type == "calls" and (e.meta or {}).get("callee_name") == "g"
    )
    assert got == ['[{"type": "A"}]', "[{}]", "[{}]", "[{}]"]


def test_operators_whose_result_type_is_definite(tmp_path: Path) -> None:
    """``+`` with a String operand is a String (JLS 15.18.1); a comparison, a
    logical operator, ``!`` and ``instanceof`` are boolean; unary ``-`` of an
    ``int`` or a ``long``; brackets, a ternary whose branches state one type,
    an element of a typed array; arithmetic on numbers is their promoted type
    (JLS 5.6). A ternary of two types, an element of an untyped array and
    arithmetic on an operand of no stated type state nothing."""
    (args,) = _arguments(
        tmp_path,
        'g(1 + "x", s + n, n == 1, n < 2 && n > 0, !true, s instanceof String, -1, -1L, '
        "(s), n > 0 ? s : \"y\", bs[0], n * 2L, (short) 1 / 'c', n > 0 ? s : bs, unknown[0], "
        "n - unknown);",
    )
    assert _types(args) == [
        "String", "String", "boolean", "boolean", "boolean", "boolean", "int", "long",
        "String", "String", "byte", "long", "int", None, None, None,
    ]


# --------------------------------------------------- call results


def test_an_expression_too_deep_to_read_states_nothing(tmp_path: Path) -> None:
    """A concatenation is read down its left spine to a budget: a short one
    is a ``String``, one past the budget states nothing."""
    short = '"a"' + " + n" * 8
    deep = '"a"' + " + n" * 40
    (args,) = _arguments(tmp_path, f"g({short}, {deep}, ((\"a\")) + n);")
    assert _types(args) == ["String", None, "String"]


def test_a_field_of_this_the_type_does_not_declare_states_nothing(tmp_path: Path) -> None:
    """``this.f`` names the type's OWN field: one it inherits, or that only
    an outer type declares, is not known; a call the parser left without a
    name states nothing either."""
    edges = _stubs(tmp_path, {"p/A.java": (
        "package p;\n"
        "class A {\n"
        "    String outer;\n"
        "    class In { int own; void f() { g(this.own, this.outer, this.inherited, x.<T>()); } }\n"
        "}\n"
    )}, "A.In.f")
    (g,) = [e for e in edges if e.meta["callee_name"] == "g"]
    assert _types(g.meta["arguments"]) == ["int", None, None, None]


def test_a_call_result_is_stated_by_its_origin(tmp_path: Path) -> None:
    """The same value a receiver that is the call's result states."""
    edges = _stubs(tmp_path, {"p/A.java": (
        "package p;\n"
        "class A extends Base {\n"
        "    void f(Other o) { g(make(1), o.build()); make(1).run(); }\n"
        "}\n"
    )}, "A.f")
    (g,) = [e for e in edges if e.meta["callee_name"] == "g"]
    (run,) = [e for e in edges if e.meta["callee_name"] == "run"]
    assert g.meta["arguments"][0] == {"origin": run.meta["receiver_origin"]}
    assert g.meta["arguments"][1] == {"origin": {
        "kind": "call", "callee": "build", "argument_count": 0,
        "receiver_type_hint": "Other", "call_construct": "method",
    }}


def test_an_own_member_call_is_stated_by_its_declared_return_type(tmp_path: Path) -> None:
    """A call the analyzer binds itself states the type the member declares;
    a return type that is a type parameter does not (the origin does)."""
    edges = _stubs(tmp_path, {"p/A.java": (
        "package p;\n"
        "class A {\n"
        "    byte[] raw() { return null; }\n"
        "    <T> T any() { return null; }\n"
        "    void f() { g(raw(), this.raw(), any()); }\n"
        "}\n"
    )}, "A.f")
    (g,) = [e for e in edges if e.meta["callee_name"] == "g"]
    assert _types(g.meta["arguments"]) == ["byte[]", "byte[]", "origin"]


def test_a_call_the_return_type_registry_types_states_its_origin(tmp_path: Path) -> None:
    """The return-type registry is not read for an argument: it keeps a row
    for a method name whose overloads return different types when the
    others return an array or a primitive (which it skips), so
    ``encode("x")`` would read as the ``String`` its ``encode(byte[])``
    returns though ``encode(String)`` returns ``byte[]``. The call states
    its origin, which the shared pass types from the overload it chooses."""
    edges = _stubs(tmp_path, {
        "p/Enc.java": (
            "package p;\n"
            "class Enc {\n"
            "    static byte[] encode(String s) { return null; }\n"
            "    static String encode(byte[] b) { return null; }\n"
            "}\n"
        ),
        "p/A.java": (
            "package p;\n"
            "class A {\n"
            "    void f() { g(Enc.encode(\"x\"), java.nio.file.Files.newInputStream(null)); }\n"
            "}\n"
        ),
    }, "A.f")
    (g,) = [e for e in edges if e.meta["callee_name"] == "g"]
    assert g.meta["arguments"][0] == {"origin": {
        "kind": "call", "callee": "encode", "argument_count": 1, "qualifier": "Enc",
        "call_construct": "method",
    }}
    assert _types(g.meta["arguments"]) == ["origin", None]


def test_a_string_method_and_an_array_length_are_their_fixed_types(tmp_path: Path) -> None:
    """``java.lang.String`` is final, so a method called on a String states
    the type every overload of it returns (``getBytes`` a ``byte[]``,
    ``toLowerCase`` a ``String``, ``length`` an ``int``), as does a static
    ``String.valueOf`` / ``String.format``; an array's ``length`` is an
    ``int``. A String method the table does not hold states its origin; one
    on a receiver of no stated type states nothing (no origin can be
    stated for it either)."""
    (args,) = _arguments(
        tmp_path,
        'g("k".getBytes(), s.getBytes(java.nio.charset.StandardCharsets.UTF_8), '
        "s.trim().toLowerCase(), s.length(), s.split(\",\"), String.valueOf(n), "
        "java.lang.String.format(\"%d\", n), bs.length, rest.length, "
        "unknown.getBytes(), s.chars(), unknown.length);",
    )
    assert _types(args) == [
        "byte[]", "byte[]", "String", "int", "String[]", "String", "String", "int", "int",
        None, "origin", None,
    ]


def test_a_project_type_or_a_variable_named_string_is_not_java_lang_string(tmp_path: Path) -> None:
    typed = _stubs(tmp_path / "type", {
        "p/String.java": "package p;\npublic class String { static String valueOf(int i) { return null; } }\n",
        "p/A.java": "package p;\nclass A { void f() { g(String.valueOf(1)); } }\n",
    }, "A.f")
    named = _stubs(tmp_path / "variable", {
        "p/A.java": (
            "package p;\n"
            "class A { void f(java.util.List<Object> xs) { xs.forEach(String -> g(String.valueOf(1))); } }\n"
        ),
    }, "A.f")
    control = _stubs(tmp_path / "control", {
        "p/A.java": "package p;\nclass A { void f() { g(String.valueOf(1)); } }\n",
    }, "A.f")
    got = [
        _types(next(e for e in edges if e.meta["callee_name"] == "g").meta["arguments"])
        for edges in (typed, named, control)
    ]
    assert got == [["origin"], [None], ["String"]]


_LIB_FIELDS = {
    "lib/Path2.java": (
        "package lib;\n"
        "public class Path2 {\n"
        "    public static final Path2 ROOT = new Path2();\n"
        "    public static final String NAME = \"x\";\n"
        "    public static final byte[] RAW = {};\n"
        "    public static final java.util.List<String> LIST = null;\n"
        "    public static final Other OTHER = null;\n"
        "}\n"
    ),
    "lib/Color.java": "package lib;\npublic enum Color { RED, BLUE }\n",
    "lib/Proto.java": "package lib;\npublic class Proto { public enum Cmd { SET } }\n",
}


def test_a_static_field_a_project_type_declares(tmp_path: Path) -> None:
    """``Type.FIELD``, ``Type`` the ONE project type the file means (the rule
    a method reference is bound by): an enum constant, or a field of the
    type's own type, is that type as the call writes it; a field of a
    builtin type is that type. A field of another type (written from the
    declaring file's place), a field the type does not declare, a type the
    file does not see and a variable named like the type state nothing."""
    edges = _stubs(tmp_path, {**_LIB_FIELDS, "app/A.java": (
        "package app;\n"
        "import lib.*;\n"
        "class A {\n"
        "    void f(java.util.List<Object> xs) {\n"
        "        g(Path2.ROOT, Path2.NAME, Path2.RAW, Path2.LIST, Path2.OTHER, Color.RED,\n"
        "          Proto.Cmd.SET, Path2.MISSING, lib.Path2.ROOT, Unknown.X);\n"
        "        xs.forEach(Path2 -> g(Path2.ROOT));\n"
        "    }\n"
        "}\n"
    )}, "A.f")
    got = [_types(e.meta["arguments"]) for e in edges if e.meta["callee_name"] == "g"]
    assert got == [
        ["Path2", "String", "byte[]", None, None, "Color", "Proto.Cmd", None, "lib.Path2", None],
        [None],
    ]
    shadowed = _stubs(tmp_path / "again", {**_LIB_FIELDS, "app/A.java": (
        "package app;\nimport lib.*;\nclass A { void h(Object Color) { g(Color.RED); } }\n"
    )}, "A.h")
    assert [_types(e.meta["arguments"]) for e in shadowed if e.meta["callee_name"] == "g"] == [[None]]


_PROTOCOL = (
    "package lib;\n"
    "public final class Protocol {\n"
    "    public static byte[] toBytes(int v) { return null; }\n"
    "    public static byte[] toBytes(long v) { return null; }\n"
    "    public static String name(int v) { return null; }\n"
    "    public static int name(long v) { return 0; }\n"
    "    public static Proto make() { return null; }\n"
    "}\n"
)


def test_a_statically_imported_method_whose_overloads_all_return_one_builtin(tmp_path: Path) -> None:
    """``import static lib.Protocol.toBytes;`` then ``toBytes(1)``: every
    overload the type declares of the name returns ``byte[]``, so the call
    is that whatever overload it means. Overloads that return different
    types, a return type of a project type (written from the declaring
    file's place), a library's method, and a method of the enclosing type
    of the name (which shadows the import) state no type."""
    edges = _stubs(tmp_path, {"lib/Protocol.java": _PROTOCOL, "app/A.java": (
        "package app;\n"
        "import static lib.Protocol.toBytes;\n"
        "import static lib.Protocol.name;\n"
        "import static lib.Protocol.make;\n"
        "import static java.util.Objects.toString;\n"
        "class A {\n"
        "    void f() { g(toBytes(1), name(1), make(), toString(1)); }\n"
        "    static class B { void h() { g(toBytes(1)); } void toBytes(String a, String b) {} }\n"
        "}\n"
    )}, "A.f")
    (g,) = [e for e in edges if e.meta["callee_name"] == "g"]
    assert _types(g.meta["arguments"]) == ["byte[]", "origin", "origin", "origin"]
    result = analyze_java(tmp_path)
    src = next(s.id for s in result.symbols if s.name == "A.B.h")
    (shadowed,) = [
        e for e in result.edges
        if e.src == src and (e.meta or {}).get("callee_name") == "g"
    ]
    assert _types(shadowed.meta["arguments"]) == ["origin"]
    namesakes = _stubs(tmp_path / "namesakes", {
        "one/lib/Protocol.java": _PROTOCOL,
        "two/lib/Protocol.java": _PROTOCOL.replace("byte[] toBytes(long", "String toBytes(long"),
        "app/A.java": (
            "package app;\nimport static lib.Protocol.toBytes;\n"
            "class A { void f() { g(toBytes(1)); } }\n"
        ),
    }, "A.f")
    (g,) = [e for e in namesakes if e.meta["callee_name"] == "g"]
    assert _types(g.meta["arguments"]) == ["origin"]


def test_an_enums_name_and_ordinal_are_a_string_and_an_int(tmp_path: Path) -> None:
    """``name()`` and ``ordinal()`` are final in ``java.lang.Enum``: called
    with no argument on an enum (a bare call in the enum's body or a
    constant's body, a constant, a variable of the enum's type) they are a
    ``String`` and an ``int``. On a class's value, with an argument, or in
    a class nested in the enum, the call states its origin."""
    edges = _stubs(tmp_path, {**_LIB_FIELDS, "app/A.java": (
        "package app;\n"
        "import lib.*;\n"
        "enum Mode {\n"
        "    ON { void h() { g(name()); } };\n"
        "    void f(Color c, Path2 p) {\n"
        "        g(name(), this.ordinal(), Color.RED.name(), c.ordinal(), p.name(), name(1));\n"
        "    }\n"
        "    class In { void k() { g(name()); } }\n"
        "}\n"
    )}, "Mode.f")
    (g,) = [e for e in edges if e.meta["callee_name"] == "g"]
    assert _types(g.meta["arguments"]) == ["String", "int", "String", "int", "origin", "origin"]
    result = analyze_java(tmp_path)
    by_caller = {
        next(s.name for s in result.symbols if s.id == e.src): _types(e.meta["arguments"])
        for e in result.edges if (e.meta or {}).get("callee_name") == "g"
        and next(s.name for s in result.symbols if s.id == e.src) != "Mode.f"
    }
    assert by_caller == {"Mode.h": ["String"], "Mode.In.k": ["origin"]}


def test_a_statically_imported_field(tmp_path: Path) -> None:
    """``import static lib.Path2.ROOT;`` then ``ROOT``: the field the ONE
    project type of that path declares, stated as for ``Path2.ROOT`` with
    the type written as its path. A local of the name shadows it; a path
    two project types share states nothing."""
    edges = _stubs(tmp_path, {**_LIB_FIELDS, "app/A.java": (
        "package app;\n"
        "import static lib.Path2.ROOT;\n"
        "import static lib.Path2.NAME;\n"
        "import static lib.Path2.OTHER;\n"
        "class A {\n"
        "    void f() { g(ROOT, NAME, OTHER); }\n"
        "}\n"
    )}, "A.f")
    (g,) = [e for e in edges if e.meta["callee_name"] == "g"]
    assert _types(g.meta["arguments"]) == ["lib.Path2", "String", None]
    shadowed = _stubs(tmp_path / "again", {**_LIB_FIELDS, "app/A.java": (
        "package app;\nimport static lib.Path2.ROOT;\nclass A { void h(int ROOT) { g(ROOT, -ROOT); } }\n"
    )}, "A.h")
    assert [_types(e.meta["arguments"]) for e in shadowed] == [["int", "int"]]
    namesakes = _stubs(tmp_path / "namesakes", {
        "one/lib/Path2.java": _LIB_FIELDS["lib/Path2.java"],
        "two/lib/Path2.java": _LIB_FIELDS["lib/Path2.java"],
        "app/A.java": "package app;\nimport static lib.Path2.NAME;\nclass A { void f() { g(NAME); } }\n",
    }, "A.f")
    assert [_types(e.meta["arguments"]) for e in namesakes] == [[None]]


def test_a_construction_stub_states_its_arguments(tmp_path: Path) -> None:
    (args,) = _arguments(tmp_path, 'new Box(s, 1, null);', callee="Box")
    assert _types(args) == ["String", "int", "null"]


def test_a_method_reference_stub_states_no_arguments(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, {"p/A.java": (
        "package p;\nclass A { void f() { java.util.function.Supplier<Box> s = Box::new; } }\n"
    )}, "A.f")
    (box,) = edges
    assert "arguments" not in box.meta and "argument_count" not in box.meta


# ---------------------------------------------- through the shared pass


def _map(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    repo = _write(tmp_path / "repo", files)
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _bound(data: dict[str, Any], caller: str, callee: str) -> list[tuple[int, int, str]]:
    """(call line, target's start line, mark) of each resolved call from
    ``caller`` to a method or constructor named ``callee``."""
    nodes = {n["id"]: n for n in data["nodes"]}
    return sorted(
        (e["line"], nodes[e["dst"]]["span"]["start_line"], (e.get("meta") or {}).get("resolved_by"))
        for e in data["edges"]
        if e["type"] in ("calls", "instantiates") and e.get("is_resolved") and e["dst"] in nodes
        and not (e.get("meta") or {}).get("superseded_by")
        and nodes.get(e["src"], {}).get("name") == caller
        and nodes[e["dst"]]["name"] == callee
    )


_STORE = (
    "package lib;\n"
    "public class Store {\n"
    "    public Store() {}\n"                                     # 3
    "    public Store(String name) {}\n"                          # 4
    "    public Store(byte[] name) {}\n"                          # 5
    "    public String get(String key) { return null; }\n"        # 6
    "    public byte[] get(byte[] key) { return null; }\n"        # 7
    "    public void put(String k, long v) {}\n"                  # 8
    "    public void put(byte[] k, long v) {}\n"                  # 9
    "    public void on(Runnable r) {}\n"                         # 10
    "    public void on(String name) {}\n"                        # 11
    "    public byte[] raw() { return null; }\n"                  # 12
    "}\n"
)


@pytest.mark.parametrize(("call", "line"), [
    ('s.get("k");', 6),
    ("s.get(key);", 7),
    ("s.get(s.raw());", 7),
    ('s.put("k", 1);', 8),
    ("s.put(key, 1L);", 9),
    ("s.on(() -> {});", 10),
    ('s.on("x");', 11),
])
def test_end_to_end_the_stated_arguments_choose_the_overload(
    tmp_path: Path, call: str, line: int,
) -> None:
    data = _map(tmp_path, {
        "lib/Store.java": _STORE,
        "app/Main.java": (
            "package app;\nimport lib.Store;\n"
            "public class Main {\n"
            f"    void run(Store s, byte[] key) {{ {call} }}\n"
            "}\n"
        ),
    })
    callee = call.split("(", 1)[0].rsplit(".", 1)[1]
    assert _bound(data, "Main.run", f"Store.{callee}") == [(4, line, "receiver_type")]


def test_end_to_end_an_enum_reaches_the_interface_it_implements(tmp_path: Path) -> None:
    """An enum's ``implements`` is stated as its bases (``meta["base_classes"]``),
    so the inheritance linker draws the edge and an argument of the enum's
    type fits a parameter of the interface: ``add(Rawable)``, not the
    ``byte[]`` overload. Without the base, the interface would read as no
    ancestor of the enum, a definite mismatch for both overloads."""
    data = _map(tmp_path, {
        "lib/Rawable.java": "package lib;\npublic interface Rawable { }\n",
        "lib/Keyword.java": "package lib;\npublic enum Keyword implements Rawable { SET }\n",
        "lib/Args.java": (
            "package lib;\n"
            "public class Args {\n"
            "    public void add(Rawable r) {}\n"
            "    public void add(byte[] b) {}\n"
            "}\n"
        ),
        "app/Main.java": (
            "package app;\nimport lib.*;\n"
            "public class Main {\n"
            "    void run(Args a, Keyword k) { a.add(k); }\n"
            "}\n"
        ),
    })
    nodes = {n["id"]: n for n in data["nodes"]}
    keyword = next(n for n in data["nodes"] if n["name"] == "Keyword")
    assert keyword["meta"]["base_classes"] == ["Rawable"]
    assert [
        nodes[e["dst"]]["name"] for e in data["edges"]
        if e["type"] == "implements" and e["src"] == keyword["id"] and e["dst"] in nodes
    ] == ["Rawable"]
    assert _bound(data, "Main.run", "Args.add") == [(4, 3, "receiver_type")]


def test_end_to_end_a_static_field_chooses_the_overload(tmp_path: Path) -> None:
    data = _map(tmp_path, {
        **_LIB_FIELDS,
        "lib/Path.java": "package lib;\npublic class Path { }\n",
        "lib/Json.java": (
            "package lib;\n"
            "public class Json {\n"
            "    public void set(String key, Path path) {}\n"
            "    public void set(String key, Path2 path) {}\n"
            "}\n"
        ),
        "app/Main.java": (
            "package app;\nimport lib.*;\n"
            "public class Main {\n"
            '    void run(Json j) { j.set("k", Path2.ROOT); }\n'
            "}\n"
        ),
    })
    assert _bound(data, "Main.run", "Json.set") == [(4, 4, "receiver_type")]


def test_end_to_end_an_argument_nothing_is_known_about_stays_a_tie(tmp_path: Path) -> None:
    """The control: the same call with an argument of no stated type binds
    nothing and keeps both overloads as candidates."""
    data = _map(tmp_path, {
        "lib/Store.java": _STORE,
        "app/Main.java": (
            "package app;\nimport lib.Store;\n"
            "public class Main {\n"
            "    void run(Store s) { s.get(unknown); }\n"
            "}\n"
        ),
    })
    assert _bound(data, "Main.run", "Store.get") == []
    stub = next(
        e for e in data["edges"]
        if e["type"] == "calls" and not e.get("is_resolved")
        and (e.get("meta") or {}).get("callee_name") == "get"
    )
    assert len(stub["meta"]["candidates"]) == 2
