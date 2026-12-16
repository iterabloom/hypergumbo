# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for CUDA analyzer using tree-sitter-cuda.

Tests verify that the analyzer correctly extracts:
- Kernel functions (__global__)
- Device functions (__device__)
- Host/device functions (__host__ __device__)
- Kernel launches (<<<grid, block>>>)
- CUDA API calls

WI-vibaz: CUDA functions fold to canonical kind="function" with
``meta["cuda_execution_space"]`` = "global" / "device" / "host_device"
/ "host". Helpers below filter by that meta key.
"""

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.ir import PASS_VERSION
from hypergumbo_core import __version__
from hypergumbo_lang_common.cuda import (
    PASS_ID,
    analyze_cuda_files,
    find_cuda_files,
)


def _by_exec_space(symbols, space: str):
    """Return CUDA symbols whose meta["cuda_execution_space"] matches."""
    return [
        s for s in symbols
        if s.kind == "function" and s.meta and s.meta.get("cuda_execution_space") == space
    ]

def test_pass_metadata():
    """Verify pass ID and version are set correctly."""
    assert PASS_ID == "cuda"
    assert PASS_VERSION == __version__

def test_analyze_kernel_function(tmp_path):
    """Test detection of __global__ kernel function."""
    cuda_file = tmp_path / "kernel.cu"
    cuda_file.write_text("""
__global__ void vectorAdd(float* A, float* B, float* C, int N) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i < N) {
        C[i] = A[i] + B[i];
    }
}
""")
    result = analyze_cuda_files(tmp_path)

    assert not result.skipped
    kernels = _by_exec_space(result.symbols, "global")
    assert len(kernels) >= 1
    assert kernels[0].name == "vectorAdd"
    assert kernels[0].language == "cuda"

def test_analyze_device_function(tmp_path):
    """Test detection of __device__ function."""
    cuda_file = tmp_path / "device.cu"
    cuda_file.write_text("""
__device__ float square(float x) {
    return x * x;
}
""")
    result = analyze_cuda_files(tmp_path)

    device_funcs = _by_exec_space(result.symbols, "device")
    assert len(device_funcs) >= 1
    assert device_funcs[0].name == "square"

def test_analyze_host_device_function(tmp_path):
    """Test detection of __host__ __device__ function."""
    cuda_file = tmp_path / "hostdevice.cu"
    cuda_file.write_text("""
__host__ __device__ float add(float a, float b) {
    return a + b;
}
""")
    result = analyze_cuda_files(tmp_path)

    funcs = _by_exec_space(result.symbols, "host_device")
    assert len(funcs) >= 1
    assert funcs[0].name == "add"

def test_analyze_kernel_launch(tmp_path):
    """Test detection of kernel launch <<<grid, block>>>."""
    cuda_file = tmp_path / "launch.cu"
    cuda_file.write_text("""
__global__ void myKernel(int* data) {
    data[threadIdx.x] = threadIdx.x;
}

int main() {
    dim3 grid(16);
    dim3 block(256);
    myKernel<<<grid, block>>>(d_data);
    return 0;
}
""")
    result = analyze_cuda_files(tmp_path)

    # Should have kernel and main function
    kernels = _by_exec_space(result.symbols, "global")
    assert len(kernels) >= 1
    assert kernels[0].name == "myKernel"

    # Should have kernel_launch edge
    launch_edges = [e for e in result.edges if e.edge_type == "calls" and (e.meta or {}).get("mechanism") == "kernel_launch"]
    assert len(launch_edges) >= 1

def test_analyze_cuda_api_call(tmp_path):
    """Test detection of CUDA API calls."""
    cuda_file = tmp_path / "api.cu"
    cuda_file.write_text("""
