# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""A C++ class whose head or body holds a macro the grammar cannot expand
is read as the class it is (WI-divus).

tree-sitter-cpp does not preprocess. Three macro shapes broke the parse of
the class around them:

- an export macro between ``class`` and the name (sherpa-onnx ``class
  SHERPA_ONNX_API OfflineRecognizer : public MoveOnly<..> {``): read as a
  function definition, the class and its methods were no symbols and a
  one-line class ``SHERPA_ONNX_API`` was minted;
- a macro after the name (libzmq ``class pipe_t ZMQ_FINAL : public
  object_t {``, ``ZMQ_FINAL`` = ``final``);
- a member-declaring macro call with no ``;`` in a class body (libzmq
  ``ZMQ_NON_COPYABLE_NOR_MOVABLE (trie_t)``): the class after it was read as
  nested in it, so it lost ``zmq::``, and a field ``trie_t::trie_t`` was
  minted.

A damaged file is parsed a second time with those macros blanked (same
bytes: names and spans are read from the file as written) and the parse is
kept when it has strictly less damage.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.cpp import analyze_cpp


def _symbols(root: Path, text: str, rel: str = "a.hpp") -> list:
    root.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text)
    return [s for s in analyze_cpp(root).symbols if s.kind != "file"]


def test_an_export_macro_before_the_name(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, (
        "template <typename D, typename T> class MoveOnly { };\n"
        "class SHERPA_ONNX_API OfflineRecognizer\n"
        "    : public MoveOnly<OfflineRecognizer, int> {\n"
        " public:\n  void Run() { Go(); }\n  void Go() {}\n};\n"
    ))
    names = {(s.kind, s.name) for s in syms}
    assert ("class", "OfflineRecognizer") in names
    assert {("method", "OfflineRecognizer::Run"), ("method", "OfflineRecognizer::Go")} <= names
    assert not any("SHERPA_ONNX_API" in s.name for s in syms)


def test_a_final_macro_after_the_name(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, (
        "namespace zmq {\nclass object_t {};\n"
        "class pipe_t ZMQ_FINAL : public object_t {\n  public:\n    int f() { return 1; }\n};\n}\n"
    ))
    pipe = next(s for s in syms if s.name == "pipe_t")
    assert pipe.kind == "class" and pipe.qualified_name == "zmq::pipe_t"
    assert any(s.name == "pipe_t::f" and s.kind == "method" for s in syms)


def test_a_member_macro_without_semicolon(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, (
        "namespace zmq {\nclass trie_t {\n  public:\n    int add() { return 0; }\n"
        "  private:\n    union {\n        class trie_t *node;\n    } _next;\n\n"
        "    ZMQ_NON_COPYABLE_NOR_MOVABLE (trie_t)\n};\n\n"
        "class trie_with_size_t {\n  public:\n    int g() { return 0; }\n};\n}\n"
    ))
    other = next(s for s in syms if s.name == "trie_with_size_t")
    assert other.qualified_name == "zmq::trie_with_size_t"
    assert not any(s.name == "trie_t::trie_t" for s in syms)
    assert any(s.name == "trie_t::add" for s in syms)


def test_a_macro_headed_definition_and_a_clean_file_are_read_as_before(tmp_path: Path) -> None:
    """Control: a googletest body (``TEST(A, B)`` then ``{``) is a definition
    head, not a member macro; ``final`` written out needs nothing."""
    syms = _symbols(tmp_path, (
        "TEST(Suite, Name)\n{\n  int x = 0;\n}\n"
        "class K final : public B { public: int f() { return 0; } };\n"
        "class Broken { int a\n};\n"
    ), rel="t.cpp")
    assert any(s.kind == "function" and s.name == "TEST" for s in syms)
    assert any(s.name == "K::f" for s in syms)
    assert any(s.kind == "class" and s.name == "K" for s in syms)


def test_a_definition_head_beside_a_member_macro_is_kept(tmp_path: Path) -> None:
    """Control: the file's respelling is kept (its class body's macro line is
    blanked), and the ``TEST(A, B)`` line at file scope is not part of it."""
    syms = _symbols(tmp_path, (
        "class T_t {\n  public:\n    int f() { return 0; }\n"
        "    ZMQ_NON_COPYABLE_NOR_MOVABLE (T_t)\n};\nclass U_t { int g() { return 1; } };\n"
        "TEST(Suite, Name)\n{\n  int x = 0;\n}\n"
    ), rel="t.cpp")
    assert not any(s.name == "T_t::T_t" for s in syms)  # reach: the respelling is kept
    assert any(s.kind == "function" and s.name == "TEST" for s in syms)


def test_of_two_macro_spelled_names_the_first_is_the_macro(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, "class FOO_API BAR_T : public B {\n  public:\n    int f() { return 0; }\n};\n")
    assert any(s.kind == "class" and s.name == "BAR_T" for s in syms)
    assert any(s.name == "BAR_T::f" for s in syms)


def test_a_class_macro_in_an_undamaged_file(tmp_path: Path) -> None:
    """Gecko's ``struct MOZ_STACK_CLASS Closure { .. };`` parses with no
    ERROR, as a function ``Closure`` whose body is the class body: the shape
    itself (a definition with a class type, a bare name and no parameter
    list) asks for the respelling."""
    syms = _symbols(tmp_path, (
        "namespace a {\nstruct MOZ_STACK_CLASS Closure {\n  int mCount;\n  void Add() { mCount++; }\n};\n"
        "template <typename T> class MOZ_RAII AutoT { T mValue; void Reset() {} };\n}\n"
    ), rel="c.cpp")
    by_name = {s.name: s for s in syms}
    assert by_name["Closure"].kind == "struct" and by_name["Closure"].qualified_name == "a::Closure"
    assert by_name["Closure::Add"].kind == "method"
    assert "Closure::mCount" in by_name
    assert by_name["AutoT"].qualified_name == "a::AutoT" and "AutoT::Reset" in by_name
    assert not any(s.kind == "function" for s in syms)


def test_a_class_macro_beside_damage_elsewhere(tmp_path: Path) -> None:
    """The respelling repairs the class head and not the damage elsewhere:
    with no more damage and fewer misread heads it is kept."""
    syms = _symbols(tmp_path, (
        "class MOZ_STACK_CLASS AutoLock {\n  void Unlock() {}\n};\n"
        "class Broken { int a\n};\n"
    ), rel="d.cpp")
    assert any(s.name == "AutoLock::Unlock" and s.kind == "method" for s in syms)


def test_a_final_class_and_a_macro_with_arguments(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, (
        "class Base {};\n"
        "class MOZ_NONHEAP_CLASS Guard final {\n  void Arm() {}\n};\n"
        "class NS_EXPORT Exported final : public Base {\n  void Run() {}\n};\n"
        'class MOZ_CAPABILITY("mutex") Mutex {\n  void Lock() {}\n};\n'
        "class [[nodiscard]] Attr {\n  void A() {}\n};\n"
        "class alignas(8) Aligned {\n  void B() {}\n};\n"
    ), rel="e.cpp")
    names = {(s.kind, s.name) for s in syms}
    for cls, method in (("Guard", "Arm"), ("Exported", "Run"), ("Mutex", "Lock"),
                        ("Attr", "A"), ("Aligned", "B")):
        assert ("class", cls) in names, cls
        assert ("method", f"{cls}::{method}") in names, cls
    assert not any("MOZ_" in s.name or "NS_EXPORT" in s.name for s in syms)


def test_a_class_named_in_capitals_is_not_blanked(tmp_path: Path) -> None:
    """Control: ``struct FOO_T x { .. }`` is not a head; a variable of
    struct type with a body (``struct S { .. } v;``) and a forward
    declaration with a macro stay as written."""
    syms = _symbols(tmp_path, (
        "struct MOZ_STACK_CLASS Fwd;\nstruct S { int m; } value;\nstruct ABC_T { void f() {} };\n"
    ), rel="f.cpp")
    names = {s.name for s in syms}
    assert {"S", "ABC_T", "ABC_T::f"} <= names


def test_a_lower_case_class_macro_read_from_the_misread(tmp_path: Path) -> None:
    """No capitals to say which name is the macro: the parse's misread (a
    bodiless class named by the first name) says it is the first."""
    syms = _symbols(tmp_path, "struct cl_stack Closure {\n  void f() {}\n};\n", rel="g.cpp")
    assert any(s.kind == "struct" and s.name == "Closure" for s in syms)
    assert any(s.name == "Closure::f" and s.kind == "method" for s in syms)


def test_a_brace_initialized_variable_of_a_struct_type_is_not_a_head(tmp_path: Path) -> None:
    """``struct timeval tv{0, 0};`` and ``struct ABC_T x {};`` have two names
    before a brace and are declarations, read right: nothing is blanked,
    even in a file whose other class head is respelled."""
    syms = _symbols(tmp_path, (
        "struct MOZ_STACK_CLASS Closure {\n  void f() {}\n};\n"
        "struct ABC_T x {};\nvoid g() { struct timeval tv{0, 0}; }\n"
    ), rel="h.cpp")
    names = {s.name for s in syms}
    assert "Closure::f" in names
    assert not {"x", "tv"} & names


def test_heads_are_respelled_one_by_one_when_all_at_once_reads_worse(tmp_path: Path) -> None:
    """The whole respelling also blanks ``FOO_METHOD(x)`` (a member macro
    line, here the head of a member whose body is on the next line) and
    reads worse; the class head alone reads better and is kept."""
    syms = _symbols(tmp_path, (
        "struct MOZ_STACK_CLASS Closure {\n  void f() {}\n};\n"
        "class Holder {\n  FOO_METHOD(x)\n  { return 1; }\n};\n"
    ), rel="i.cpp")
    assert any(s.name == "Closure::f" and s.kind == "method" for s in syms)


def test_a_lower_case_name_with_arguments_is_left_alone(tmp_path: Path) -> None:
    """Which of ``cap("m")`` and ``Lock`` is the macro is not known without
    capitals: the head is left as written."""
    syms = _symbols(tmp_path, 'class cap("m") Lock {\n  void f() {}\n};\n', rel="j.cpp")
    assert not any(s.kind == "class" and s.name == "Lock" for s in syms)


def test_a_final_template_class_read_as_a_damaged_declaration(tmp_path: Path) -> None:
    """Gecko's RootedDictionary.h: ``class MOZ_RAII R final : public T, ..``
    under a template reads as a variable ``R`` whose base list is an ERROR."""
    syms = _symbols(tmp_path, (
        "template <typename T>\nclass MOZ_RAII RootedDictionary final : public T,\n"
        "    private JS::CustomAutoRooter {\n public:\n  void trace(JSTracer* trc) {}\n};\n"
    ), rel="k.hpp")
    assert any(s.kind == "class" and s.name == "RootedDictionary" for s in syms)
    assert any(s.name == "RootedDictionary::trace" for s in syms)
