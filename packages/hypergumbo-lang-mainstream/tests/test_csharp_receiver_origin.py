# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/csharp.py
"""What the C# analyzer hands the shared pass to type a call's result (ADR-0064 step 1).

The analyzer types a call's result only where it binds the call itself.
Where it does not, the shared pass resolves the producing call and reads the
type its declaration returns. For that:

* every method and local function records ``meta["return_type"]``, the type
  its declaration returns AS WRITTEN (type arguments kept, ``Task<User>`` not
  unwrapped), no key for ``void``;
* a method-call stub that states nothing about its receiver states where it
  CAME FROM (``meta["receiver_origin"]``) when it is a call's result: an
  inline call (``F().M()``, ``a.B().M()``, a chain up to the cap) or a
  ``var`` local whose initializer is a call, seen through parentheses and
  ``!``, never through ``await``, a cast or ``as``. The producing call is
  stated as a stub of it would state it;
* the analyzer types the result of a call it binds itself (a ``var`` it
  initialises, a chained call's receiver) from the callee's declared return
  type, a repository type too: the extension-method linker reads only a
  stub's own ``receiver_type_hint``. A ``Task<User>`` is a ``Task<User>``,
  never a ``User``;
* a null-conditional call ``a?.M()`` is a call on ``a``, as ``a.M()`` is.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.ir import Edge
from hypergumbo_core.linkers.inherited_calls import _written_return_type
from hypergumbo_core.receiver_origin import DEPTH_CAP
from hypergumbo_lang_mainstream.csharp import analyze_csharp


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


# ------------------------------------------------------------ return_type

_RETURNS = (
    "using System.Threading.Tasks;\n"
    "using System.Collections.Generic;\n"
    "namespace App {\n"
    "public class Outer { public class Inner {} }\n"
    "public class User {}\n"
    "public class S {\n"
    "    public Task<User> A() => null;\n"
    "    public IEnumerable<T> B<T>() => null;\n"
    "    public User? C() => null;\n"
    "    public int? D() => null;\n"
    "    public Outer.Inner E() => null;\n"
    "    public Dictionary<string,   int> F() => null;\n"
    "    public User[] G() => null;\n"
    "    public (int, string) H() => default;\n"
    "    public void V() {}\n"
    "    public async Task W() {}\n"
    "    public int Run() {\n"
    "        User Local() => null;\n"
    "        void Quiet() {}\n"
    "        return 0;\n"
    "    }\n"
    "}\n"
    "}\n"
)


def _return_types(tmp_path: Path) -> dict[str, object]:
    result = analyze_csharp(_write(tmp_path, {"S.cs": _RETURNS}))
    return {
        s.name: (s.meta or {}).get("return_type", "<none>")
        for s in result.symbols if s.kind in ("method", "function")
    }


def test_a_method_records_its_return_type_as_written(tmp_path: Path) -> None:
    found = _return_types(tmp_path)
    # Reach: every method of the fixture is a symbol.
    assert {"S.A", "S.B", "S.V", "S.W", "S.Run"} <= set(found)
    assert found["S.A"] == "Task<User>"  # not unwrapped
    assert found["S.B"] == "IEnumerable<T>"
    assert found["S.C"] == "User?"
    assert found["S.D"] == "int?"
    assert found["S.E"] == "Outer.Inner"
    assert found["S.F"] == "Dictionary<string, int>"  # one space per run
    assert found["S.G"] == "User[]"
    assert found["S.H"] == "(int, string)"
    assert found["S.Run"] == "int"
    assert found["S.W"] == "Task"


def test_void_records_no_return_type(tmp_path: Path) -> None:
    found = _return_types(tmp_path)
    assert found["S.V"] == "<none>"
    # Control: a method beside it that returns a type records it.
    assert found["S.Run"] == "int"


def test_a_local_function_records_its_return_type(tmp_path: Path) -> None:
    found = _return_types(tmp_path)
    assert found["S.Run.Local"] == "User"
    assert found["S.Run.Quiet"] == "<none>"


def test_the_shared_reader_takes_the_spellings_that_name_one_type() -> None:
    """What the shared pass (``inherited_calls._written_return_type``) makes
    of what this analyzer writes: a type it can look up, or nothing. A
    ``Task<User>`` is a ``Task`` (no unwrap), a ``User?`` a ``User``; an
    array and a tuple name no type whose methods the receiver has."""
    assert _written_return_type("User?") == "User"
    assert _written_return_type("Task<User>") == "Task<User>"
    assert _written_return_type("Outer.Inner") == "Outer.Inner"
    assert _written_return_type("Dictionary<string, int>") == "Dictionary<string, int>"
    assert _written_return_type("User[]") is None
    assert _written_return_type("(int, string)") is None


# ------------------------------------------------------------ origins

_LIB = (
    "namespace Lib {\n"
    "public class Conn {\n"
    "    public Conn Open() { return this; }\n"
    "    public Stmt Prepare(string q) { return null; }\n"
    "    public Conn Prop { get; }\n"
    "}\n"
    "public class Stmt { public void Close() {} }\n"
    "public class Factory {\n"
    "    public static Conn Create() { return null; }\n"
    "    public Conn Build() { return null; }\n"
    "}\n"
    "}\n"
)

_CREATE = {"kind": "call", "callee": "Create", "argument_count": 0,
           "qualifier": "Factory", "call_construct": "method"}


def _svc(body: str, members: str = "") -> dict[str, str]:
    """``Lib/L.cs`` and ``App/Svc.cs``, ``body`` in ``Run(Factory f, Conn c)``."""
    return {"Lib/L.cs": _LIB, "App/Svc.cs": (
        "using Lib;\n"
        "using System.Threading.Tasks;\n"
        "namespace App {\n"
        "public class Base { protected Conn Mk() { return null; } }\n"
        "public class Svc : Base {\n"
        f"{members}"
        "    public async Task Run(Factory f, Conn c) {\n"
        f"{body}"
        "    }\n"
        "}\n"
        "}\n"
    )}


def _stubs(tmp_path: Path, files: dict[str, str]) -> dict[tuple[str, int], Edge]:
    """Every unresolved call stub of ``App/Svc.cs``, by (callee, line)."""
    result = analyze_csharp(_write(tmp_path, files))
    svc = {s.id for s in result.symbols if s.path.endswith("Svc.cs")}
    return {
        ((e.meta or {}).get("callee_name", ""), e.line): e
        for e in result.edges
        if e.edge_type == "calls" and not e.is_resolved and e.src in svc
    }


def _receiver(edge: Edge) -> dict[str, Any]:
    """What the stub says about its receiver."""
    meta = edge.meta or {}
    return {k: meta[k] for k in ("receiver_origin", "receiver_type_hint", "qualifier",
                                 "enclosing_class", "super_receiver") if k in meta}


# The body's first line is line 7 of App/Svc.cs (8 with one member line).
_L = 7


def test_an_inline_call_the_analyzer_does_not_type_is_the_origin(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path, _svc("        Factory.Create().Open();\n"))
    # Reach: the producing call is a stub of its own, stating its qualifier.
    assert _receiver(stubs[("Create", _L)]) == {"qualifier": "Factory"}
    assert _receiver(stubs[("Open", _L)]) == {"receiver_origin": _CREATE}


def test_a_chain_states_each_untyped_link(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path, _svc('        Factory.Create().Open().Prepare("q").Close();\n'))
    opened = {"kind": "call", "callee": "Open", "argument_count": 0,
              "call_construct": "method", "receiver": _CREATE}
    assert _receiver(stubs[("Open", _L)]) == {"receiver_origin": _CREATE}
    assert _receiver(stubs[("Prepare", _L)]) == {"receiver_origin": opened}
    assert _receiver(stubs[("Close", _L)]) == {"receiver_origin": {
        "kind": "call", "callee": "Prepare", "argument_count": 1,
        "call_construct": "method", "receiver": opened}}


def test_a_link_on_a_typed_receiver_states_that_type(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path, _svc(
        "        f.Build().Open();\n"
        "        new Factory().Build().Open();\n"
    ))
    built = {"kind": "call", "callee": "Build", "argument_count": 0,
             "receiver_type_hint": "Factory", "call_construct": "method"}
    assert _receiver(stubs[("Open", _L)]) == {"receiver_origin": built}
    assert _receiver(stubs[("Open", _L + 1)]) == {"receiver_origin": built}


def test_a_bare_this_and_base_call_state_their_enclosing_type(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path, _svc(
        "        Mk().Open();\n"
        "        this.Mk().Open();\n"
        "        base.Mk().Open();\n"
    ))
    mk = {"kind": "call", "callee": "Mk", "argument_count": 0, "enclosing_class": "Svc"}
    # Reach: the producing call is a stub stating its enclosing type.
    assert _receiver(stubs[("Mk", _L)]) == {"enclosing_class": "Svc"}
    assert _receiver(stubs[("Open", _L)]) == {"receiver_origin": mk}
    assert _receiver(stubs[("Open", _L + 1)]) == {"receiver_origin": mk}
    assert _receiver(stubs[("Open", _L + 2)]) == {
        "receiver_origin": {**mk, "super_receiver": True}}


def test_a_var_bound_to_a_call_states_the_call(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path, _svc(
        "        var x = Factory.Create();\n"
        "        x.Open();\n"
        "        var y = (Factory.Create());\n"
        "        y.Open();\n"
        "        var z = Factory.Create()!;\n"
        "        z!.Open();\n"
        "        using var u = Factory.Create();\n"
        "        u.Open();\n"
    ))
    for line in (_L + 1, _L + 3, _L + 5, _L + 7):
        assert _receiver(stubs[("Open", line)]) == {"receiver_origin": _CREATE}, line


def test_a_var_bound_to_anything_else_states_no_origin(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path, _svc(
        "        var a = c.Prop;\n"
        "        a.Open();\n"
        "        var (b, d) = Factory.Create();\n"
        "        b.Open();\n"
        "        Conn e = Factory.Create();\n"
        "        e.Open();\n"
    ))
    assert _receiver(stubs[("Open", _L + 1)]) == {}
    assert _receiver(stubs[("Open", _L + 3)]) == {}
    # Control: a declaration that writes its type is typed by it.
    assert _receiver(stubs[("Open", _L + 5)]) == {"receiver_type_hint": "Conn"}


def test_await_a_cast_and_as_are_not_seen_through(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path, _svc(
        "        (await Task.FromResult(Factory.Create())).Open();\n"
        "        var t = await Task.FromResult(Factory.Create());\n"
        "        t.Open();\n"
        "        ((object)Factory.Create()).Open();\n"
        "        (Factory.Create() as object).Open();\n"
        "        (Factory.Create()).Open();\n"
    ))
    for line in (_L, _L + 2, _L + 3, _L + 4):
        assert "receiver_origin" not in _receiver(stubs[("Open", line)]), line
    # Control: parentheses alone are seen through.
    assert _receiver(stubs[("Open", _L + 5)]) == {"receiver_origin": _CREATE}


def test_a_property_read_in_the_chain_states_no_origin(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path, _svc(
        "        Factory.Create().Prop.Open();\n"
        "        var x = Factory.Create();\n"
        "        x.Prop.Open();\n"
        "        x.Open();\n"
    ))
    assert _receiver(stubs[("Open", _L)]) == {}
    assert _receiver(stubs[("Open", _L + 2)]) == {}
    # Control: the local itself states its origin.
    assert _receiver(stubs[("Open", _L + 3)]) == {"receiver_origin": _CREATE}


def test_a_local_function_or_a_hiding_local_states_no_origin(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path, _svc(
        "        Conn Local() => null;\n"
        "        Local().Open();\n"
        "        System.Func<Conn> Mk = () => null;\n"
        "        Mk().Open();\n"
    ))
    assert _receiver(stubs[("Open", _L + 1)]) == {}
    assert _receiver(stubs[("Open", _L + 3)]) == {}


def test_a_delegates_result_or_a_bare_call_in_no_type_states_no_origin(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path, _svc("        Getter()().Open();\n"))
    assert _receiver(stubs[("Open", _L)]) == {}
    result = analyze_csharp(_write(tmp_path / "top", {"Program.cs": (
        "Make().Open();\n"
        "Factory.Create().Open();\n"
    )}))
    opened = {e.line: (e.meta or {}) for e in result.edges
              if e.edge_type == "calls" and (e.meta or {}).get("callee_name") == "Open"}
    # A top-level statement's bare call names no type to look it up in.
    assert "receiver_origin" not in opened[1]
    # Control: a qualified call there states its origin.
    assert opened[2]["receiver_origin"]["callee"] == "Create"


def test_a_chain_deeper_than_the_cap_states_no_origin(tmp_path: Path) -> None:
    within = "Factory.Create()" + ".Open()" * (DEPTH_CAP - 1) + ".Close();\n"
    beyond = "Factory.Create()" + ".Open()" * DEPTH_CAP + ".Close();\n"
    stubs = _stubs(tmp_path, _svc(f"        {within}        {beyond}"))
    origin = _receiver(stubs[("Close", _L)])["receiver_origin"]
    depth = 0
    while origin is not None:
        depth, origin = depth + 1, origin.get("receiver")
    assert depth == DEPTH_CAP
    assert _receiver(stubs[("Close", _L + 1)]) == {}


def test_an_origin_closes_with_its_scope(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path, _svc(
        "        { var x = Factory.Create(); x.Open(); }\n"
        "        { var x = c.Prop; x.Open(); }\n"
        "        { Conn x = null; x.Open(); }\n",
        members="    void Other() { x.Open(); }\n",
    ))
    assert _receiver(stubs[("Open", _L + 1)]) == {"receiver_origin": _CREATE}
    assert _receiver(stubs[("Open", _L + 2)]) == {}
    assert _receiver(stubs[("Open", _L + 3)]) == {"receiver_type_hint": "Conn"}
    # Another member's ``x`` is no local of this one.
    assert "receiver_origin" not in _receiver(stubs[("Open", 6)])


def test_a_lambda_parameter_hides_an_outer_origin_of_its_name(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path, _svc(
        "        var x = Factory.Create();\n"
        "        System.Action<object> a = x => x.Open();\n"
        "        x.Open();\n"
    ))
    assert _receiver(stubs[("Open", _L + 1)]) == {}
    # Control: past the lambda, the outer local states its origin again.
    assert _receiver(stubs[("Open", _L + 2)]) == {"receiver_origin": _CREATE}


def test_a_typed_name_read_through_the_null_forgiving_mark_is_typed(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path, _svc(
        "        Conn? n = null;\n"
        "        n!.Prepare(\"q\");\n"
        "        (n).Prepare(\"q\");\n"
    ))
    assert _receiver(stubs[("Prepare", _L + 1)]) == {"receiver_type_hint": "Conn"}
    assert _receiver(stubs[("Prepare", _L + 2)]) == {"receiver_type_hint": "Conn"}


# ------------------------------------------------------------ end to end


def _map(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    repo = _write(tmp_path / "repo", files)
    out = tmp_path / "out.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _resolved(data: dict[str, Any], callee: str) -> set[tuple[str, str]]:
    """(target's qualified name, mark) of each resolved call from ``Svc.Run``
    to a method named ``callee``."""
    nodes = {n["id"]: n for n in data["nodes"]}
    return {
        (nodes[e["dst"]].get("qualified_name") or "", (e.get("meta") or {}).get("resolved_by"))
        for e in data["edges"]
        if e["type"] == "calls" and e.get("is_resolved")
        and not (e.get("meta") or {}).get("superseded_by")
        and nodes.get(e["src"], {}).get("name") == "Svc.Run"
        and e["dst"] in nodes and nodes[e["dst"]]["name"].endswith("." + callee)
    }


def test_end_to_end_a_var_bound_to_another_files_call_binds_through_its_type(
    tmp_path: Path,
) -> None:
    data = _map(tmp_path, _svc("        var x = Factory.Create();\n        x.Open();\n"))
    # Reach: the producing call binds by its qualifier.
    assert _resolved(data, "Create") == {("Lib.Factory.Create", "qualified")}
    assert _resolved(data, "Open") == {("Lib.Conn.Open", "receiver_type")}


def test_end_to_end_an_inline_chain_binds_each_link(tmp_path: Path) -> None:
    data = _map(tmp_path, _svc('        Factory.Create().Open().Prepare("q").Close();\n'))
    assert _resolved(data, "Open") == {("Lib.Conn.Open", "receiver_type")}
    assert _resolved(data, "Prepare") == {("Lib.Conn.Prepare", "receiver_type")}
    assert _resolved(data, "Close") == {("Lib.Stmt.Close", "receiver_type")}


def test_end_to_end_a_receiver_through_await_stays_open(tmp_path: Path) -> None:
    data = _map(tmp_path, _svc(
        "        var t = await Task.FromResult(Factory.Create());\n        t.Open();\n"))
    assert _resolved(data, "Open") == set()


# ------------------------------------------------------------ who types a result

_OWN = (
    "using System.Threading.Tasks;\n"
    "namespace App {\n"
    "public class User { public string Greet() { return \"\"; } }\n"
    "public class Svc {\n"
    "    public Task<User> GetAsync() { return null; }\n"
    "    public User Get() { return null; }\n"
    "    public Conn Db() { return null; }\n"
    "    public void Run() {\n"
    "        var t = GetAsync(); t.Greet();\n"                 # 9
    "        GetAsync().Greet();\n"                           # 10
    "        var x = Get(); x.Greet();\n"                     # 11
    "        Get().Greet();\n"                                # 12
    "        User Local() => null;\n"                         # 13
    "        var u = Local(); u.Greet();\n"                   # 14
    "        Db().Open();\n"                                  # 15
    "    }\n"
    "}\n"
    "}\n"
)


def _run_edges(tmp_path: Path) -> list[Edge]:
    result = analyze_csharp(_write(tmp_path, {"Svc.cs": _OWN}))
    run = next(s.id for s in result.symbols if s.name == "Svc.Run")
    return [e for e in result.edges if e.edge_type == "calls" and e.src == run]


def _greet(edges: list[Edge], line: int) -> dict[str, Any]:
    found = [e for e in edges if e.line == line and e.dst.split(":")[-2].endswith("Greet")]
    assert len(found) == 1, (line, [(e.dst, e.meta) for e in edges])
    return {"resolved": found[0].is_resolved, **_receiver(found[0])}


def test_a_task_is_not_typed_as_its_result(tmp_path: Path) -> None:
    edges = _run_edges(tmp_path)
    task = {"resolved": False, "receiver_type_hint": "Task<User>"}
    assert _greet(edges, 9) == task
    assert _greet(edges, 10) == task


def test_a_result_this_file_binds_is_typed_here(tmp_path: Path) -> None:
    """A repository type too: an extension method on it is found only by a
    stub's own ``receiver_type_hint``."""
    edges = _run_edges(tmp_path)
    # Reach: the producing call is bound by the analyzer to the own method.
    assert any(e.is_resolved and e.line == 11 and e.dst.split(":")[-2] == "Svc.Get"
               for e in edges)
    assert _greet(edges, 11) == {"resolved": True}
    assert _greet(edges, 12) == {"resolved": True}


def test_a_local_function_or_library_result_is_typed_by_the_analyzer(tmp_path: Path) -> None:
    edges = _run_edges(tmp_path)
    # No origin can name a local function: the analyzer types its result.
    assert _greet(edges, 14) == {"resolved": True}
    # ``Conn`` is no type of the repository: carried as the receiver's type.
    opened = [e for e in edges if e.line == 15 and not e.is_resolved]
    assert [_receiver(e) for e in opened] == [{"receiver_type_hint": "Conn"}]


def test_end_to_end_an_extension_of_a_task_is_found_on_the_task(tmp_path: Path) -> None:
    data = _map(tmp_path, {"Svc.cs": (
        "using System.Threading.Tasks;\n"
        "namespace App {\n"
        "public class User { public string Greet() { return \"\"; } }\n"
        "public static class Ext {\n"
        "    public static Task<T> Cast<T>(this Task<User> task) => null;\n"
        "}\n"
        "public class Svc {\n"
        "    public Task<User> GetAsync() { return null; }\n"
        "    public void Run() { GetAsync().Cast<int>(); var t = GetAsync(); t.Greet(); }\n"
        "}\n"
        "}\n"
    )})
    nodes = {n["id"]: n for n in data["nodes"]}
    reached = {
        nodes[e["dst"]]["name"]
        for e in data["edges"]
        if e["type"] == "calls" and e.get("is_resolved")
        and not (e.get("meta") or {}).get("superseded_by")
        and nodes.get(e["src"], {}).get("name") == "Svc.Run" and e["dst"] in nodes
    }
    assert "Ext.Cast" in reached
    assert "User.Greet" not in reached


# ------------------------------------------------------------ null-conditional calls


def test_a_null_conditional_call_is_a_call_on_its_receiver(tmp_path: Path) -> None:
    """``a?.M()`` reads as ``a.M()``: the same typing of ``a``, the same stub
    facts (WI-mozub)."""
    stubs = _stubs(tmp_path, _svc(
        "        c?.Open();\n"
        "        c.Open();\n"
        "        var x = Factory.Create(); x?.Open();\n"
        "        Factory.Create()?.Open();\n"
        "        c?.Prepare(\"q\")?.Close();\n"
        "        c?.Prepare(\"q\").Close();\n"
    ))
    # Reach: the plain call is a stub stating its receiver's type.
    assert _receiver(stubs[("Open", _L + 1)]) == {"receiver_type_hint": "Conn"}
    assert _receiver(stubs[("Open", _L)]) == {"receiver_type_hint": "Conn"}
    assert (stubs[("Open", _L)].meta or {}).get("call_construct") == "method"
    assert _receiver(stubs[("Open", _L + 2)]) == {"receiver_origin": _CREATE}
    assert _receiver(stubs[("Open", _L + 3)]) == {"receiver_origin": _CREATE}
    prepared = {"kind": "call", "callee": "Prepare", "argument_count": 1,
                "receiver_type_hint": "Conn", "call_construct": "method"}
    assert _receiver(stubs[("Prepare", _L + 4)]) == {"receiver_type_hint": "Conn"}
    assert _receiver(stubs[("Close", _L + 4)]) == {"receiver_origin": prepared}
    assert _receiver(stubs[("Close", _L + 5)]) == {"receiver_origin": prepared}


def test_a_null_conditional_receiver_is_never_a_type(tmp_path: Path) -> None:
    """``T?.M()`` does not compile for a type ``T`` (CS0119): a name read
    there is a value, never a ``qualifier``, never the module slot."""
    stubs = _stubs(tmp_path, _svc("        Logger?.Info();\n        Logger.Info();\n"))
    assert _receiver(stubs[("Info", _L)]) == {}
    assert stubs[("Info", _L)].dst.split(":")[1] == "external"
    # Control: without ``?.`` the name may be a type.
    assert _receiver(stubs[("Info", _L + 1)]) == {"qualifier": "Logger"}


def test_a_null_conditional_call_of_no_member_names_nothing(tmp_path: Path) -> None:
    """``f?[0]()`` and ``f?.Invoke()()`` call a delegate an indexer or a
    call returned: no method name, no stub; the named call beside it is
    one (reach)."""
    result = analyze_csharp(_write(tmp_path, {"A.cs": (
        "using System;\n"
        "class B { void Run(Func<int>[] f, Func<Func<int>> g) { f?[0](); g?.Invoke()(); } }\n"
    )}))
    run = next(s.id for s in result.symbols if s.name == "B.Run")
    names = [(e.meta or {}).get("callee_name") for e in result.edges
             if e.edge_type == "calls" and e.src == run]
    assert names == ["Invoke"]


def test_a_null_conditional_link_after_a_member_states_nothing(tmp_path: Path) -> None:
    """``a?.Prop?.M()``: the receiver is a property read (``a?.Prop``), as
    in ``a.Prop.M()``."""
    stubs = _stubs(tmp_path, _svc("        c?.Prop?.Open();\n        c?.Prop.Open();\n"))
    assert _receiver(stubs[("Open", _L)]) == {}
    assert _receiver(stubs[("Open", _L + 1)]) == {}


def test_end_to_end_a_null_conditional_call_binds(tmp_path: Path) -> None:
    data = _map(tmp_path, _svc(
        "        c?.Prepare(\"q\")?.Close();\n"
        "        var x = Factory.Create(); x?.Open();\n"
    ))
    assert _resolved(data, "Prepare") == {("Lib.Conn.Prepare", "receiver_type")}
    assert _resolved(data, "Close") == {("Lib.Stmt.Close", "receiver_type")}
    assert _resolved(data, "Open") == {("Lib.Conn.Open", "receiver_type")}


def test_a_null_conditional_call_of_the_own_type_binds_here(tmp_path: Path) -> None:
    result = analyze_csharp(_write(tmp_path, {"A.cs": (
        "class User { public string Greet() { return \"\"; } }\n"
        "class B { string Run(User u) { return u?.Greet(); } }\n"
    )}))
    run = next(s.id for s in result.symbols if s.name == "B.Run")
    greet = next(s.id for s in result.symbols if s.name == "User.Greet")
    calls = [e for e in result.edges if e.edge_type == "calls" and e.src == run]
    assert [(e.dst, e.is_resolved) for e in calls] == [(greet, True)]