int main() {
    float* d_data;
    cudaMalloc(&d_data, size);
    cudaMemcpy(d_data, h_data, size, cudaMemcpyHostToDevice);
    cudaFree(d_data);
    return 0;
}
""")
    result = analyze_cuda_files(tmp_path)

    # Should detect cuda API calls as edges
    api_edges = [e for e in result.edges if e.edge_type == "calls" and "cuda" in e.dst.lower()]
    # We don't necessarily create symbols for cuda API, just call edges
    assert len(result.symbols) >= 1  # At least main function

def test_find_cuda_files(tmp_path):
    """Test that CUDA files are discovered correctly."""
    (tmp_path / "kernel.cu").write_text("__global__ void k() {}")
    (tmp_path / "utils.cuh").write_text("__device__ void u();")
    (tmp_path / "not_cuda.cpp").write_text("int main() {}")
    (tmp_path / "subdir").mkdir()
    (tmp_path / "subdir" / "more.cu").write_text("__global__ void m() {}")

    files = list(find_cuda_files(tmp_path))
    # Should find .cu and .cuh files
    assert len(files) >= 3

def test_analyze_empty_directory(tmp_path):
    """Test analysis of directory with no CUDA files."""
    result = analyze_cuda_files(tmp_path)

    assert not result.skipped
    assert len(result.symbols) == 0
    assert len(result.edges) == 0

def test_analysis_run_metadata(tmp_path):
    """Test that AnalysisRun metadata is correctly set."""
    cuda_file = tmp_path / "test.cu"
    cuda_file.write_text("__global__ void test() {}")

    result = analyze_cuda_files(tmp_path)

    assert result.run is not None
    assert result.run.pass_id == PASS_ID
    assert result.run.version == PASS_VERSION
    assert result.run.files_analyzed >= 1
    assert result.run.duration_ms >= 0

def test_syntax_error_handling(tmp_path):
    """Test that syntax errors don't crash the analyzer."""
    cuda_file = tmp_path / "broken.cu"
    cuda_file.write_text("__global__ broken syntax {{{")

    # Should not raise an exception
    result = analyze_cuda_files(tmp_path)

    # Result should still be valid
    assert isinstance(result, AnalysisResult)

def test_span_information(tmp_path):
    """Test that span information is correct."""
    cuda_file = tmp_path / "span.cu"
    cuda_file.write_text("""__global__ void testKernel() {
    // kernel body
}
""")
    result = analyze_cuda_files(tmp_path)

    kernels = _by_exec_space(result.symbols, "global")
    assert len(kernels) >= 1

    # Check span
    assert kernels[0].span.start_line >= 1
    assert kernels[0].span.end_line >= kernels[0].span.start_line

def test_tree_sitter_not_available():
    """Test graceful degradation when tree-sitter is not available."""
    from hypergumbo_lang_common.cuda import is_cuda_tree_sitter_available

    # The function should return a boolean
    result = is_cuda_tree_sitter_available()
    assert isinstance(result, bool)

def test_multiple_cuda_files(tmp_path):
    """Test analysis across multiple CUDA files."""
    (tmp_path / "kernels.cu").write_text("""
__global__ void kernel1() {}
__global__ void kernel2() {}
""")
    (tmp_path / "utils.cu").write_text("""
__device__ float helper() { return 1.0f; }
""")

    result = analyze_cuda_files(tmp_path)

    assert len(result.symbols) >= 3
    exec_spaces = {
        s.meta.get("cuda_execution_space") for s in result.symbols
        if s.meta and s.meta.get("cuda_execution_space") is not None
    }
    assert "global" in exec_spaces
    assert "device" in exec_spaces

def test_shared_memory_detection(tmp_path):
    """Test detection of __shared__ memory declarations."""
    cuda_file = tmp_path / "shared.cu"
    cuda_file.write_text("""
__global__ void sharedMem() {
    __shared__ float cache[256];
    cache[threadIdx.x] = 0.0f;
}
""")
    result = analyze_cuda_files(tmp_path)

    kernels = _by_exec_space(result.symbols, "global")
    assert len(kernels) >= 1
    # Shared memory usage could be tracked in meta

