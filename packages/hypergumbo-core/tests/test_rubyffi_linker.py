# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Ruby FFI linker (Ruby-C/C++ interop).

The Ruby FFI linker creates ffi_bridge edges between Ruby code that calls
C/C++ functions via the FFI gem (``attach_function``) and the corresponding
C/C++ implementations, as well as C extension registration patterns
(``rb_define_method``) that expose C functions to Ruby.

Two FFI mechanisms are supported:

1. **FFI gem**: ``extend FFI::Library`` + ``attach_function :name, ...``
2. **C extensions**: ``rb_define_method(klass, "name", c_func, argc)``
"""
from pathlib import Path

import pytest

from hypergumbo_core import resolved_by
from hypergumbo_core.ir import AnalysisRun, Edge, Span, Symbol
from hypergumbo_core.linkers.registry import LinkerContext


def _make_ruby_symbol(
    name: str,
    kind: str = "function",
    path: str = "lib/app.rb",
    start_line: int = 1,
    end_line: int = 10,
) -> Symbol:
    """Create a test Ruby symbol."""
    run = AnalysisRun.create(pass_id="test", version="test")
    return Symbol(
        id=f"ruby:{path}:{start_line}-{end_line}:{name}:{kind}",
        name=name,
        kind=kind,
        language="ruby",
        path=path,
        span=Span(start_line=start_line, end_line=end_line, start_col=0, end_col=0),
        origin="ruby",
        origin_run_id=run.execution_id,
    )


def _make_c_symbol(
    name: str,
    kind: str = "function",
    path: str = "ext/native.c",
    start_line: int = 1,
    end_line: int = 10,
) -> Symbol:
    """Create a test C symbol."""
    run = AnalysisRun.create(pass_id="test", version="test")
    return Symbol(
        id=f"c:{path}:{start_line}-{end_line}:{name}:{kind}",
        name=name,
        kind=kind,
        language="c",
        path=path,
        span=Span(start_line=start_line, end_line=end_line, start_col=0, end_col=0),
        origin="c",
        origin_run_id=run.execution_id,
    )


class TestRubyFFIGem:
    """Tests for Ruby FFI gem pattern detection."""

    def test_links_attach_function_to_c_function(self, tmp_path: Path) -> None:
        """Ruby FFI attach_function links to C function."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        rb_file = tmp_path / "lib" / "mylib.rb"
        rb_file.parent.mkdir(parents=True)
        rb_file.write_text(
            "require 'ffi'\n"
            "module MyLib\n"
            "  extend FFI::Library\n"
            "  ffi_lib 'libmath'\n"
            "  attach_function :fast_add, [:int, :int], :int\n"
            "end\n"
        )

        rb_sym = _make_ruby_symbol(
            "MyLib", kind="module", path=str(rb_file), start_line=2, end_line=6
        )
        c_func = _make_c_symbol("fast_add", path="src/math.c")

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[rb_sym],
            c_symbols=[c_func],
            edges=[],
        )

        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.edge_type == "calls"
        assert edge.dst == c_func.id
        assert edge.evidence_type == "ast_call_direct" and (edge.meta or {}).get("framework_dispatch") == "ruby_ffi_attach"
        assert edge.meta is not None
        assert edge.meta.get("data_direction") == "src_to_dst"
        assert edge.meta.get("access_mode") is None
        assert edge.resolved_by == resolved_by.KEY_MATCH

    def test_attach_function_with_explicit_c_name(self, tmp_path: Path) -> None:
        """attach_function with different Ruby and C names uses the C name."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        rb_file = tmp_path / "lib" / "mylib.rb"
        rb_file.parent.mkdir(parents=True)
        rb_file.write_text(
            "require 'ffi'\n"
            "module MyLib\n"
            "  extend FFI::Library\n"
            "  ffi_lib 'libfoo'\n"
            "  attach_function :ruby_name, :c_real_name, [:int], :int\n"
            "end\n"
        )

        rb_sym = _make_ruby_symbol(
            "MyLib", kind="module", path=str(rb_file), start_line=2, end_line=6
        )
        c_func = _make_c_symbol("c_real_name", path="src/foo.c")

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[rb_sym],
            c_symbols=[c_func],
            edges=[],
        )

        assert len(result.edges) == 1
        assert result.edges[0].dst == c_func.id

    def test_multiple_attach_functions(self, tmp_path: Path) -> None:
        """Multiple attach_function declarations create multiple edges."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        rb_file = tmp_path / "lib" / "mylib.rb"
        rb_file.parent.mkdir(parents=True)
        rb_file.write_text(
            "require 'ffi'\n"
            "module MyLib\n"
            "  extend FFI::Library\n"
            "  ffi_lib 'libmath'\n"
            "  attach_function :add, [:int, :int], :int\n"
            "  attach_function :multiply, [:int, :int], :int\n"
            "end\n"
        )

        rb_sym = _make_ruby_symbol(
            "MyLib", kind="module", path=str(rb_file), start_line=2, end_line=7
        )
        c_add = _make_c_symbol("add", path="src/math.c", start_line=1, end_line=5)
        c_mul = _make_c_symbol("multiply", path="src/math.c", start_line=10, end_line=15)

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[rb_sym],
            c_symbols=[c_add, c_mul],
            edges=[],
        )

        assert len(result.edges) == 2
        dst_ids = {e.dst for e in result.edges}
        assert c_add.id in dst_ids
        assert c_mul.id in dst_ids

    def test_unresolved_edge_when_c_function_missing(self, tmp_path: Path) -> None:
        """Unresolved edge when attach_function references a C function not in symbols."""
        from hypergumbo_core.linkers.ruby_ffi import RUBY_FFI_STDLIB_PREFIX, link_ruby_ffi

        rb_file = tmp_path / "lib" / "mylib.rb"
        rb_file.parent.mkdir(parents=True)
        rb_file.write_text(
            "require 'ffi'\n"
            "module MyLib\n"
            "  extend FFI::Library\n"
            "  attach_function :nonexistent, [], :void\n"
            "end\n"
        )

        rb_sym = _make_ruby_symbol(
            "MyLib", kind="module", path=str(rb_file), start_line=2, end_line=5
        )

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[rb_sym],
            c_symbols=[],
            edges=[],
        )

        assert len(result.edges) == 1
        assert result.edges[0].dst == f"{RUBY_FFI_STDLIB_PREFIX}nonexistent:unresolved"
        assert result.edges[0].evidence_type == "ast_call_direct" and (result.edges[0].meta or {}).get("framework_dispatch") == "ruby_ffi_attach"
        assert result.edges[0].is_resolved is False

    def test_attach_function_with_string_name(self, tmp_path: Path) -> None:
        """attach_function with string name (instead of symbol)."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        rb_file = tmp_path / "lib" / "mylib.rb"
        rb_file.parent.mkdir(parents=True)
        rb_file.write_text(
            "require 'ffi'\n"
            "module MyLib\n"
            "  extend FFI::Library\n"
            "  attach_function 'compute', [:int], :int\n"
            "end\n"
        )

        rb_sym = _make_ruby_symbol(
            "MyLib", kind="module", path=str(rb_file), start_line=2, end_line=5
        )
        c_func = _make_c_symbol("compute", path="src/native.c")

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[rb_sym],
            c_symbols=[c_func],
            edges=[],
        )

        assert len(result.edges) == 1
        assert result.edges[0].dst == c_func.id


class TestRubyFFIUnresolvedEdges:
    """Tests for unresolved edges when C symbols are from external libraries."""

    def test_attach_function_external_lib_creates_unresolved(self, tmp_path: Path) -> None:
        """attach_function to external lib creates unresolved edge."""
        from hypergumbo_core.linkers.ruby_ffi import RUBY_FFI_STDLIB_PREFIX, link_ruby_ffi

        rb_file = tmp_path / "lib" / "zmq.rb"
        rb_file.parent.mkdir(parents=True)
        rb_file.write_text(
            "require 'ffi'\n"
            "module LibZMQ\n"
            "  extend FFI::Library\n"
            "  ffi_lib 'libzmq'\n"
            "  attach_function :zmq_send, [:pointer, :pointer, :size_t, :int], :int\n"
            "end\n"
        )

        rb_sym = _make_ruby_symbol(
            "LibZMQ", kind="module", path=str(rb_file), start_line=2, end_line=6
        )

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[rb_sym],
            c_symbols=[],  # No repo-local C symbols
            edges=[],
        )

        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.edge_type == "calls"
        assert edge.dst == f"{RUBY_FFI_STDLIB_PREFIX}zmq_send:unresolved"
        assert edge.evidence_type == "ast_call_direct" and (edge.meta or {}).get("framework_dispatch") == "ruby_ffi_attach"
        assert edge.is_resolved is False
        assert edge.confidence == 0.75

    def test_prefers_resolved_when_c_symbol_exists(self, tmp_path: Path) -> None:
        """Resolved edge preferred over unresolved when C symbol is repo-local."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        rb_file = tmp_path / "lib" / "mylib.rb"
        rb_file.parent.mkdir(parents=True)
        rb_file.write_text(
            "require 'ffi'\n"
            "module MyLib\n"
            "  extend FFI::Library\n"
            "  attach_function :compute, [:int], :int\n"
            "end\n"
        )

        rb_sym = _make_ruby_symbol(
            "MyLib", kind="module", path=str(rb_file), start_line=2, end_line=5
        )
        c_func = _make_c_symbol("compute", path="src/compute.c")

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[rb_sym],
            c_symbols=[c_func],
            edges=[],
        )

        assert len(result.edges) == 1
        assert result.edges[0].dst == c_func.id
        assert result.edges[0].evidence_type == "ast_call_direct" and (result.edges[0].meta or {}).get("framework_dispatch") == "ruby_ffi_attach"

    def test_multiple_external_functions(self, tmp_path: Path) -> None:
        """Multiple attach_function to external lib each get unresolved edges."""
        from hypergumbo_core.linkers.ruby_ffi import RUBY_FFI_STDLIB_PREFIX, link_ruby_ffi

        rb_file = tmp_path / "lib" / "libc.rb"
        rb_file.parent.mkdir(parents=True)
        rb_file.write_text(
            "require 'ffi'\n"
            "module LibC\n"
            "  extend FFI::Library\n"
            "  ffi_lib FFI::Library::LIBC\n"
            "  attach_function :malloc, [:size_t], :pointer\n"
            "  attach_function :free, [:pointer], :void\n"
            "  attach_function :memcpy, [:pointer, :pointer, :size_t], :pointer\n"
            "end\n"
        )

        rb_sym = _make_ruby_symbol(
            "LibC", kind="module", path=str(rb_file), start_line=2, end_line=8
        )

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[rb_sym],
            c_symbols=[],
            edges=[],
        )

        assert len(result.edges) == 3
        dst_set = {e.dst for e in result.edges}
        assert f"{RUBY_FFI_STDLIB_PREFIX}malloc:unresolved" in dst_set
        assert f"{RUBY_FFI_STDLIB_PREFIX}free:unresolved" in dst_set
        assert f"{RUBY_FFI_STDLIB_PREFIX}memcpy:unresolved" in dst_set

    def test_io_boundary_resolves_ruby_ffi(self) -> None:
        """The io_boundary tagger redirects ruby:C_ffi: to the C catalog."""
        from hypergumbo_core.io_boundary import _resolve_ffi_catalog

        class FakeCatalog:
            pass
        catalogs = {"c": FakeCatalog(), "ruby": FakeCatalog()}

        catalog, hint = _resolve_ffi_catalog("ruby", "C_ffi", catalogs)
        assert catalog is catalogs["c"]
        assert hint is None


