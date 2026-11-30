# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/cuda.py
"""The return type is not part of a CUDA function's name (WI-saliz, decision C7).

With a macro the grammar cannot expand before ``inline`` (pytorch Math.cuh,
``C10_HOST_DEVICE inline std::tuple<const T*, size_t> coef_B()``), the
macro is read as the type and the return type joins the declarator as a
qualifier with a MISSING ``::``: the function was named ``std::tuple<const
T*, size_t> coef_B`` (pytorch: 23 such names). The name is what follows the
missing ``::``. Overloads that differ only by their return type (two
``enable_if_t`` alternatives of ``coef_A``) then share a name and hash alike;
the occurrence split tells them apart (owner, 2026-11-29).
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_common.cuda import analyze_cuda_files

_CUH = """\
template <typename T>
C10_HOST_DEVICE inline typename std::enable_if_t<std::is_same_v<double, T>, int>
    coef_A() { return 1; }
template <typename T>
C10_HOST_DEVICE inline typename std::enable_if_t<std::is_same_v<float, T>, int>
    coef_A() { return 2; }
template <typename T>
C10_HOST_DEVICE inline std::tuple<const T*, size_t> coef_B() { return {}; }
template <typename T>
C10_HOST_DEVICE inline int coef_C() { return 3; }
struct K { __device__ int run(); };
__device__ int K::run() { return 0; }
"""


def test_the_return_type_leaves_the_name(tmp_path: Path) -> None:
    (tmp_path / "m.cuh").write_text(_CUH)
    names = sorted((s.span.start_line, s.name) for s in analyze_cuda_files(tmp_path).symbols)
    assert names == [
        (2, "coef_A"), (5, "coef_A"), (8, "coef_B"), (10, "coef_C"), (12, "K::run"),
    ]
