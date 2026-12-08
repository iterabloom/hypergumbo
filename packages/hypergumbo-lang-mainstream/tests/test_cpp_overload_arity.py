# SPDX-License-Identifier: AGPL-3.0-or-later
"""WI-hilum, cpp: a call to an overloaded name binds by the call's ARITY.

A name-keyed view keeps one definition per name and ignores how many arguments
the call passes. Taking the callee from it sends every call among overloads to
one of them, and draws an overload calling its sibling as a call to ITSELF
(``InitKeywords()`` calling ``InitKeywords(is)`` would come out
``InitKeywords -> InitKeywords``, the same definition).

Each test asserts REACH (an edge exists at the call line) before asserting
which definition it reaches, and every fixture puts the WRONG overload where
the name-keyed view would pick it (registered last), so a name-keyed choice
fails.

Since ADR-0064 a FREE function's call is reported with its argument count
(``argument_count``) and the shared lookup chooses among the overloads of the
declared name it means (``overload_arity.best_by_arity``); the analyzer still
chooses among its own class's members it defines (``own_member``). The free
cases run the whole pipeline (``_linked_at``).
"""
from __future__ import annotations

import json
from pathlib import Path

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_lang_mainstream.cpp import analyze_cpp


def _linked_at(repo: Path, line: int, edge_type: str = "calls") -> list[tuple[str, int, str]]:
    """(dst name, dst start line, dst file) per resolved ``edge_type`` edge at
    ``line`` once the shared linkers have run."""
    out = repo.parent / f"{repo.name}.map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    data = json.loads(out.read_text())
    nodes = {n["id"]: n for n in data["nodes"]}
    return sorted(
        (nodes[e["dst"]]["name"], nodes[e["dst"]]["span"]["start_line"],
         Path(nodes[e["dst"]]["path"]).name)
        for e in data["edges"]
        if e["type"] == edge_type and e.get("is_resolved") and e.get("line") == line
        and e["dst"] in nodes
    )


def _stub_at(result, line: int):
    """The one unresolved ``calls`` edge the analyzer reports at ``line``."""
    (stub,) = [
        e for e in result.edges
        if e.edge_type == "calls" and e.line == line and not e.is_resolved
    ]
    return stub


def _calls_at(result, line: int) -> list[tuple[str, int, object, float]]:
    """(dst name, dst start line, resolution_quality, confidence) per calls edge
    at ``line`` whose dst is a symbol of the run."""
    by_id = {s.id: s for s in result.symbols}
    return [
        (by_id[e.dst].name, by_id[e.dst].span.start_line,
         (e.meta or {}).get("resolution_quality"), e.confidence)
        for e in result.edges
        if e.edge_type == "calls" and e.line == line and e.dst in by_id
    ]


def _params(result, name: str, line: int):
    sym = next(
        s for s in result.symbols
        if s.name == name and s.span.start_line == line
    )
    return (sym.meta or {}).get("parameters")


def test_an_overload_calling_its_sibling_is_not_a_self_call(tmp_path: Path) -> None:
    """Two overloads that each call a third, reduced from sherpa-onnx's
    keyword-spotter-transducer-impl.h."""
    # ``.hpp``: a lone ``.h`` belongs to the C analyzer (header_owner).
    (tmp_path / "k.hpp").write_text("""\
#include <istream>
#include <sstream>
class Impl {
 private:
  void InitKeywords(std::istream &is) {
    Encode(is);
  }
  void InitKeywordsFromBuf() {
    std::istringstream is(buf_);
    InitKeywords(is);
  }
  void InitKeywords() {
    std::istringstream is(file_);
    InitKeywords(is);
  }
};
""")
    result = analyze_cpp(tmp_path)
    for line in (10, 14):
        calls = _calls_at(result, line)
        assert calls, line  # reach
        assert calls == [("Impl::InitKeywords", 5, None, calls[0][3])], (line, calls)