class TestRubyCExtension:
    """Tests for C extension registration pattern detection."""

    def test_links_rb_define_method(self, tmp_path: Path) -> None:
        """rb_define_method in C links C function to Ruby class."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        c_file = tmp_path / "ext" / "myext" / "myext.c"
        c_file.parent.mkdir(parents=True)
        c_file.write_text(
            '#include "ruby.h"\n'
            'static VALUE rb_compute(VALUE self, VALUE x) { return INT2NUM(42); }\n'
            'void Init_myext() {\n'
            '  VALUE cMyExt = rb_define_class("MyExt", rb_cObject);\n'
            '  rb_define_method(cMyExt, "compute", rb_compute, 1);\n'
            '}\n'
        )

        c_func = _make_c_symbol(
            "rb_compute", path=str(c_file), start_line=2, end_line=2
        )
        rb_sym = _make_ruby_symbol("MyExt", kind="class", path="lib/myext.rb")

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[rb_sym],
            c_symbols=[c_func],
            edges=[],
        )

        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.edge_type == "calls"
        assert edge.evidence_type == "ast_call_direct" and (edge.meta or {}).get("framework_dispatch") == "ruby_c_extension"
        assert edge.dst == c_func.id
        assert edge.resolved_by == resolved_by.KEY_MATCH

    def test_rb_define_module_function(self, tmp_path: Path) -> None:
        """rb_define_module_function also creates edges."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        c_file = tmp_path / "ext" / "mymod.c"
        c_file.parent.mkdir(parents=True)
        c_file.write_text(
            '#include "ruby.h"\n'
            'static VALUE process_data(VALUE self) { return Qnil; }\n'
            'void Init_mymod() {\n'
            '  VALUE mMyMod = rb_define_module("MyMod");\n'
            '  rb_define_module_function(mMyMod, "process", process_data, 0);\n'
            '}\n'
        )

        c_func = _make_c_symbol(
            "process_data", path=str(c_file), start_line=2, end_line=2
        )

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[],
            c_symbols=[c_func],
            edges=[],
        )

        assert len(result.edges) == 1
        assert result.edges[0].evidence_type == "ast_call_direct" and (result.edges[0].meta or {}).get("framework_dispatch") == "ruby_c_extension"

    def test_rb_define_singleton_method(self, tmp_path: Path) -> None:
        """rb_define_singleton_method also creates edges."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        c_file = tmp_path / "ext" / "myext.c"
        c_file.parent.mkdir(parents=True)
        c_file.write_text(
            '#include "ruby.h"\n'
            'static VALUE version_info(VALUE self) { return rb_str_new2("1.0"); }\n'
            'void Init_myext() {\n'
            '  VALUE cMyExt = rb_define_class("MyExt", rb_cObject);\n'
            '  rb_define_singleton_method(cMyExt, "version", version_info, 0);\n'
            '}\n'
        )

        c_func = _make_c_symbol(
            "version_info", path=str(c_file), start_line=2, end_line=2
        )

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[],
            c_symbols=[c_func],
            edges=[],
        )

        assert len(result.edges) == 1

    def test_c_function_not_found_skipped(self, tmp_path: Path) -> None:
        """rb_define_method referencing unknown C function creates no edge."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        c_file = tmp_path / "ext" / "myext.c"
        c_file.parent.mkdir(parents=True)
        c_file.write_text(
            '#include "ruby.h"\n'
            'void Init_myext() {\n'
            '  rb_define_method(cMyExt, "compute", nonexistent_func, 1);\n'
            '}\n'
        )

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[],
            c_symbols=[],
            edges=[],
        )

        assert len(result.edges) == 0


