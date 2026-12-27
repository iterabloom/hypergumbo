# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a C# call stub states about its arguments (``meta["arguments"]``).

Every unresolved call and construction stub the C# analyzer emits says, per
argument, what the call's own code writes it as (``hypergumbo_core.
arguments``): its label (``f(timeout: 1)``), a literal's type in C#'s own
name, the declared type of a parameter, local or field, the type a
construction, an array creation, a cast, ``as``, ``typeof``, ``this``,
``nameof`` or an interpolated string has, or the shape of a lambda, an
anonymous method, a method group or ``null``. Anything else is an empty
entry. The shared pass judges them (``argument_fit``); the second half runs
the whole pipeline for the choice they make.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.csharp import analyze_csharp


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _stubs(tmp_path: Path, source: str, caller: str) -> list[Edge]:
    """The unresolved edges the analyzer emits from the member ``caller``."""
    result = analyze_csharp(_write(tmp_path, {"Main.cs": source}))
    src = next(s.id for s in result.symbols if s.name == caller)
    return [e for e in result.edges if e.src == src and not e.is_resolved
            and e.edge_type in ("calls", "instantiates")]


def _stated(edges: list[Edge], callee: str) -> Any:
    found = [e for e in edges if (e.meta or {}).get("callee_name") == callee]
    assert len(found) == 1, (callee, [(e.dst, e.meta) for e in edges])
    meta = found[0].meta or {}
    assert len(meta["arguments"]) == meta["argument_count"]
    return meta["arguments"]


# ---------------------------------------------------------------- literals

def test_a_literal_states_its_type_in_csharps_own_name(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "class Main { void Run(Svc s) {\n"
        "  s.F(1, 1L, 2u, 3UL, 3000000000, 0x10, 1_000, 1.0, 1f, 2d, 1m, 1e3,\n"
        "      'c', true, \"s\", @\"v\", \"\"\"raw\"\"\", $\"i{s}\", -1, -1.5f);\n"
        "} }\n"
    ), "Main.Run")
    assert _stated(edges, "F") == [
        {"type": "int"}, {"type": "long"}, {"type": "uint"}, {"type": "ulong"},
        {"type": "uint"}, {"type": "int"}, {"type": "int"}, {"type": "double"},
        {"type": "float"}, {"type": "double"}, {"type": "decimal"}, {"type": "double"},
        {"type": "char"}, {"type": "bool"}, {"type": "string"}, {"type": "string"},
        {"type": "string"}, {"type": "string"}, {"type": "int"}, {"type": "float"},
    ]


def test_a_literal_whose_type_is_not_one_name_states_nothing(tmp_path: Path) -> None:
    # A UTF-8 literal is a ReadOnlySpan<byte>; a negated unsigned literal and
    # one too large for any integer type are not typed here.
    edges = _stubs(tmp_path, (
        "class Main { void Run(Svc s) {\n"
        "  s.F(\"u\"u8, -3000000000, 99999999999999999999, 18446744073709551615UL,"
        " 9223372036854775808L, 5);\n"
        "} }\n"
    ), "Main.Run")
    assert _stated(edges, "F") == [{}, {}, {}, {"type": "ulong"}, {"type": "ulong"},
                                   {"type": "int"}]


def test_a_top_level_statement_states_its_arguments(tmp_path: Path) -> None:
    result = analyze_csharp(_write(tmp_path, {"Program.cs": "Run(1, \"a\");\n"}))
    (stub,) = [e for e in result.edges if e.edge_type == "calls"]
    assert (stub.meta or {})["arguments"] == [{"type": "int"}, {"type": "string"}]


def test_a_named_argument_states_its_label(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "class Main { void Run(Svc s, Thing t) { s.F(timeout: 1, t, retry: t); } }\n"
    ), "Main.Run")
    assert _stated(edges, "F") == [
        {"label": "timeout", "type": "int"}, {"type": "Thing"},
        {"label": "retry", "type": "Thing"},
    ]


# --------------------------------------------------------------- variables