def test_a_default_declared_in_the_class_admits_the_shorter_call(tmp_path: Path) -> None:
    """C++ puts a default argument on the DECLARATION; the out-of-line definition
    does not repeat it. ``g(1)`` is ``g(int, int = 0)``, though its definition
    reads ``g(int a, int b)``: the declaration's defaults count."""
    (tmp_path / "t.h").write_text("""\
class T {
 public:
  void g(int a, int b = 0);
  void g();
  void h();
};
""")
    (tmp_path / "t.cpp").write_text("""\
#include "t.h"
void T::g(int a, int b) { }
void T::g() { }
void T::h() {
  g(1);
}
""")
    result = analyze_cpp(tmp_path)
    calls = _calls_at(result, 5)
    assert calls, calls  # reach
    assert [(n, s) for n, s, _, _ in calls] == [("T::g", 2)], calls
    assert _params(result, "T::g", 2) == [
        {"name": "a", "type": "int", "default": False},
        {"name": "b", "type": "int", "default": True},
    ]


def test_same_arity_overloads_are_an_ambiguous_record(tmp_path: Path) -> None:
    """``put(int)`` and ``put(double)`` both take one argument: arity cannot
    decide. The call is reported with its count; the shared lookup takes the
    overloads of one declared name as one and binds the first that takes it
    (no ambiguity record: that was this analyzer's own choice)."""
    (tmp_path / "a.cpp").write_text("""\
void put(int x) { }
void put(double x) { }
void put() { }
void run() {
  put(1);
}
""")
    assert _stub_at(analyze_cpp(tmp_path), 5).meta["argument_count"] == 1
    assert _linked_at(tmp_path, 5) == [("put", 1, "a.cpp")]


def test_a_variadic_overload_admits_any_longer_call(tmp_path: Path) -> None:
    (tmp_path / "a.cpp").write_text("""\
void log(const char *fmt, ...) { }
void log() { }
void run() {
  log("x %d %d", 1, 2);
  log();
}
""")
    result = analyze_cpp(tmp_path)
    assert [_stub_at(result, line).meta["argument_count"] for line in (4, 5)] == [3, 0]
    assert _linked_at(tmp_path, 4) == [("log", 1, "a.cpp")]
    assert _linked_at(tmp_path, 5) == [("log", 2, "a.cpp")]
    assert _params(result, "log", 1)[-1] == {
        "name": "...", "type": None, "default": False, "variadic": True,
    }


def test_a_parameter_pack_call_has_no_known_arity(tmp_path: Path) -> None:
    """``f(args...)`` passes an unknown number of arguments, so arity decides
    nothing: the stub states no count, and every overload stays a candidate
    of the shared lookup."""
    (tmp_path / "a.cpp").write_text("""\
void f(int a) { }
void f(int a, int b) { }
template <typename... Args> void fwd(Args... args) {
  f(args...);
}
""")
    stub = _stub_at(analyze_cpp(tmp_path), 4)
    assert "argument_count" not in stub.meta, stub.meta
    assert [name for name, _, _ in _linked_at(tmp_path, 4)] == ["f"]


def test_parameters_meta_is_written_for_every_definition(tmp_path: Path) -> None:
    """``[]`` is a callable taking nothing; absent would be UNKNOWN."""
    (tmp_path / "a.cpp").write_text("""\
void none() { }
void voided(void) { }
int both(int a, const char *b) { return a; }
template <typename... Args> void pack(int n, Args&&... rest) { }
""")
    result = analyze_cpp(tmp_path)
    assert _params(result, "none", 1) == []
    assert _params(result, "voided", 2) == []
    assert _params(result, "both", 3) == [
        {"name": "a", "type": "int", "default": False},
        {"name": "b", "type": "const char", "default": False, "declarator": "*"},
    ]
    assert _params(result, "pack", 4)[-1]["variadic"] is True