class TestRubyFFIEdgeCases:
    """Edge case tests for Ruby FFI linker."""

    def test_empty_inputs(self, tmp_path: Path) -> None:
        """Handles empty inputs gracefully."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[],
            c_symbols=[],
            edges=[],
        )

        assert result.edges == []
        assert result.run is not None

    def test_result_includes_run_metadata(self, tmp_path: Path) -> None:
        """Result includes analysis run metadata."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[],
            c_symbols=[],
            edges=[],
        )

        assert result.run is not None
        assert result.run.pass_id == "ruby-ffi-linker"

    def test_cpp_symbols_also_linked(self, tmp_path: Path) -> None:
        """C++ functions are also matched via FFI gem."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        rb_file = tmp_path / "lib" / "mylib.rb"
        rb_file.parent.mkdir(parents=True)
        rb_file.write_text(
            "require 'ffi'\n"
            "module MyLib\n"
            "  extend FFI::Library\n"
            "  attach_function :compute, [], :void\n"
            "end\n"
        )

        rb_sym = _make_ruby_symbol(
            "MyLib", kind="module", path=str(rb_file), start_line=2, end_line=5
        )
        run = AnalysisRun.create(pass_id="test", version="test")
        cpp_func = Symbol(
            id="cpp:foo.cpp:1-10:compute:function",
            name="compute",
            kind="function",
            language="cpp",
            path="foo.cpp",
            span=Span(start_line=1, end_line=10, start_col=0, end_col=0),
            origin="cpp",
            origin_run_id=run.execution_id,
        )

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[rb_sym],
            c_symbols=[cpp_func],
            edges=[],
        )

        assert len(result.edges) == 1
        assert result.edges[0].dst == cpp_func.id

    def test_edge_confidence_level(self, tmp_path: Path) -> None:
        """Edges have appropriate confidence level."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        rb_file = tmp_path / "lib" / "mylib.rb"
        rb_file.parent.mkdir(parents=True)
        rb_file.write_text(
            "require 'ffi'\n"
            "module MyLib\n"
            "  extend FFI::Library\n"
            "  attach_function :compute, [], :void\n"
            "end\n"
        )

        rb_sym = _make_ruby_symbol(
            "MyLib", kind="module", path=str(rb_file), start_line=2, end_line=5
        )
        c_func = _make_c_symbol("compute", path="src/foo.c")

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[rb_sym],
            c_symbols=[c_func],
            edges=[],
        )

        assert len(result.edges) == 1
        assert result.edges[0].confidence >= 0.80

    def test_nonexistent_ruby_file_skipped(self, tmp_path: Path) -> None:
        """Ruby files that don't exist on disk are silently skipped."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        rb_sym = _make_ruby_symbol(
            "MyLib", kind="module",
            path=str(tmp_path / "nonexistent.rb"),
        )
        c_func = _make_c_symbol("compute", path="native.c")

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[rb_sym],
            c_symbols=[c_func],
            edges=[],
        )

        assert len(result.edges) == 0

    def test_relative_path_resolved(self, tmp_path: Path) -> None:
        """Relative paths are resolved relative to repo_root."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        rb_file = tmp_path / "lib" / "mylib.rb"
        rb_file.parent.mkdir(parents=True)
        rb_file.write_text(
            "require 'ffi'\n"
            "module MyLib\n"
            "  extend FFI::Library\n"
            "  attach_function :compute, [], :void\n"
            "end\n"
        )

        rb_sym = _make_ruby_symbol(
            "MyLib", kind="module", path="lib/mylib.rb", start_line=2, end_line=5
        )
        c_func = _make_c_symbol("compute", path="src/foo.c")

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[rb_sym],
            c_symbols=[c_func],
            edges=[],
        )

        assert len(result.edges) == 1

    def test_deduplicates_edges(self, tmp_path: Path) -> None:
        """Same attach_function appearing in two files creates separate edges."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        rb_file = tmp_path / "lib" / "mylib.rb"
        rb_file.parent.mkdir(parents=True)
        rb_file.write_text(
            "require 'ffi'\n"
            "module MyLib\n"
            "  extend FFI::Library\n"
            "  attach_function :compute, [], :void\n"
            "  attach_function :compute, [], :void\n"
            "end\n"
        )

        rb_sym = _make_ruby_symbol(
            "MyLib", kind="module", path=str(rb_file), start_line=2, end_line=6
        )
        c_func = _make_c_symbol("compute", path="src/foo.c")

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[rb_sym],
            c_symbols=[c_func],
            edges=[],
        )

        # Dedup by (src_id, func_name)
        assert len(result.edges) == 1

    def test_enclosing_symbol_refinement(self, tmp_path: Path) -> None:
        """When multiple symbols span the same file, the narrower one is used."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        rb_file = tmp_path / "lib" / "mylib.rb"
        rb_file.parent.mkdir(parents=True)
        rb_file.write_text(
            "require 'ffi'\n"
            "module Outer\n"
            "  module Inner\n"
            "    extend FFI::Library\n"
            "    attach_function :compute, [], :void\n"
            "  end\n"
            "end\n"
        )

        outer_sym = _make_ruby_symbol(
            "Outer", kind="module", path=str(rb_file), start_line=2, end_line=7
        )
        inner_sym = _make_ruby_symbol(
            "Inner", kind="module", path=str(rb_file), start_line=3, end_line=6
        )
        c_func = _make_c_symbol("compute", path="src/foo.c")

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[outer_sym, inner_sym],
            c_symbols=[c_func],
            edges=[],
        )

        assert len(result.edges) == 1
        # Should prefer the narrower Inner module
        assert result.edges[0].src == inner_sym.id

    def test_non_ruby_files_ignored(self, tmp_path: Path) -> None:
        """Only scans Ruby files (.rb) for FFI patterns."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        py_file = tmp_path / "app.py"
        py_file.write_text("attach_function :compute, [], :void\n")

        py_sym = Symbol(
            id=f"python:{py_file}:1-1:app:module",
            name="app",
            kind="module",
            language="python",
            path=str(py_file),
            span=Span(start_line=1, end_line=1, start_col=0, end_col=0),
            origin="py",
            origin_run_id=AnalysisRun.create(pass_id="test", version="test").execution_id,
        )
        c_func = _make_c_symbol("compute", path="native.c")

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[py_sym],
            c_symbols=[c_func],
            edges=[],
        )

        assert len(result.edges) == 0

    def test_nonexistent_c_extension_file_skipped(self, tmp_path: Path) -> None:
        """C extension files that don't exist are skipped."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        c_func = _make_c_symbol(
            "rb_compute", path=str(tmp_path / "nonexistent.c")
        )

        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[],
            c_symbols=[c_func],
            edges=[],
        )

        assert len(result.edges) == 0


