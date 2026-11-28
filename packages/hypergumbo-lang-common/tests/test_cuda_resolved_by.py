# SPDX-License-Identifier: AGPL-3.0-or-later
"""``resolved_by`` on CUDA's call edges (audit 0030, WI-hirol; ADR-0064).

The one site binds a call (and a kernel launch) to the function its name
means from the calling file (``own_file_first``): the file's own definition
is ``same_file``, the one other file that defines the name is ``name``. A
miss is the unresolved stand-in and carries no mark.
"""
from pathlib import Path

from hypergumbo_lang_common.cuda import analyze_cuda_files


def test_each_route_states_its_mark_and_a_miss_is_unmarked(tmp_path: Path) -> None:
    (tmp_path / "lib.cu").write_text("__device__ float far_fn(float x) { return x; }\n")
    (tmp_path / "k.cu").write_text(
        "__device__ float helper(float x) { return far_fn(x); }\n"
        "__global__ void kern(float* a) { a[0] = helper(a[0]); }\n"
        "void host(float* a) { kern<<<1, 1>>>(a); cudaDeviceSynchronize(); }\n"
    )
    result = analyze_cuda_files(tmp_path)
    by_dst = {
        e.dst.split(":")[-2]: e for e in result.edges
        if e.edge_type == "calls"
    }
    assert by_dst["helper"].meta["resolved_by"] == "same_file"
    assert by_dst["kern"].meta["resolved_by"] == "same_file"
    assert by_dst["far_fn"].meta["resolved_by"] == "name"
    unresolved = [e for e in result.edges if e.edge_type == "calls" and not e.is_resolved]
    assert unresolved
    assert all("resolved_by" not in (e.meta or {}) for e in unresolved)