class TestCudaSignatureExtraction:
    """Tests for CUDA function signature extraction."""

    def test_kernel_signature(self, tmp_path):
        """Extract signature from kernel function."""
        cuda_file = tmp_path / "kernel.cu"
        cuda_file.write_text("""
__global__ void addKernel(int *a, int *b, int *c) {
    int i = threadIdx.x;
    c[i] = a[i] + b[i];
}
""")
        result = analyze_cuda_files(tmp_path)
        kernels = [s for s in _by_exec_space(result.symbols, "global") if s.name == "addKernel"]
        assert len(kernels) == 1
        assert kernels[0].signature is not None
        assert "int *a" in kernels[0].signature or "int * a" in kernels[0].signature

    def test_device_function_signature(self, tmp_path):
        """Extract signature from device function."""
        cuda_file = tmp_path / "device.cu"
        cuda_file.write_text("""
__device__ float square(float x) {
    return x * x;
}
""")
        result = analyze_cuda_files(tmp_path)
        funcs = [s for s in _by_exec_space(result.symbols, "device") if s.name == "square"]
        assert len(funcs) == 1
        assert funcs[0].signature is not None
        assert "float x" in funcs[0].signature
        assert "float" in funcs[0].signature  # Return type

    def test_function_no_params(self, tmp_path):
        """Extract signature from function with no params."""
        cuda_file = tmp_path / "empty.cu"
        cuda_file.write_text("""
__global__ void emptyKernel() {
}
""")
        result = analyze_cuda_files(tmp_path)
        kernels = [s for s in _by_exec_space(result.symbols, "global") if s.name == "emptyKernel"]
        assert len(kernels) == 1
        assert kernels[0].signature == "()"


class TestCudaCyclomaticComplexity:
    """INV-loguk slice C: callable cuda symbols carry non-null CC + LOC.
    Real-grammar verification (C-family if/for/while/do/case/ternary + &&/||)."""

    def test_branchy_callables_have_expected_cc(self, tmp_path) -> None:
        from hypergumbo_lang_common.cuda import analyze_cuda_files
        (tmp_path / 'k.cu').write_text('__global__ void kernel(int* data, int n) {\n    int idx = threadIdx.x;\n    if (idx < n && data[idx] > 0) {\n        for (int i = 0; i < n; i++) { data[i] += 1; }\n    } else if (idx == 0) { data[0] = 0; }\n    else { data[idx] = -1; }\n    int j = 0;\n    while (j < n || idx == 1) { j++; }\n    do { j--; } while (j > 0);\n    switch (idx) {\n        case 0: data[0] = 1; break;\n        case 1: data[1] = 2; break;\n        default: data[2] = 3;\n    }\n    int x = (idx > 5) ? 1 : 2;\n}\n__device__ int helper(int a) { return a > 0 ? a : -a; }\n')
        result = analyze_cuda_files(tmp_path)
        assert not result.skipped
        by = {s.name: s for s in result.symbols if s.kind in ('function',)}
        m = by.get('kernel') or next(s for n, s in by.items() if n.split('.')[-1] == 'kernel' or n.endswith('kernel'))
        assert m.cyclomatic_complexity == 12, m.cyclomatic_complexity
        assert m.line_span is not None
        m = by.get('helper') or next(s for n, s in by.items() if n.split('.')[-1] == 'helper' or n.endswith('helper'))
        assert m.cyclomatic_complexity == 2, m.cyclomatic_complexity
        assert m.line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path) -> None:
        from hypergumbo_lang_common.cuda import analyze_cuda_files
        (tmp_path / 'k.cu').write_text('__global__ void kernel(int* data, int n) {\n    int idx = threadIdx.x;\n    if (idx < n && data[idx] > 0) {\n        for (int i = 0; i < n; i++) { data[i] += 1; }\n    } else if (idx == 0) { data[0] = 0; }\n    else { data[idx] = -1; }\n    int j = 0;\n    while (j < n || idx == 1) { j++; }\n    do { j--; } while (j > 0);\n    switch (idx) {\n        case 0: data[0] = 1; break;\n        case 1: data[1] = 2; break;\n        default: data[2] = 3;\n    }\n    int x = (idx > 5) ? 1 : 2;\n}\n__device__ int helper(int a) { return a > 0 ? a : -a; }\n')
        result = analyze_cuda_files(tmp_path)
        callables = [s for s in result.symbols if s.kind in ('function',)]
        assert callables
        for s in callables:
            assert s.cyclomatic_complexity is not None, (s.kind, s.name)
            assert s.line_span is not None, (s.kind, s.name)
        for s in result.symbols:
            if s.kind not in ('function',):
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