class TestRubyFFIRegistry:
    """Tests for Ruby FFI linker registry integration."""

    @pytest.fixture(autouse=True)
    def ensure_registered(self) -> None:
        """Ensure ruby_ffi linker is registered before each test."""
        import importlib
        import hypergumbo_core.linkers.ruby_ffi as mod
        importlib.reload(mod)

    def test_registered(self) -> None:
        """Ruby FFI linker is registered in the linker registry."""
        from hypergumbo_core.linkers.registry import get_linker

        linker = get_linker("ruby-ffi-linker")
        assert linker is not None
        assert linker.name == "ruby-ffi-linker"

    def test_has_requirements(self) -> None:
        """Ruby FFI linker declares its requirements."""
        from hypergumbo_core.linkers.registry import get_linker

        linker = get_linker("ruby-ffi-linker")
        assert linker is not None
        assert len(linker.requirements) >= 2

        req_names = [r.name for r in linker.requirements]
        assert "ruby_files" in req_names
        assert "c_cpp_functions" in req_names

    def test_activation(self) -> None:
        """Ruby FFI linker activates for ruby+c and ruby+cpp language pairs."""
        from hypergumbo_core.linkers.registry import get_linker

        linker = get_linker("ruby-ffi-linker")
        assert linker is not None

        assert linker.activation.should_run(set(), {"ruby", "c"})
        assert linker.activation.should_run(set(), {"ruby", "cpp"})
        assert not linker.activation.should_run(set(), {"ruby"})
        assert not linker.activation.should_run(set(), {"c"})

    def test_via_registry_dispatch(self, tmp_path: Path) -> None:
        """Ruby FFI linker works via registry dispatch."""
        from hypergumbo_core.linkers.registry import run_linker

        rb_file = tmp_path / "lib" / "mylib.rb"
        rb_file.parent.mkdir(parents=True)
        rb_file.write_text(
            "require 'ffi'\n"
            "module MyLib\n"
            "  extend FFI::Library\n"
            "  attach_function :process, [], :void\n"
            "end\n"
        )

        rb_sym = _make_ruby_symbol(
            "MyLib", kind="module", path=str(rb_file), start_line=2, end_line=5
        )
        c_func = _make_c_symbol("process", path="native.c")

        ctx = LinkerContext(
            repo_root=tmp_path,
            symbols=[rb_sym, c_func],
            edges=[],
        )

        result = run_linker("ruby-ffi-linker", ctx)

        assert len(result.edges) == 1
        assert result.edges[0].edge_type == "calls"

    def test_requirements_met(self) -> None:
        """Requirements report as met when matching data exists."""
        from hypergumbo_core.linkers.registry import check_linker_requirements

        rb_sym = _make_ruby_symbol("MyLib", kind="module", path="lib/app.rb")
        c_func = _make_c_symbol("process", path="native.c")

        ctx = LinkerContext(
            repo_root=Path("/test"),
            symbols=[rb_sym, c_func],
            edges=[],
        )

        diagnostics = check_linker_requirements(ctx)
        diag = next((d for d in diagnostics if d.linker_name == "ruby-ffi-linker"), None)
        assert diag is not None
        assert diag.all_met is True

    def test_requirements_unmet_no_c(self) -> None:
        """Requirements unmet when no C/C++ functions exist."""
        from hypergumbo_core.linkers.registry import check_linker_requirements

        rb_sym = _make_ruby_symbol("MyLib", kind="module", path="lib/app.rb")

        ctx = LinkerContext(
            repo_root=Path("/test"),
            symbols=[rb_sym],
            edges=[],
        )

        diagnostics = check_linker_requirements(ctx)
        diag = next((d for d in diagnostics if d.linker_name == "ruby-ffi-linker"), None)
        assert diag is not None
        assert diag.all_met is False


