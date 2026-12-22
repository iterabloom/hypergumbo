# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""An attribute macro in capitals beside a declarator is not read as the
declared name, and a default member initializer declares no member.

tree-sitter-cpp does not preprocess. ``void Lock() LOCK_ACQUIRE() {`` parses
as a function named ``LOCK_ACQUIRE``; ``T* OWNING_REF mPtr;`` as a field named
``OWNING_REF``; ``int mValue GUARDED_BY(mLock) = 0;`` as a method named
``GUARDED_BY``. The macros are blanked byte for byte where the parse reads
better without them.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
import tree_sitter
import tree_sitter_cpp

from hypergumbo_lang_mainstream import cpp
from hypergumbo_lang_mainstream.cpp import (
    _CPP_PARAMETERS_REACH,
    _cpp_parameters_owner,
    analyze_cpp,
    cpp_attribute_macro_spans,
)

_PARSER = tree_sitter.Parser(tree_sitter.Language(tree_sitter_cpp.language()))

HEADER = """\
namespace widget {
class Latch {
 public:
  void Lock() LOCK_ACQUIRE() { Inner()->Lock(); }
  void Unlock() LOCK_RELEASE() { Inner()->Unlock(); }
  [[nodiscard]] bool TryLock() LOCK_TRY_ACQUIRE(true) { return Inner()->TryLock(); }
  void AssertOwned() LOCK_ASSERT(this) {}
  virtual bool Connect(Listener* aListener) LOCK_EXCLUDES(SendLock()) = 0;
  void FORCE_INLINE Spin() {}
  void MUST_RETURN_IF_ARG Throw(int aRv) {}
  T* OWNING_REF mRawPtr = nullptr;
  Peer* NON_OWNING_REF mPeer;
  Mutex mMutex NOT_ANNOTATED;
  int mStatus GUARDED_BY(*mMutex) = STATUS_OK;
  unsigned mNextId GUARDED_BY(SendLock()) = 0;
  static const int MAX_COUNT = 4;
  IMPLICIT_CTOR Latch(std::nullptr_t) : mRawPtr(nullptr) {}
  IMPLICIT_CTOR ~Latch() {}
  IMPLICIT_CTOR operator bool() const { return true; }
  [[nodiscard]] CAN_RUN_SCRIPT static bool Probe(int aValue) { return true; }
  CAN_RUN_SCRIPT void Poke();
  void AssertBoth(Latch& aOther)
      LOCK_REQUIRES(*this) LOCK_ASSERT(aOther) {}
  inline void MUST_RETURN_IF_ARG
  ThrowLater(int aRv) {}
  Peer* const NON_OWNING_REF mOwner;
  int Count() { if (mPeer) HARD_CRASH("no peer"); return MAX_COUNT; }
};
void Resolve()
    LOCK_REQUIRES(mMutex) {
  Work();
}
inline int CLAMP_MIN(int aA, int aB) { return aA; }
}  // namespace widget
"""


def _symbols(tmp_path: Path, text: str) -> dict[str, str]:
    (tmp_path / "latch.hpp").write_text(text, encoding="utf-8")
    result = analyze_cpp(tmp_path)
    return {s.qualified_name or s.name: s.kind for s in result.symbols}


def test_no_member_is_named_after_an_attribute_macro(tmp_path: Path) -> None:
    symbols = _symbols(tmp_path, HEADER)
    assert {name for name in symbols if name.rsplit("::", 1)[-1].isupper()} == {
        "widget::Latch::MAX_COUNT", "widget::CLAMP_MIN",
    }
    assert {
        f"widget::Latch::{name}" for name in (
            "Lock", "Unlock", "TryLock", "AssertOwned", "Connect", "Spin", "Throw",
            "mRawPtr", "mPeer", "mMutex", "mStatus", "mNextId", "Count",
            "AssertBoth", "ThrowLater", "mOwner", "Latch", "~Latch", "operatorbool",
            "Probe",
        )
    } | {"widget::Resolve"} <= set(symbols)


def test_a_macro_called_in_a_statement_is_not_blanked() -> None:
    source = b"int f() { if (x) HARD_CRASH(\"no\"); return STATUS_OK; }\n"
    assert cpp_attribute_macro_spans(source) == []


def test_a_typedef_and_a_constant_are_not_blanked() -> None:
    assert cpp_attribute_macro_spans(b"typedef unsigned long ULONG_T;\n") == []
    assert cpp_attribute_macro_spans(b"static const int MAX_COUNT = 4;\n") == []
    assert cpp_attribute_macro_spans(b"const ULONG_PTR handle = 0;\n") == []
    assert cpp_attribute_macro_spans(b"static const Magic END_OF_LIST = GENERIC_MAGIC;\n") == []


def test_operator_parameters_are_a_parameter_list() -> None:
    source = b"bool operator==(const A& aOther) const LOCK_ASSERT(this);\n"
    assert cpp_attribute_macro_spans(source) == [(source.index(b"LOCK"), source.index(b";"))]


def test_an_unmatched_parenthesis_is_no_parameter_list() -> None:
    source = b") LOCK_ASSERT(this);\n"
    assert cpp_attribute_macro_spans(source) == []


def test_a_blanking_that_reads_worse_is_not_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """All at once reads worse (one span would blank a ``{``), so each span is
    tried on its own and only the one that reads better is kept."""
    source = b"class A {\n  T* OWNING_REF mPtr;\n};\n"
    good = (source.index(b"OWNING_REF"), source.index(b"OWNING_REF") + len(b"OWNING_REF"))
    bad = (source.index(b"{"), source.index(b"{") + 1)
    monkeypatch.setattr(cpp, "cpp_attribute_macro_spans", lambda _source: [bad, good])
    text, _tree = cpp._cpp_blank_attribute_macros(_PARSER, _PARSER.parse(source), source)
    assert text == source.replace(b"OWNING_REF", b" " * len(b"OWNING_REF"))


def test_a_file_with_no_attribute_macro_parses_as_written() -> None:
    source = b"int f() { return 0; }\n"
    tree = _PARSER.parse(source)
    assert cpp._cpp_blank_attribute_macros(_PARSER, tree, source) == (source, tree)


def test_a_default_member_initializer_declares_no_member(tmp_path: Path) -> None:
    symbols = _symbols(tmp_path, (
        "class A {\n  int mStatus = STATUS_OK;\n  int mOther = other;\n"
        "  static constexpr int kNone = INT_LIMIT;\n  int a, b;\n};\n"
    ))
    assert sorted(name for name, kind in symbols.items() if kind == "field") == [
        "A::a", "A::b", "A::kNone", "A::mOther", "A::mStatus",
    ]


def test_a_macro_that_is_the_type_is_not_blanked() -> None:
    """``NS_IMETHOD Run()`` names no class of the file: the macro is the type."""
    source = b"class Task {\n  NS_IMETHOD Run() override;\n  NS_IMETHOD_(bool) IsIdle();\n};\n"
    assert cpp_attribute_macro_spans(source) == []


def test_a_class_head_with_several_macros_is_read(tmp_path: Path) -> None:
    symbols = _symbols(tmp_path, (
        "template <typename T>\n"
        "class SCOPED_ONLY SMARTPTR_LIKE Holder\n    : public Base<T> {\n"
        " public:\n  int Get() { return 0; }\n};\n"
        "class STATIC_ONLY LOCK_CAPABILITY(\"mutex\")\n    Gate {\n"
        " public:\n  void Open() {}\n};\n"
    ))
    assert {"Holder", "Holder::Get", "Gate", "Gate::Open"} <= set(symbols)


def test_a_repaired_class_body_loses_its_macro_lines(tmp_path: Path) -> None:
    """Read as a class, the body's ``FORWARD(..)`` lines (no ``;``) are blanked
    with the head: unblanked they would damage the class just repaired."""
    forwards = "".join(f"  FORWARD({n}, {t})\n" for n, t in (
        ("Bool", "bool"), ("Int", "int"), ("Long", "long"), ("ULong", "unsigned long"),
    ))
    symbols = _symbols(tmp_path, (
        "namespace pipe {\n"
        "class STACK_ONLY Writer final {\n public:\n"
        "  explicit Writer(int aSize) : mSize(aSize) {}\n"
        "#define FORWARD(name, type) \\\n  bool Write##name(const type& r) { return true; }\n"
        + forwards + "#undef FORWARD\n  int Size() const { return mSize; }\n"
        " private:\n  int mSize;\n};\n}  // namespace pipe\n"
        # The whole respelling would also blank this member's head and read
        # worse, so the head is tried on its own, with its body's lines.
        "class Holder {\n  FOO_METHOD(x)\n  { return 1; }\n};\n"
    ))
    assert {"pipe::Writer", "pipe::Writer::Writer", "pipe::Writer::Size", "pipe::Writer::mSize"} <= set(symbols)


def test_a_long_error_table_is_scanned_in_linear_time() -> None:
    """From each ``)`` of ``ERROR_ENTRY(..)`` lines the after-parameters shape
    took in every line after it (8,000 lines: 79 s). The repeat is bounded:
    nine macros at most, and the lines cost about the same each."""
    def seconds(lines: int) -> float:
        source = ("struct Broken {\n" + "".join(
            f'ERROR_ENTRY(NS_ERROR_{i}, 0x{i:08x}, "message {i}")\n' for i in range(lines)
        ) + "int x = ;\n").encode()
        began = time.perf_counter()
        assert cpp_attribute_macro_spans(source) == []
        return time.perf_counter() - began

    assert seconds(8000) < 5.0


def test_nine_macros_after_a_parameter_list_are_found_and_ten_are_not() -> None:
    def spans(count: int) -> int:
        macros = " ".join(f"LOCK_{chr(65 + i)}(m)" for i in range(count))
        return len(cpp_attribute_macro_spans(f"void Lock() {macros} {{}}\n".encode()))

    assert spans(9) == 1
    assert spans(10) == 0


def test_a_parameter_list_is_looked_for_within_reach() -> None:
    """An unmatched ``)`` sends the search for its ``(`` no further back than
    ``_CPP_PARAMETERS_REACH`` bytes: past it, no parameter list."""
    near = b"void Lock(int a" + b" " * 100 + b") LOCK_A(m) {}\n"
    far = b"void Lock(int a" + b" " * (_CPP_PARAMETERS_REACH + 10) + b") LOCK_A(m) {}\n"
    assert _cpp_parameters_owner(near, near.index(b")"))
    assert not _cpp_parameters_owner(far, far.index(b")"))
