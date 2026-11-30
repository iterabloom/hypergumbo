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