def test_a_variable_states_the_type_its_declaration_writes(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "class Main {\n"
        "  Field f; int[] numbers;\n"
        "  void Run(Svc s, Param p, ref Ref r, params string[] rest, Box<int>? b) {\n"
        "    Local l = null; var n = new Made<int>(); var c = (Cast)p; var a = p as As;\n"
        "    global::Ns.Global g = null; int[,] grid = null; ref int slot = ref numbers[0];\n"
        "    int?[] maybe = null; ref int[] row = ref numbers;\n"
        "    s.F(p, l, f, this.f, n, c, a, r, rest, b, numbers, g, grid, slot, maybe, row);\n"
        "  }\n"
        "}\n"
    ), "Main.Run")
    assert _stated(edges, "F") == [
        {"type": "Param"}, {"type": "Local"}, {"type": "Field"}, {"type": "Field"},
        {"type": "Made<int>"}, {"type": "Cast"}, {"type": "As"}, {"type": "Ref"},
        {"type": "string[]"}, {"type": "Box<int>"}, {"type": "int[]"},
        {"type": "Ns.Global"}, {"type": "int[,]"}, {"type": "int"}, {}, {"type": "int[]"},
    ]


def test_a_variable_of_no_written_type_states_nothing(tmp_path: Path) -> None:
    # ``var`` from a call's result, from a literal, ``dynamic``, a tuple, a
    # pointer, a lambda's untyped parameter, a deconstruction, and a name
    # nothing declares.
    edges = _stubs(tmp_path, (
        "class Main {\n"
        "  Svc Make() => null;\n"
        "  unsafe void Run(Svc s, dynamic d, (int, int) pair, int* ptr) {\n"
        "    var m = Make(); var i = 1; var (x, y) = pair;\n"
        "    System.Action<int> act = k => s.G(k);\n"
        "    s.F(m, i, d, pair, ptr, x, unknown, Make());\n"
        "  }\n"
        "}\n"
    ), "Main.Run")
    assert _stated(edges, "F") == [{}, {}, {}, {}, {}, {}, {}, {}]


def test_a_local_hides_a_field_of_its_name_and_closes_with_its_scope(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "class Main {\n"
        "  Field v;\n"
        "  void Run(Svc s) {\n"
        "    { var v = Make(); s.F(v); }\n"
        "    s.G(v);\n"
        "  }\n"
        "  Svc Make() => null;\n"
        "}\n"
    ), "Main.Run")
    assert _stated(edges, "F") == [{}]
    assert _stated(edges, "G") == [{"type": "Field"}]


def test_an_out_ref_or_in_argument_states_its_variables_type(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "class Main { void Run(Svc s, Thing t) {\n"
        "  s.F(out Made m, out var v, ref t, in t, out t, out _);\n"
        "} }\n"
    ), "Main.Run")
    assert _stated(edges, "F") == [
        {"type": "Made"}, {}, {"type": "Thing"}, {"type": "Thing"}, {"type": "Thing"}, {},
    ]


# ------------------------------------------------- expressions that write a type

def test_an_expression_that_writes_its_type_states_it(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "namespace Ns {\n"
        "class Outer<T, U> {\n"
        "  void Run(Svc s, object o) {\n"
        "    s.F(new Made<int>(1), new int[3], new Made[2, 4], (Cast)o, o as As,\n"
        "        typeof(Made), this, nameof(o), default(long), (1), ((Cast)o),\n"
        "        new System.Text.StringBuilder());\n"
        "  }\n"
        "}\n"
        "}\n"
    ), "Outer.Run")
    assert _stated(edges, "F") == [
        {"type": "Made<int>"}, {"type": "int[]"}, {"type": "Made[,]"}, {"type": "Cast"},
        {"type": "As"}, {"type": "System.Type"}, {"type": "Outer<T,U>"}, {"type": "string"},
        {"type": "long"}, {"type": "int"}, {"type": "Cast"},
        {"type": "System.Text.StringBuilder"},
    ]


def test_an_expression_that_does_not_write_its_type_states_nothing(tmp_path: Path) -> None:
    # A target-typed ``new()``, an implicitly typed array, ``default``, a
    # call's result, an operator, a member of another value, a conditional.
    edges = _stubs(tmp_path, (
        "class Main { void Run(Svc s, Thing t, bool b) {\n"
        "  s.F(new(), new[] { 1 }, default, t.Get(), 1 + 2, t.Name, b ? 1 : 2,\n"
        "      stackalloc int[1]);\n"
        "} }\n"
    ), "Main.Run")
    assert _stated(edges, "F") == [{}, {}, {}, {}, {}, {}, {}, {}]


