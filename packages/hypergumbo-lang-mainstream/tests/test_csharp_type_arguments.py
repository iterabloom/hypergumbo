# SPDX-License-Identifier: AGPL-3.0-or-later
"""C# overloads told apart by the type arguments a call writes (WI-tosut part b).

``Policy.Handle()`` and ``Policy.Handle<TException>()`` take the same
arguments; only the generic arity tells them apart, and a call that writes
its type arguments says which it means. The analyzer states both facts: a
method or local function symbol says how many type parameters it declares
itself (``meta["type_arity"]``, the key a type says it with), and every call
stub how many type arguments its call writes (``type_argument_count``).
The shared pass keeps the overloads of that arity
(``overload_arity.by_type_arguments``), and so does the analyzer's own bind
among its file's overloads. A call that writes none drops nothing.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_lang_mainstream.csharp import analyze_csharp


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def test_a_method_says_how_many_type_parameters_it_declares(tmp_path: Path) -> None:
    result = analyze_csharp(_write(tmp_path, {"Policy.cs": (
        "class Policy<TResult> {\n"
        "  void Handle() {}\n"
        "  void Handle<TException>() {}\n"
        "  void Pair<A, B>(A a, B b) {}\n"
        "  void Run() { void Local<T>(T t) {} void Plain() {} }\n"
        "  Policy() {}\n"
        "}\n"
    )}))
    arity = {(s.name, s.span.start_line if s.span else 0): (s.meta or {}).get("type_arity")
             for s in result.symbols if s.kind in ("method", "function", "constructor")}
    assert arity == {
        ("Policy.Handle", 2): 0, ("Policy.Handle", 3): 1, ("Policy.Pair", 4): 2,
        ("Policy.Run", 5): 0, ("Policy.Run.Local", 5): 1, ("Policy.Run.Plain", 5): 0,
        # Control: a constructor takes no type parameters of its own and says nothing.
        ("Policy.Policy", 6): None,
    }


def _stub_counts(tmp_path: Path, source: str, caller: str) -> dict[str, Any]:
    result = analyze_csharp(_write(tmp_path, {"Main.cs": source}))
    src = next(s.id for s in result.symbols if s.name == caller)
    return {
        (e.meta or {}).get("callee_name"): (e.meta or {}).get("type_argument_count", "absent")
        for e in result.edges if e.src == src and not e.is_resolved and e.edge_type == "calls"
    }


def test_every_call_stub_says_how_many_type_arguments_it_writes(tmp_path: Path) -> None:
    counts = _stub_counts(tmp_path, (
        "class Main : Base {\n"
        "  void Run(Svc s) {\n"
        "    s.Typed<int>();\n"
        "    s.Inferred(() => 1);\n"
        "    Policy.Handle<Ex>();\n"
        "    Bare<int, string>();\n"
        "    this.Mine<int>();\n"
        "    base.Up<int>();\n"
        "  }\n"
        "}\n"
    ), "Main.Run")
    assert counts == {"Typed": 1, "Inferred": 0, "Handle": 1, "Bare": 2, "Mine": 1, "Up": 1}


def test_a_construction_states_no_type_argument_count(tmp_path: Path) -> None:
    """``new Box<int>()``: the type arguments are the type's, not a method's."""
    result = analyze_csharp(_write(tmp_path, {"Main.cs": (
        "class Main { void Run() { new Box<int>(); } }\n"
    )}))
    (stub,) = [e for e in result.edges if e.edge_type == "instantiates"]
    assert "type_argument_count" not in (stub.meta or {})


def _own(tmp_path: Path, call: str) -> list[int]:
    """The lines of the overloads ``call``, written in ``Policy.Run``, binds."""
    result = analyze_csharp(_write(tmp_path, {"Policy.cs": (
        "class Policy {\n"
        "  void Handle(int x) {}\n"
        "  void Handle<TException>(int x) {}\n"
        "  void Handle<A, B>(int x) {}\n"
        f"  void Run() {{ {call}; }}\n"
        "}\n"
    )}))
    lines = {s.id: s.span.start_line for s in result.symbols if s.span}
    run = next(s.id for s in result.symbols if s.name == "Policy.Run")
    return [lines[e.dst] for e in result.edges
            if e.src == run and e.edge_type == "calls" and e.is_resolved]


def test_the_analyzers_own_bind_keeps_the_overload_of_the_written_arity(tmp_path: Path) -> None:
    assert _own(tmp_path / "a", "Handle<Ex>(1)") == [3]
    assert _own(tmp_path / "b", "this.Handle<A, B>(1)") == [4]


def test_end_to_end_the_written_arity_chooses_the_overload(tmp_path: Path) -> None:
    root = _write(tmp_path / "repo", {
        "Lib/Policy.cs": (
            "namespace Lib {\n"
            "public class Policy {\n"
            "  public static Policy Handle() => null;\n"
            "  public static Policy Handle<TException>() => null;\n"
            "}\n"
            "}\n"
        ),
        "App/Main.cs": (
            "using Lib;\n"
            "namespace App {\n"
            "class Main {\n"
            "  void Run() {\n"
            "    Policy.Handle<System.Exception>();\n"
            "  }\n"
            "  void Other() {\n"
            "    Policy.Handle();\n"
            "  }\n"
            "}\n"
            "}\n"
        ),
    })
    out = tmp_path / "map.json"
    run_behavior_map(root, out)
    data = json.loads(out.read_text())
    nodes = {n["id"]: n for n in data["nodes"]}

    def reached(caller: str) -> list[int]:
        src = next(n["id"] for n in data["nodes"] if n["name"] == caller)
        return [nodes[e["dst"]]["span"]["start_line"] for e in data["edges"]
                if e["src"] == src and e["type"] == "calls" and e.get("is_resolved", True)]

    assert reached("Main.Run") == [4]
    # Control: a call that writes none is a tie between the two, unresolved.
    assert reached("Main.Other") == []
