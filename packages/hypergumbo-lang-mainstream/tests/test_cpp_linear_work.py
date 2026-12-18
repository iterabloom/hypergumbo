# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp_for_condition.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp_templates.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp_receivers.py
"""The C++ analyzer's work grows with a file, not with a power of it.

One odd file must not hold up a run over a whole tree. Each test takes a shape
whose cost is easily made to multiply (a ruler of ``&``, a long method chain,
type aliases built on each other, one function name in every file) and, where
the code offers something to count, counts it, so a busy machine cannot fail
the test. A shape that would otherwise never finish is its own test: it ends."""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.analyze import c_family
from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.member_names import mask_type_arguments
from hypergumbo_lang_mainstream import cpp, cpp_receivers, cpp_templates
from hypergumbo_lang_mainstream.cpp import analyze_cpp
from hypergumbo_lang_mainstream.cpp_for_condition import _SIGN


def _calls(result: AnalysisResult, caller: str) -> set[str]:
    """The names of the members the calls of ``caller`` are bound to."""
    names = {s.id: s.name for s in result.symbols}
    return {
        names[e.dst] for e in result.edges
        if e.edge_type == "calls" and e.dst in names and names.get(e.src) == caller
    }


def test_a_ruler_of_ampersands_is_read_once() -> None:
    """2 ** 5000 ways to split it, were ``&&`` and ``&`` both tried at each."""
    pattern = cpp._CPP_ATTRIBUTE_AFTER_PARAMETERS
    assert pattern.search(b"// (see below)" + b"&" * 5000 + b"\n") is None
    assert pattern.search(b"f(a)" + b" &&" * 5000 + b"\n") is None


def test_the_ref_qualifiers_before_an_attribute_macro_are_read() -> None:
    for qualifiers in (b"&", b"&&", b" const &", b" const && noexcept"):
        source = b"void f()" + qualifiers + b" MY_ATTR(a) {"
        found = cpp._CPP_ATTRIBUTE_AFTER_PARAMETERS.search(source)
        assert found is not None and found.group(2) == b"MY_ATTR(a)"


def test_a_run_of_marks_in_a_for_condition_is_entered_once() -> None:
    assert _SIGN.search(b"for (;" + b"*&" * 50_000) is None
    assert _SIGN.search(b"for (; T **p = q; )") is not None
    assert _SIGN.search(b"for (; T<a>&& p = q; )") is not None


def test_a_method_chain_is_not_read_again_at_each_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The text of a link's receiver is the chain before it: nothing masks
    the type arguments of that text to ask whether the link is a cast."""
    links = 60
    (tmp_path / "a.cpp").write_text(
        "struct B { template <class T> B& Add(int); B& Put(int) { return *this; } };\n"
        "void g(B b) { b" + "".join(f".Put({i}).Add<T{i}>({i})" for i in range(links)) + "; }\n")
    read: list[int] = []

    def masked(text: str) -> str:
        read.append(len(text))
        return mask_type_arguments(text)

    monkeypatch.setattr(cpp_templates, "mask_type_arguments", masked)
    monkeypatch.setattr(cpp_receivers, "mask_type_arguments", masked)
    result = analyze_cpp(tmp_path)
    assert "B::Put" in _calls(result, "g")
    assert max(read, default=0) < 100


def test_aliases_that_name_each_other_are_each_read_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Forty aliases, each of a template's instance with every earlier one,
    have 2 ** 38 paths through them."""
    count = 40
    aliases = "".join(
        f"  using A{i} = P<{', '.join(f'A{j}' for j in range(i))}>;\n" for i in range(count))
    (tmp_path / "a.cpp").write_text(
        "template <class... A> struct P { void Go() {} };\n"
        f"void g() {{\n{aliases}  A3 x; x.Go(); A{count - 1} y; y.Go();\n}}\n"
        f"template <class T> void h(T t) {{\n{aliases}  A{count - 1}::Go(); P<T, A3>::Go();\n}}\n")
    read: list[str] = []
    spelled_out = cpp_templates.CppTemplates._spelled_out

    def counted(self, written, place, depth):  # type: ignore[no-untyped-def]
        read.append(written.name)
        return spelled_out(self, written, place, depth)

    monkeypatch.setattr(cpp_templates.CppTemplates, "_spelled_out", counted)
    assert _calls(analyze_cpp(tmp_path), "g") == {"P::Go"}
    assert len(read) < 4 * count ** 2