# ------------------------------------------------------------------ shapes

def test_null_a_lambda_an_anonymous_method_and_a_method_group_state_their_shape(
    tmp_path: Path,
) -> None:
    edges = _stubs(tmp_path, (
        "class Main {\n"
        "  void Handler() {}\n"
        "  int Prop { get; }\n"
        "  void Run(Svc s) {\n"
        "    void Local() {}\n"
        "    s.F(null, () => 1, x => { }, async () => { }, delegate { }, Handler,\n"
        "        Local, this.Handler, Prop, (a, b) => a, delegate (int a) { });\n"
        "  }\n"
        "}\n"
    ), "Main.Run")
    assert _stated(edges, "F") == [
        {"shape": "null"}, {"shape": "lambda", "arity": 0}, {"shape": "lambda", "arity": 1},
        {"shape": "lambda", "arity": 0}, {"shape": "lambda"}, {"shape": "lambda"},
        {"shape": "lambda"}, {"shape": "lambda"}, {}, {"shape": "lambda", "arity": 2},
        {"shape": "lambda", "arity": 1},
    ]


def test_a_local_named_as_a_method_is_no_method_group(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "class Main {\n"
        "  void Handler() {}\n"
        "  void Run(Svc s) { var Handler = Make(); s.F(Handler); }\n"
        "  Svc Make() => null;\n"
        "}\n"
    ), "Main.Run")
    assert _stated(edges, "F") == [{}]


# ---------------------------------------------------- every stub states them

def test_every_stub_route_states_its_arguments(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "class Main : Base {\n"
        "  void Run(Svc s) {\n"
        "    base.B(1);\n"
        "    Bare(\"x\");\n"
        "    this.Mine(1L);\n"
        "    s.Typed(true);\n"
        "    Util.Static('c');\n"
        "    Make().Chained(1.0);\n"
        "    new Lib<int>(1, \"a\");\n"
        "    new System.Text.StringBuilder(\"x\");\n"
        "    new Lib { };\n"
        "  }\n"
        "  Svc Make() => null;\n"
        "}\n"
    ), "Main.Run")
    by_name = {(e.meta or {}).get("callee_name") or e.dst.split(":")[-2]: (e.meta or {})
               for e in edges}
    assert by_name["B"]["arguments"] == [{"type": "int"}]
    assert by_name["Bare"]["arguments"] == [{"type": "string"}]
    assert by_name["Mine"]["arguments"] == [{"type": "long"}]
    assert by_name["Typed"]["arguments"] == [{"type": "bool"}]
    assert by_name["Static"]["arguments"] == [{"type": "char"}]
    assert by_name["Chained"]["arguments"] == [{"type": "double"}]
    constructions = sorted(
        (e.line, (e.meta or {}).get("callee_name"), (e.meta or {}).get("arguments"))
        for e in edges if e.edge_type == "instantiates"
    )
    assert constructions == [
        (9, "Lib", [{"type": "int"}, {"type": "string"}]),
        (10, "System.Text.StringBuilder", [{"type": "string"}]),
        (11, "Lib", []),
    ]


# -------------------------------------------------------------- end to end

_DELEGATES = (
    "namespace Lib {\n"
    "public class Policy {\n"
    "  public void Run(System.Action<int> a, int n) {}\n"
    "  public void Run(System.Func<int, int, int> f, int n) {}\n"
    "  public void Run(System.Action<int, int, int> g, int n) {}\n"
    "}\n"
    "}\n"
)


def test_end_to_end_a_lambdas_parameter_count_chooses_the_delegate(tmp_path: Path) -> None:
    data = _map(tmp_path, {
        "Lib/Policy.cs": _DELEGATES,
        "App/Main.cs": (
            "using System;\n"
            "using Lib;\n"
            "namespace App {\n"
            "class Main {\n"
            "  void Go(Policy p, Action<int, int, int> three) {\n"
            "    p.Run(x => { }, 1);\n"
            "    p.Run((a, b) => a, 1);\n"
            "    p.Run(three, 1);\n"
            "    p.Run(delegate { }, 1);\n"
            "  }\n"
            "}\n"
            "}\n"
        ),
    })
    found = _targets(data, "Main.Go")
    assert found.get(6) == ["(System.Action<int> a, int n)"]
    assert found.get(7) == ["(System.Func<int, int, int> f, int n)"]
    assert found.get(8) == ["(System.Action<int, int, int> g, int n)"]
    # Control: an anonymous method with no parameter list takes any of them.
    assert 9 not in found