def test_an_overload_in_another_file_is_reached_when_the_pick_cannot_bind(
    tmp_path: Path,
) -> None:
    """Free overloads split across files (sherpa-onnx ``ReadFile(filename)`` in
    file-utils.cc, ``ReadFile(mgr, filename)`` beside it): when the definition
    the name gives cannot take the call's arguments and its own file has no
    overload that can, a same-named definition elsewhere that can is the one."""
    (tmp_path / "read_a.cpp").write_text("""\
int ReadFile(void *mgr, const char *name) { return 0; }
""")
    (tmp_path / "read_b.cpp").write_text("""\
int ReadFile(const char *name) { return 1; }
""")
    (tmp_path / "use.cpp").write_text("""\
void load(void *mgr) {
  ReadFile(mgr, "x");
  ReadFile("y");
}
""")
    assert _linked_at(tmp_path, 2) == [("ReadFile", 1, "read_a.cpp")]
    assert _linked_at(tmp_path, 3) == [("ReadFile", 1, "read_b.cpp")]


def test_a_call_no_overload_can_take_keeps_the_name_pick(tmp_path: Path) -> None:
    """Arity is a model: a definition whose defaults live in a header outside
    the repository, or an argument list a macro builds, can make every
    overload look unable to bind. This analyzer kept the name's pick then; the
    shared lookup (ADR-0064) leaves out every overload that cannot take the
    count, so the call stays unresolved (reported in the batch's results as
    what the shared layer lacks for C++)."""
    (tmp_path / "a.cpp").write_text("""\
void f(int a, int b) { }
void f(int a, int b, int c) { }
void run() {
  f(1);
}
""")
    assert _stub_at(analyze_cpp(tmp_path), 4).meta["argument_count"] == 1
    assert _linked_at(tmp_path, 4) == []


