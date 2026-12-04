# SPDX-License-Identifier: AGPL-3.0-or-later
"""A CUDA function defined with C linkage is public API (``is_exported``).

The C++ rule (``test_cpp_c_linkage_exported.py`` in the mainstream package),
read by the same shared check (``c_family.c_family_has_c_linkage``): a host
entry point that a C program or a binding calls is written
``extern "C" void run(..) { .. }`` in a ``.cu`` file. A ``static`` function is
not exported, and a function outside such a block stays unobserved.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_common.cuda import analyze_cuda_files

SOURCE = """\
__global__ void kernel(float *a) { a[0] = 1.0f; }
extern "C" {
void api_run(float *a, int n) { kernel<<<1, n>>>(a); }
static void api_static(float *a) { }
}
extern "C" void api_single(float *a) { }
void plain(float *a) { }
"""


def test_c_linkage_decides_the_flag(tmp_path: Path) -> None:
    (tmp_path / "k.cu").write_text(SOURCE)
    found = {s.name: s for s in analyze_cuda_files(tmp_path).symbols if s.kind == "function"}
    assert len(found) == 5, sorted(found)
    assert found["api_run"].is_exported is True
    assert found["api_single"].is_exported is True
    assert found["api_static"].is_exported is None
    assert found["plain"].is_exported is None
    assert found["kernel"].is_exported is None