def test_an_alias_names_what_is_declared_before_it(tmp_path: Path) -> None:
    (tmp_path / "a.cpp").write_text("""\
template <class T> struct Handle { T* operator->(); void Own() {} };
struct Shape { void Draw() {} };
void g() {
  using R = Shape;
  {
    using R = Handle<R>;
    R held; held->Draw(); held.Own();
  }
}
""")
    assert _calls(analyze_cpp(tmp_path), "g") == {"Shape::Draw", "Handle::Own"}


def test_one_function_name_in_every_file_is_read_once_per_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    files, calls = 12, 10
    (tmp_path / "all.h").write_text(
        "struct R { void Run() {} };\n" + "".join(f"R* Make(int a{i}, T{i} t);\n" for i in range(50)))
    for i in range(files):
        (tmp_path / f"f{i}.cpp").write_text(
            f'#include "all.h"\nstruct R{i} {{ void Run{i}() {{}} }};\n'
            f"static R{i}* Create() {{ return 0; }}\n"
            f"void g{i}() {{ {f'Create()->Run{i}(); Make(1, 2)->Run();' * calls} }}\n")
    asked: list[int] = []
    takes = cpp_templates.FunctionRecord.takes

    def counted(self: cpp_templates.FunctionRecord, arguments: int) -> bool:
        asked.append(arguments)
        return takes(self, arguments)

    monkeypatch.setattr(cpp_templates.FunctionRecord, "takes", counted)
    result = analyze_cpp(tmp_path)
    for i in range(files):
        assert _calls(result, f"g{i}") == {"Create", f"R{i}::Run{i}", "R::Run"}
    assert len(asked) == files + 50


def test_members_nested_deeper_than_the_stack_are_read(tmp_path: Path) -> None:
    (tmp_path / "a.cpp").write_text(
        "struct S { " + "template <class T> " * 1500 + "void Deep(); void Near(); };\n")
    (made,) = [s for s in analyze_cpp(tmp_path).symbols if s.name == "S"]
    assert (made.meta or {})["declared_members"] == ["Deep", "Near"]


def test_the_nodes_around_a_call_are_found_by_one_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No question about a call climbs from it: in a chain of 200 the last
    call is 200 nodes deep, and each ``parent`` is a walk of that depth."""
    links = 200
    (tmp_path / "a.cpp").write_text(
        "struct S { int f(); S& next(); };\nvoid g(S s) {\n  out"
        + " << s.f() << h(s)" * links + ";\n  "
        + "".join(f"if (s.f() == {i}) h({i}); else " for i in range(links)) + "s.f();\n}\n")
    climbs: list[str] = []
    around = c_family.c_family_around

    def watched(node, ancestors=None):  # type: ignore[no-untyped-def]
        if ancestors is None and node.type == "call_expression":
            climbs.append(node.type)
        return around(node, ancestors)

    for module in (c_family, cpp, cpp_templates):
        monkeypatch.setattr(module, "c_family_around", watched)
    analyze_cpp(tmp_path)
    assert climbs == []


def test_an_if_block_is_read_once_for_its_auto_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    count = 30
    (tmp_path / "a.cpp").write_text(
        "struct R { void Run() {} };\nR* Make() { return 0; }\nvoid g() {\n#if X\n"
        + "".join(f"  auto r{i} = Make(); auto q{i} = [r{i}, t = Make()] {{ t->Run(); }};\n" for i in range(count))
        + "  auto twice = Make(); auto twice = 1;\n#endif\n"
        + "".join(f"  r{i}->Run();\n" for i in range(count)) + "  twice->Run();\n}\n")
    read: list[int] = []
    values = cpp_receivers._auto_values

    def counted(declaration, source):  # type: ignore[no-untyped-def]
        read.append(declaration.id)
        return values(declaration, source)

    monkeypatch.setattr(cpp_receivers, "_auto_values", counted)
    result = analyze_cpp(tmp_path)
    assert _calls(result, "g") == {"R::Run"}
    assert len(read) == len(set(read)) == count + 1


def test_a_member_of_many_stars_is_read(tmp_path: Path) -> None:
    (tmp_path / "a.cpp").write_text(
        "struct S { int " + "*" * 3000 + "deep; int " + "*" * 3000 + "f(); };\n")
    names = {s.name for s in analyze_cpp(tmp_path).symbols}
    assert "S::deep" in names
