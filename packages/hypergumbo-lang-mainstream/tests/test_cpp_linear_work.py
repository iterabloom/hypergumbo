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

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_lang_mainstream import cpp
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
