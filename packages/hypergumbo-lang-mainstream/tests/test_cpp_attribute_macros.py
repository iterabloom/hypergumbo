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

from pathlib import Path

import pytest
import tree_sitter
import tree_sitter_cpp

from hypergumbo_lang_mainstream import cpp
from hypergumbo_lang_mainstream.cpp import analyze_cpp, cpp_attribute_macro_spans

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
            "AssertBoth", "ThrowLater", "mOwner",
        )
    } | {"widget::Resolve"} <= set(symbols)


def test_a_macro_called_in_a_statement_is_not_blanked() -> None:
    source = b"int f() { if (x) HARD_CRASH(\"no\"); return STATUS_OK; }\n"
    assert cpp_attribute_macro_spans(source) == []


def test_a_typedef_and_a_constant_are_not_blanked() -> None:
    assert cpp_attribute_macro_spans(b"typedef unsigned long ULONG_T;\n") == []
    assert cpp_attribute_macro_spans(b"static const int MAX_COUNT = 4;\n") == []
    assert cpp_attribute_macro_spans(b"const ULONG_PTR handle = 0;\n") == []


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