def _map(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    root = _write(tmp_path / "repo", files)
    out = tmp_path / "map.json"
    run_behavior_map(root, out)
    return json.loads(out.read_text())


def _targets(data: dict[str, Any], caller: str) -> dict[int, list[str]]:
    """Per line of ``caller``, the signatures its resolved calls reach."""
    nodes = {n["id"]: n for n in data["nodes"]}
    src = next(n["id"] for n in data["nodes"] if n["name"] == caller)
    found: dict[int, list[str]] = {}
    for e in data["edges"]:
        if e["src"] == src and e["type"] == "calls" and e.get("is_resolved", True):
            target = nodes[e["dst"]]
            found.setdefault(e["line"], []).append(target.get("signature") or "")
    return found


_OVERLOADS = (
    "namespace Lib {\n"
    "public class Svc {\n"
    "  public void Put(string key) {}\n"
    "  public void Put(byte[] key) {}\n"
    "  public void Put(Item item) {}\n"
    "}\n"
    "public class Item {}\n"
    "}\n"
)


def test_end_to_end_the_stated_types_choose_the_overload(tmp_path: Path) -> None:
    data = _map(tmp_path, {
        "Lib/Svc.cs": _OVERLOADS,
        "App/Main.cs": (
            "using Lib;\n"
            "namespace App {\n"
            "class Main {\n"
            "  void Run(Svc s, byte[] raw, object o) {\n"
            "    s.Put(\"k\");\n"
            "    s.Put(raw);\n"
            "    s.Put(o);\n"
            "  }\n"
            "}\n"
            "}\n"
        ),
    })
    found = _targets(data, "Main.Run")
    assert found.get(5) == ["(string key)"]
    assert found.get(6) == ["(byte[] key)"]
    # Control: an ``object`` argument fits none definitely: a tie, unresolved.
    assert 7 not in found
    # The three sites fold into one stub, which lists each site's candidates.
    # The linker answered lines 5 and 6 and said so, so the stub is split:
    # the open call on line 7 stays in the edge list, and the record for the
    # answered lines is kept beside it (ADR-0057 §14.1, §14.2). The per-site
    # value lists are sets, not aligned with the lines, and stay on both.
    def of_put(records: list) -> list:
        return [e for e in records if e["type"] == "calls"
                and not e.get("is_resolved", True) and e["meta"].get("callee_name") == "Put"]

    (stub,) = of_put(data["edges"])
    (answered,) = of_put(data["superseded_stubs"]["edges"])
    assert (stub["line"], "call_lines" in stub["meta"]) == (7, False)
    assert "superseded_by" not in stub["meta"] and "answered_lines" not in stub["meta"]
    assert answered["meta"]["call_lines"] == [5, 6]
    assert [entry[0] for entry in answered["meta"]["answered_lines"]["inherited-calls-linker"]] == [5, 6]
    for record in (stub, answered):
        assert record["meta"]["arguments_values"] == [
            [{"type": "byte[]"}], [{"type": "object"}], [{"type": "string"}]]
        assert [len(c) for c in record["meta"]["candidates_values"] if c] == [3]


# ------------------------------------------- a name error recovery invented

def test_a_label_the_parser_invented_states_no_label(tmp_path: Path) -> None:
    """``N( : is )`` does not parse: tree-sitter's recovery gives the
    argument a zero-width ``name``. The source writes no label there, so the
    entry states none (an empty label is no label the contract accepts, and
    stating it ended the file's edge pass); the call is still read."""
    result = analyze_csharp(_write(tmp_path, {
        "Main.cs": "class Main { void Run() { N( : is ); } void N(int a) {} }\n",
    }))
    assert [f["reason"] for f in result.run.failed_files
            if f["reason"].startswith("analysis_error")] == []
    calls = [e for e in result.edges if e.edge_type == "calls"]
    assert calls, result.edges
    for edge in calls:
        assert all("label" not in entry for entry in (edge.meta or {}).get("arguments", []))