# ---------------------------------------------------------------------------
# INV-zuhub property tests: ruby_ffi cross-file collision fallback (history: WI-ruzin)
# ---------------------------------------------------------------------------


class TestInvZuhubRubyFfiFallback:
    """INV-zuhub item 1, calls family — ruby_ffi cross-file C symbol collision."""

    def _write_attach_function(self, tmp_path: Path, c_name: str = "fast_add") -> Path:
        rb_file = tmp_path / "lib" / "mylib.rb"
        rb_file.parent.mkdir(parents=True, exist_ok=True)
        rb_file.write_text(
            "require 'ffi'\n"
            "module MyLib\n"
            "  extend FFI::Library\n"
            "  ffi_lib 'libmath'\n"
            f"  attach_function :fast_add, :{c_name}, [:int, :int], :int\n"
            "end\n"
        )
        return rb_file

    def test_single_c_match_keeps_high_confidence(self, tmp_path: Path) -> None:
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        rb_file = self._write_attach_function(tmp_path)
        rb_sym = _make_ruby_symbol(
            "MyLib", kind="module", path=str(rb_file), start_line=2, end_line=6,
        )
        c_func = _make_c_symbol("fast_add", path="src/math.c")
        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[rb_sym], c_symbols=[c_func], edges=[],
        )
        # The FFI-attach edge from the module to the resolved C function.
        attach_edges = [
            e for e in result.edges
            if e.src == rb_sym.id and e.dst == c_func.id
        ]
        assert len(attach_edges) == 1
        edge = attach_edges[0]
        assert edge.confidence == 0.90
        assert (edge.meta or {}).get("disambiguation_fallback") is not True

    def test_multiple_c_matches_emit_fallback_edge(self, tmp_path: Path) -> None:
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        rb_file = self._write_attach_function(tmp_path)
        rb_sym = _make_ruby_symbol(
            "MyLib", kind="module", path=str(rb_file), start_line=2, end_line=6,
        )
        # Two in-tree C functions both named ``fast_add``.
        c_func_a = _make_c_symbol("fast_add", path="src/math_a.c")
        c_func_b = _make_c_symbol("fast_add", path="src/math_b.c")
        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[rb_sym],
            c_symbols=[c_func_a, c_func_b],
            edges=[],
        )
        # One resolved edge to deterministic-by-id pick, plus possibly an
        # rb_define_method edge from the C-extension phase. Test only the
        # FFI-attach edge from the Ruby module.
        attach_edges = [e for e in result.edges if e.src == rb_sym.id]
        assert len(attach_edges) == 1
        edge = attach_edges[0]
        assert edge.dst in {c_func_a.id, c_func_b.id}
        assert edge.confidence <= 0.5
        assert edge.meta is not None
        assert edge.meta.get("disambiguation_fallback") is True
        assert edge.meta.get("bridge_kind") == "ffi"

    def test_rb_define_with_no_matching_c_symbol_skipped(
        self, tmp_path: Path,
    ) -> None:
        """When a C file's rb_define_method references a C function name
        that has no in-tree symbol, the registration is silently skipped.
        Covers the ``if not candidates: continue`` defensive branch in
        ``_scan_c_file_for_rb_define``.
        """
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        c_file = tmp_path / "ext" / "native.c"
        c_file.parent.mkdir(parents=True, exist_ok=True)
        c_file.write_text(
            '#include <ruby.h>\n'
            'void Init_native(void) {\n'
            '    rb_define_method(rb_cObject, "missing_method", missing_fn, 0);\n'
            '}\n'
        )
        # Init_native has a symbol; missing_fn does NOT.
        c_init = _make_c_symbol(
            "Init_native", path=str(c_file), start_line=2, end_line=4,
        )
        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[],
            c_symbols=[c_init], edges=[],
        )
        # No edge for missing_fn since it's not in the symbol table.
        rb_define_edges = [
            e for e in result.edges
            if (e.meta or {}).get("framework_dispatch") == "ruby_c_extension"
        ]
        assert rb_define_edges == []

    def test_rb_define_multi_candidate_fallback(self, tmp_path: Path) -> None:
        """Phase 2 (C-extension path): ``rb_define_method(rb_cFoo, "bar", impl, …)``
        where ``impl`` resolves to multiple in-tree C functions, none of them
        in the registering file, emits a single edge with ``confidence <= 0.5``
        + fallback flag: which one the linker resolves is not known here.
        """
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        c_file = tmp_path / "ext" / "native.c"
        c_file.parent.mkdir(parents=True, exist_ok=True)
        c_file.write_text(
            '#include <ruby.h>\n'
            'VALUE shared_impl(VALUE self);\n'
            'void Init_native(void) {\n'
            '    rb_define_method(rb_cObject, "do_thing", shared_impl, 0);\n'
            '}\n'
        )
        # Two C functions both named ``shared_impl`` in two OTHER files.
        c_func_a = _make_c_symbol(
            "shared_impl", path="ext/a.c", start_line=2, end_line=2,
        )
        c_func_b = _make_c_symbol(
            "shared_impl", path="ext/other.c", start_line=1, end_line=1,
        )
        c_init = _make_c_symbol(
            "Init_native", path=str(c_file), start_line=3, end_line=5,
        )
        result = link_ruby_ffi(
            repo_root=tmp_path,
            ruby_symbols=[],
            c_symbols=[c_func_a, c_func_b, c_init],
            edges=[],
        )
        rb_define_edges = [
            e for e in result.edges
            if (e.meta or {}).get("framework_dispatch") == "ruby_c_extension"
        ]
        assert len(rb_define_edges) == 1
        edge = rb_define_edges[0]
        assert edge.dst == c_func_a.id  # the lowest id of the two
        assert edge.confidence <= 0.5
        assert edge.meta is not None
        assert edge.meta.get("disambiguation_fallback") is True
        assert edge.meta.get("bridge_kind") == "ffi"


