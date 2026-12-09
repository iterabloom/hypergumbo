# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/cuda.py
"""cuda: a destructor or operator member carries no ``runs_with_type`` fact.

The C++ analyzer writes ``meta["runs_with_type"]`` on a ``method`` C++ runs by
itself (a destructor, an operator, a conversion function), for the dead-code
hop from a constructed type to the members it ``contains``. The CUDA analyzer
has its own extraction: every definition is a ``function`` (the ADR-0027
fold), and it emits no class or struct symbol, so there is neither a method
to hold the fact nor an owner type for the hop to start from. These tests pin
that the CUDA analyzer writes no such fact, so that a change which gives it
methods and classes has to decide the fact for them.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_common.cuda import analyze_cuda_files

_CU = """\
struct V {
  __device__ V() {}
  __device__ ~V() {}
  __host__ __device__ V operator+(const V& o) const { return o; }
  __device__ void f() {}
};
V::~V() {}
bool V::operator==(const V&) const { return true; }
"""


def test_cuda_members_are_functions_without_the_fact(tmp_path: Path) -> None:
    (tmp_path / "a.cu").write_text(_CU)
    result = analyze_cuda_files(tmp_path)
    by_line = {s.span.start_line: s for s in result.symbols}
    # reach: the destructor and the operators are emitted, in and out of class
    assert {by_line[n].name for n in (3, 4, 7, 8)} == {
        "~V", "operator+", "V::~V", "V::operator==",
    }
    assert {s.kind for s in result.symbols} == {"function"}
    assert [s.name for s in result.symbols if "runs_with_type" in (s.meta or {})] == []