def test_the_id_kind_slot_is_the_kind_not_the_execution_space(tmp_path):
    """WI-lusoh (INV-kurup). The id's kind slot named the execution space
    (``:global`` / ``:device`` / ``:host`` / ``:host_device``) while
    ``Symbol.kind`` was ``function``: id-format:F3's round-trip flagged 2 of
    every such symbol (whisper.cpp: 998). The space stays on meta."""
    from hypergumbo_core.spec_validator import _check_id_roundtrip

    (tmp_path / "k.cu").write_text(
        "__global__ void k(float* a) { a[0] = 1; }\n"
        "__device__ float d(float x) { return x; }\n"
        "__host__ __device__ float hd(float x) { return x; }\n"
        "__host__ float h(float x) { return x; }\n"
        "float plain(float x) { return x; }\n"
    )
    funcs = [s for s in analyze_cuda_files(tmp_path).symbols if s.kind == "function"]
    assert {s.meta.get("cuda_execution_space") for s in funcs if s.meta} >= {
        "global", "device", "host_device", "host",
    }
    assert all(s.id.endswith(f":{s.name}:function") for s in funcs)
    assert _check_id_roundtrip(funcs) == []


def test_unresolved_call_ends_at_a_stand_in(tmp_path) -> None:
    """A callee no file of the run defines is the fleet's stand-in.

    It was ``cuda:external:<name>:function``, four slots and so no id:
    finalize rendered it with the path slot ``<unknown>``. A kernel launch of
    an undefined kernel keeps its launch marker on the stand-in edge.
    """
    from hypergumbo_core.analyze.edge_target import non_id_edge_endpoints

    (tmp_path / "k.cu").write_text(
        "__device__ float helper(float x) { return x * 2.0f; }\n"
        "__global__ void kernel(float* out) { out[0] = helper(sqrtf(1.0f)); }\n"
        "void launch(float* d) {\n"
        "    kernel<<<1, 1>>>(d);\n"
        "    elsewhere<<<1, 1>>>(d);\n"
        "    cudaDeviceSynchronize();\n"
        "}\n"
    )
    result = analyze_cuda_files(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    calls = {
        (by_id[e.src].name, by_id[e.dst].name if e.dst in by_id else e.dst): e
        for e in result.edges if e.edge_type == "calls"
    }
    assert set(calls) == {
        ("kernel", "helper"),
        ("kernel", "cuda:external:0-0:sqrtf:unresolved"),
        ("launch", "kernel"),
        ("launch", "cuda:external:0-0:elsewhere:unresolved"),
        ("launch", "cuda:external:0-0:cudaDeviceSynchronize:unresolved"),
    }
    launched = calls[("launch", "cuda:external:0-0:elsewhere:unresolved")]
    assert launched.meta["mechanism"] == "kernel_launch"
    assert launched.meta["callee_name"] == "elsewhere"
    assert calls[("launch", "kernel")].meta["mechanism"] == "kernel_launch"
    plain = calls[("launch", "cuda:external:0-0:cudaDeviceSynchronize:unresolved")]
    assert "mechanism" not in plain.meta and plain.is_resolved is False
    assert non_id_edge_endpoints(result.symbols, result.edges) == []


def test_a_definition_takes_the_shape_of_its_body(tmp_path):
    """WI-gifak: a definition's shape covers its body, so two definitions of
    one signature and different bodies differ, and a defaulted or deleted
    member (no body) has no shape at all."""
    (tmp_path / "shape.cu").write_text(
        "__device__ int up(int x) { if (x > 1) { return 1; } return 2; }\n"
        "__device__ int down(int x) { while (x > 0) { x--; } return x; }\n"
        "struct S { S() = default; void f() = delete; };\n"
    )
    by_name = {s.name: s for s in analyze_cuda_files(tmp_path).symbols}
    assert by_name["up"].shape_id and by_name["down"].shape_id
    assert by_name["up"].shape_id != by_name["down"].shape_id
    assert by_name["S"].shape_id is None
    assert by_name["f"].shape_id is None