class TestRbDefineSameNamedFunctionsInTwoFiles:
    """Each ``rb_define_method`` keeps its own edge, to the function of that
    name its own file defines.

    Ruby C extensions commonly define ``static VALUE initialize(...)`` (or
    ``run``) in every source file. Resolving a registration to the lowest-id
    function of that name tree-wide and deduplicating by NAME would drop the
    second file's registration and point the first at a function the
    registering file may not even see. (history: WI-supar)
    """

    @staticmethod
    def _write(tmp_path: Path, stem: str, register: str = "run") -> tuple[str, Symbol]:
        rel = f"ext/{stem}.c"
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "#include <ruby.h>\n"
            "static VALUE run(VALUE self) { return self; }\n"
            f"void Init_{stem}(void) {{\n"
            f'    rb_define_method(c{stem}, "{register}", run, 0);\n'
            "}\n"
        )
        return rel, _make_c_symbol("run", path=rel, start_line=2, end_line=2)

    @staticmethod
    def _rb_define_edges(result) -> list[Edge]:
        return [
            e for e in result.edges
            if (e.meta or {}).get("framework_dispatch") == "ruby_c_extension"
        ]

    def test_two_files_each_registering_their_own_run(self, tmp_path: Path) -> None:
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        _, run_b = self._write(tmp_path, "bravo")
        _, run_a = self._write(tmp_path, "alpha")

        result = link_ruby_ffi(tmp_path, [], [run_b, run_a], [])

        edges = self._rb_define_edges(result)
        assert [(e.dst, e.line) for e in edges] == [(run_a.id, 4), (run_b.id, 4)]
        for edge in edges:
            assert edge.confidence == 0.85
            assert "disambiguation_fallback" not in edge.meta

    def test_one_function_registered_under_two_names_is_one_edge(
        self, tmp_path: Path,
    ) -> None:
        """Control: two registrations of ONE function give one (identical) edge."""
        from hypergumbo_core.linkers.ruby_ffi import link_ruby_ffi

        rel, run_a = self._write(tmp_path, "alpha")
        path = tmp_path / rel
        path.write_text(path.read_text() + 'void Init_more(void) { rb_define_method(c, "call", run, 0); }\n')

        result = link_ruby_ffi(tmp_path, [], [run_a], [])

        assert [(e.dst, e.line) for e in self._rb_define_edges(result)] == [(run_a.id, 4)]