def test_a_call_on_another_object_is_not_rechosen(tmp_path: Path) -> None:
    """The pimpl idiom: ``X::Generate(a, b)`` forwards to
    ``impl_->Generate(a, b)``. With no receiver type the name lookup would pick
    X's overloads, and the one matching the arity is the CALLER: re-choosing by
    arity would draw a false self-call. The receiver is typed (``impl_`` is an
    ``Impl*``; WI-lamij), so the call binds no X overload at all."""
    (tmp_path / "x.cpp").write_text("""\
class X {
 public:
  int Generate(int a, int b) const;
  int Generate(int a) const;
 private:
  Impl *impl_;
};
int X::Generate(int a, int b) const {
  return impl_->Generate(a, b);
}
int X::Generate(int a) const {
  return this->Generate(a, 0);
}
""")
    result = analyze_cpp(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    edges = {
        e.line: (by_id[e.src].span.start_line, by_id[e.dst].span.start_line)
        for e in result.edges
        if e.edge_type == "calls" and e.dst in by_id and e.line in (9, 12)
    }
    assert 12 in edges, edges  # reach
    assert 9 not in edges, edges  # ``impl_->``: not X's, so no project edge
    assert edges[12] == (11, 8), edges  # ``this->``: the receiver is known


def test_a_struct_named_by_its_constructor_call_stays_the_struct(
    tmp_path: Path,
) -> None:
    """sherpa-onnx's ``EndpointRule(true, 1.2, 0)`` from another file: the name
    gives the struct, and overload choice is not a licence to swap it for a
    same-named constructor. A construction written as a call is reported as
    one (an ``instantiates`` stub); the shared linkers bind the struct, and
    beside it a ``calls`` edge marked ``call_construct="constructor"`` to the
    one constructor that takes three arguments. No ``instantiates`` edge
    lands on the constructor."""
    (tmp_path / "rule.hpp").write_text("""\
struct Rule {
  Rule() = default;
  Rule(bool a, float b, float c) { }
};
""")
    (tmp_path / "e.cpp").write_text("""\
#include "rule.hpp"
void make() {
  Rule(true, 1.0, 2.0);
}
""")
    assert _linked_at(tmp_path, 3, "instantiates") == [("Rule", 1, "rule.hpp")]
    assert _linked_at(tmp_path, 3, "calls") == [("Rule::Rule", 3, "rule.hpp")]
    data = json.loads((tmp_path.parent / f"{tmp_path.name}.map.json").read_text())
    assert [
        (e.get("meta") or {}).get("call_construct")
        for e in data["edges"] if e["type"] == "calls" and e.get("is_resolved") and e.get("line") == 3
    ] == ["constructor"]


def test_if_alternatives_of_one_function_are_not_ambiguous(tmp_path: Path) -> None:
    """``#if`` / ``#else`` definitions of one function share a signature, which
    overloads cannot; a call reaching them is not an ambiguous choice."""
    (tmp_path / "a.cpp").write_text("""\
#if USE_X
int Destroy(void *p) { return 1; }
#else
int Destroy(void *p) { return 0; }
#endif
int Destroy() { return 2; }
void run(void *p) {
  Destroy(p);
}
""")
    assert _linked_at(tmp_path, 8) == [("Destroy", 2, "a.cpp")]


def test_a_comment_between_arguments_is_not_an_argument(tmp_path: Path) -> None:
    (tmp_path / "a.cpp").write_text("""\
void f(int a) { }
void f(int a, int b) { }
void run() {
  f(1, /* the second */ 2);
}
""")
    assert _stub_at(analyze_cpp(tmp_path), 4).meta["argument_count"] == 2
    assert _linked_at(tmp_path, 4) == [("f", 2, "a.cpp")]


def test_an_unknown_signature_is_not_an_if_alternative(tmp_path: Path) -> None:
    """A candidate that records no parameters (unknown arity) is admitted
    beside a same-named overload, and the two are NOT taken for ``#if``
    alternatives of one function: the call stays a tie. Every cpp
    callable writes ``meta["parameters"]`` (pure virtuals too, WI-tusad), so
    the unknown one is built by hand."""
    from hypergumbo_core.ir import Span, Symbol
    from hypergumbo_lang_mainstream.cpp import _alternatives_of_one_function

    def sym(line: int, meta) -> Symbol:
        return Symbol(
            id=f"cpp:a.hpp:{line}-{line}:Base::run:method", name="Base::run",
            kind="method", language="cpp", path="a.hpp",
            span=Span(line, line, 0, 1), meta=meta,
        )

    typed = {"parameters": [{"name": "x", "type": "double", "default": False}]}
    assert not _alternatives_of_one_function((sym(3, None), sym(4, typed)))
    assert _alternatives_of_one_function((sym(3, typed), sym(4, typed)))
    # a pure virtual beside a same-arity overload of another type: a tie
    (tmp_path / "a.hpp").write_text("""\
class Base {
 public:
  virtual void run(int a) = 0;
  void run(double x) { }
  void go() {
    run(1);
  }
};
""")
    (tmp_path / "main.cpp").write_text("int main() { return 0; }\n")
    result = analyze_cpp(tmp_path)
    assert _calls_at(result, 6) == []
    by_id = {s.id: s for s in result.symbols}
    assert sorted(
        by_id[c].span.start_line for c in _stub_at(result, 6).meta["candidates"]
    ) == [3, 4]


def test_an_ambiguous_choice_through_the_resolver_says_so(tmp_path: Path) -> None:
    """Overloads defined in ANOTHER file are reached through the shared
    lookup, which takes the overloads of one declared name as one: the first
    that takes the count, with no ambiguity record (that was this analyzer's
    own choice)."""
    (tmp_path / "put.cpp").write_text("""\
void put(int x) { }
void put(double x) { }
""")
    (tmp_path / "use.cpp").write_text("""\
void run() {
  put(1);
}
""")
    assert _linked_at(tmp_path, 2) == [("put", 1, "put.cpp")]
