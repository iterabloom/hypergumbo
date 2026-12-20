# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Node.js N-API linker (JavaScript-C/C++ native addon interop).

The N-API linker creates napi_bridge edges between JavaScript/TypeScript code
that imports native addons and the C/C++ functions that register those exports
via the N-API or node-addon-api interfaces.

Two N-API mechanisms are detected by scanning C/C++ source files:

1. **N-API (C)**: ``napi_create_function(env, "funcName", ...)`` registers a
   function name that becomes available when JS does ``require('./addon')``.
2. **node-addon-api (C++)**: ``Napi::Function::New(env, FuncName, "funcName")``
   or ``InstanceMethod("funcName", &Class::Method)`` registers exports.

The linker matches these registered names against JavaScript/TypeScript symbols
that call into or import from native addons.
"""
from pathlib import Path

import pytest

from hypergumbo_core import resolved_by
from hypergumbo_core.ir import AnalysisRun, Edge, Span, Symbol
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.evidence_types import find_evidence_type


def _make_js_symbol(
    name: str,
    kind: str = "function",
    path: str = "index.js",
    start_line: int = 1,
    end_line: int = 10,
) -> Symbol:
    """Create a test JavaScript symbol."""
    run = AnalysisRun.create(pass_id="test", version="test")
    return Symbol(
        id=f"javascript:{path}:{start_line}-{end_line}:{name}:{kind}",
        name=name,
        kind=kind,
        language="javascript",
        path=path,
        span=Span(start_line=start_line, end_line=end_line, start_col=0, end_col=0),
        origin="js",
        origin_run_id=run.execution_id,
    )


def _make_c_symbol(
    name: str,
    kind: str = "function",
    path: str = "addon.c",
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


def _make_cpp_symbol(
    name: str,
    kind: str = "function",
    path: str = "addon.cc",
    start_line: int = 1,
    end_line: int = 10,
) -> Symbol:
    """Create a test C++ symbol."""
    run = AnalysisRun.create(pass_id="test", version="test")
    return Symbol(
        id=f"cpp:{path}:{start_line}-{end_line}:{name}:{kind}",
        name=name,
        kind=kind,
        language="cpp",
        path=path,
        span=Span(start_line=start_line, end_line=end_line, start_col=0, end_col=0),
        origin="cpp",
        origin_run_id=run.execution_id,
    )


class TestNAPILinkerCAPI:
    """Tests for N-API C interface pattern detection."""

    def test_links_napi_create_function_to_js(self, tmp_path: Path) -> None:
        """C napi_create_function exports linked to JS caller via registered name."""
        from hypergumbo_core.linkers.napi import link_napi

        c_file = tmp_path / "addon.c"
        c_file.write_text(
            '#include <node_api.h>\n'
            'napi_value Add(napi_env env, napi_callback_info info) {\n'
            '    return NULL;\n'
            '}\n'
            'napi_value Init(napi_env env, napi_value exports) {\n'
            '    napi_value fn;\n'
            '    napi_create_function(env, "add", NAPI_AUTO_LENGTH, Add, NULL, &fn);\n'
            '    napi_set_named_property(env, exports, "add", fn);\n'
            '    return exports;\n'
            '}\n'
        )

        c_func = _make_c_symbol("Add", path=str(c_file), start_line=2, end_line=4)
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        # JS unresolved call to "add"
        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:add:unresolved",
            edge_type="calls",
            line=3,
            evidence_type="function_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[c_func],
            edges=[call_edge],
        )

        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.edge_type == "calls"
        assert edge.dst == c_func.id
        assert edge.evidence_type == "napi_create_function"
        # WI-pubin: the emitted pathway is a registered evidence type.
        assert find_evidence_type(edge.evidence_type) is not None
        assert edge.meta is not None
        assert edge.meta.get("data_direction") == "src_to_dst"
        assert edge.meta.get("access_mode") is None
        assert edge.resolved_by == resolved_by.KEY_MATCH

    def test_napi_set_named_property_export(self, tmp_path: Path) -> None:
        """Detects napi_set_named_property as an export registration."""
        from hypergumbo_core.linkers.napi import link_napi

        c_file = tmp_path / "addon.c"
        c_file.write_text(
            '#include <node_api.h>\n'
            'napi_value Multiply(napi_env env, napi_callback_info info) {\n'
            '    return NULL;\n'
            '}\n'
            'napi_value Init(napi_env env, napi_value exports) {\n'
            '    napi_value fn;\n'
            '    napi_create_function(env, "multiply", NAPI_AUTO_LENGTH, Multiply, NULL, &fn);\n'
            '    napi_set_named_property(env, exports, "multiply", fn);\n'
            '    return exports;\n'
            '}\n'
        )

        c_func = _make_c_symbol("Multiply", path=str(c_file), start_line=2, end_line=4)
        js_sym = _make_js_symbol("caller", kind="module", path="app.js")

        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:app.js:0-0:multiply:unresolved",
            edge_type="calls",
            line=5,
            evidence_type="function_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[c_func],
            edges=[call_edge],
        )

        assert len(result.edges) == 1
        assert result.edges[0].edge_type == "calls"


class TestNAPILinkerNodeAddonAPI:
    """Tests for node-addon-api (C++) pattern detection."""

    def test_links_napi_function_new(self, tmp_path: Path) -> None:
        """C++ Napi::Function::New export linked to JS caller."""
        from hypergumbo_core.linkers.napi import link_napi

        cpp_file = tmp_path / "addon.cc"
        cpp_file.write_text(
            '#include <napi.h>\n'
            'Napi::Value ComputeHash(const Napi::CallbackInfo& info) {\n'
            '    return info.Env().Undefined();\n'
            '}\n'
            'Napi::Object Init(Napi::Env env, Napi::Object exports) {\n'
            '    exports.Set("computeHash", Napi::Function::New(env, ComputeHash));\n'
            '    return exports;\n'
            '}\n'
        )

        cpp_func = _make_cpp_symbol(
            "ComputeHash", path=str(cpp_file), start_line=2, end_line=4
        )
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:computeHash:unresolved",
            edge_type="calls",
            line=3,
            evidence_type="function_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[cpp_func],
            edges=[call_edge],
        )

        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.edge_type == "calls"
        assert edge.dst == cpp_func.id
        assert edge.evidence_type == "napi_addon_api"

    def test_links_instance_method(self, tmp_path: Path) -> None:
        """C++ InstanceMethod("name", &Class::Method) linked to JS caller."""
        from hypergumbo_core.linkers.napi import link_napi

        cpp_file = tmp_path / "addon.cc"
        cpp_file.write_text(
            '#include <napi.h>\n'
            'class MyWorker : public Napi::ObjectWrap<MyWorker> {\n'
            '  Napi::Value Process(const Napi::CallbackInfo& info) {\n'
            '    return info.Env().Undefined();\n'
            '  }\n'
            '  static Napi::Object Init(Napi::Env env, Napi::Object exports) {\n'
            '    Napi::Function func = DefineClass(env, "MyWorker", {\n'
            '      InstanceMethod("process", &MyWorker::Process),\n'
            '    });\n'
            '    exports.Set("MyWorker", func);\n'
            '    return exports;\n'
            '  }\n'
            '};\n'
        )

        cpp_method = _make_cpp_symbol(
            "MyWorker::Process", kind="method", path=str(cpp_file),
            start_line=3, end_line=5,
        )
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:process:unresolved",
            edge_type="calls",
            line=4,
            evidence_type="method_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[cpp_method],
            edges=[call_edge],
        )

        assert len(result.edges) == 1
        assert result.edges[0].evidence_type == "napi_addon_api"
        # WI-pubin: the emitted pathway is a registered evidence type.
        assert find_evidence_type(result.edges[0].evidence_type) is not None


    def test_links_static_method(self, tmp_path: Path) -> None:
        """C++ StaticMethod("name", &Class::Method) linked to JS caller."""
        from hypergumbo_core.linkers.napi import link_napi

        cpp_file = tmp_path / "addon.cc"
        cpp_file.write_text(
            '#include <napi.h>\n'
            'class MathLib : public Napi::ObjectWrap<MathLib> {\n'
            '  static Napi::Value Add(const Napi::CallbackInfo& info) {\n'
            '    return info.Env().Undefined();\n'
            '  }\n'
            '  static Napi::Object Init(Napi::Env env, Napi::Object exports) {\n'
            '    Napi::Function func = DefineClass(env, "MathLib", {\n'
            '      StaticMethod("add", &MathLib::Add),\n'
            '    });\n'
            '    exports.Set("MathLib", func);\n'
            '    return exports;\n'
            '  }\n'
            '};\n'
        )

        cpp_method = _make_cpp_symbol(
            "MathLib::Add", kind="method", path=str(cpp_file),
            start_line=3, end_line=5,
        )
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:add:unresolved",
            edge_type="calls",
            line=4,
            evidence_type="method_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[cpp_method],
            edges=[call_edge],
        )

        assert len(result.edges) == 1
        assert result.edges[0].evidence_type == "napi_addon_api"


class TestNAPILinkerTemplateForms:
    """WI-vozad: template-argument forms of node-addon-api bindings.

    Modern node-addon-api projects increasingly favour the template form
    of ``Napi::Function::New<F>(env)``, ``InstanceMethod<&C::m>("name")``,
    and ``StaticMethod<&C::m>("name")`` over the function-argument form.
    The original linker regexes only matched the function-argument form,
    so projects using the template idiom got no bridge edges.
    """

    def test_links_napi_function_new_template_form(self, tmp_path: Path) -> None:
        """``exports.Set("name", Napi::Function::New<MyFunc>(env))`` links."""
        from hypergumbo_core.linkers.napi import link_napi

        cpp_file = tmp_path / "addon.cc"
        cpp_file.write_text(
            '#include <napi.h>\n'
            'Napi::Value DoTheThing(const Napi::CallbackInfo& info) {\n'
            '  return info.Env().Undefined();\n'
            '}\n'
            'Napi::Object Init(Napi::Env env, Napi::Object exports) {\n'
            '  exports.Set("doTheThing", Napi::Function::New<DoTheThing>(env));\n'
            '  return exports;\n'
            '}\n'
        )

        cpp_func = _make_cpp_symbol(
            "DoTheThing", kind="function", path=str(cpp_file),
            start_line=2, end_line=4,
        )
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:doTheThing:unresolved",
            edge_type="calls",
            line=2,
            evidence_type="function_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[cpp_func],
            edges=[call_edge],
        )

        assert len(result.edges) == 1
        assert result.edges[0].evidence_type == "napi_addon_api"
        assert (result.edges[0].meta or {}).get("bridge_kind") == "napi"

    def test_links_instance_method_template_form(self, tmp_path: Path) -> None:
        """``InstanceMethod<&Class::M>("name")`` (template form) links."""
        from hypergumbo_core.linkers.napi import link_napi

        cpp_file = tmp_path / "addon.cc"
        cpp_file.write_text(
            '#include <napi.h>\n'
            'class Worker : public Napi::ObjectWrap<Worker> {\n'
            '  Napi::Value Process(const Napi::CallbackInfo& info) {\n'
            '    return info.Env().Undefined();\n'
            '  }\n'
            '  static Napi::Object Init(Napi::Env env, Napi::Object exports) {\n'
            '    Napi::Function func = DefineClass(env, "Worker", {\n'
            '      InstanceMethod<&Worker::Process>("process"),\n'
            '    });\n'
            '    exports.Set("Worker", func);\n'
            '    return exports;\n'
            '  }\n'
            '};\n'
        )

        cpp_method = _make_cpp_symbol(
            "Worker::Process", kind="method", path=str(cpp_file),
            start_line=3, end_line=5,
        )
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:process:unresolved",
            edge_type="calls",
            line=4,
            evidence_type="method_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[cpp_method],
            edges=[call_edge],
        )

        assert len(result.edges) == 1
        assert result.edges[0].evidence_type == "napi_addon_api"

    def test_links_static_method_template_form(self, tmp_path: Path) -> None:
        """``StaticMethod<&Class::M>("name")`` (template form) links."""
        from hypergumbo_core.linkers.napi import link_napi

        cpp_file = tmp_path / "addon.cc"
        cpp_file.write_text(
            '#include <napi.h>\n'
            'class MathLib : public Napi::ObjectWrap<MathLib> {\n'
            '  static Napi::Value Add(const Napi::CallbackInfo& info) {\n'
            '    return info.Env().Undefined();\n'
            '  }\n'
            '  static Napi::Object Init(Napi::Env env, Napi::Object exports) {\n'
            '    Napi::Function func = DefineClass(env, "MathLib", {\n'
            '      StaticMethod<&MathLib::Add>("add"),\n'
            '    });\n'
            '    exports.Set("MathLib", func);\n'
            '    return exports;\n'
            '  }\n'
            '};\n'
        )

        cpp_method = _make_cpp_symbol(
            "MathLib::Add", kind="method", path=str(cpp_file),
            start_line=3, end_line=5,
        )
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:add:unresolved",
            edge_type="calls",
            line=4,
            evidence_type="method_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[cpp_method],
            edges=[call_edge],
        )

        assert len(result.edges) == 1
        assert result.edges[0].evidence_type == "napi_addon_api"

    def test_links_instance_accessor(self, tmp_path: Path) -> None:
        """``InstanceAccessor("name", &C::Getter, &C::Setter)`` links to the getter."""
        from hypergumbo_core.linkers.napi import link_napi

        cpp_file = tmp_path / "addon.cc"
        cpp_file.write_text(
            '#include <napi.h>\n'
            'class Db : public Napi::ObjectWrap<Db> {\n'
            '  Napi::Value GetVersion(const Napi::CallbackInfo& info) {\n'
            '    return info.Env().Undefined();\n'
            '  }\n'
            '  void SetVersion(const Napi::CallbackInfo& info, const Napi::Value& v) {}\n'
            '  static Napi::Object Init(Napi::Env env, Napi::Object exports) {\n'
            '    Napi::Function func = DefineClass(env, "Db", {\n'
            '      InstanceAccessor("version", &Db::GetVersion, &Db::SetVersion),\n'
            '    });\n'
            '    exports.Set("Db", func);\n'
            '    return exports;\n'
            '  }\n'
            '};\n'
        )

        cpp_method = _make_cpp_symbol(
            "Db::GetVersion", kind="method", path=str(cpp_file),
            start_line=3, end_line=5,
        )
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:version:unresolved",
            edge_type="calls",
            line=4,
            evidence_type="property_access",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[cpp_method],
            edges=[call_edge],
        )

        assert len(result.edges) == 1
        assert result.edges[0].evidence_type == "napi_addon_api"


class TestNAPILinkerEdgeCases:
    """Edge case tests for N-API linker."""

    def test_empty_inputs(self, tmp_path: Path) -> None:
        """Handles empty inputs gracefully."""
        from hypergumbo_core.linkers.napi import link_napi

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[],
            c_cpp_symbols=[],
            edges=[],
        )

        assert result.edges == []
        assert result.run is not None

    def test_result_includes_run_metadata(self, tmp_path: Path) -> None:
        """Result includes analysis run metadata."""
        from hypergumbo_core.linkers.napi import link_napi

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[],
            c_cpp_symbols=[],
            edges=[],
        )

        assert result.run is not None
        assert result.run.pass_id == "napi-linker"

    def test_no_link_when_c_function_not_in_symbols(self, tmp_path: Path) -> None:
        """No edge when N-API exports a name but no matching C symbol exists."""
        from hypergumbo_core.linkers.napi import link_napi

        c_file = tmp_path / "addon.c"
        c_file.write_text(
            '#include <node_api.h>\n'
            'napi_value Init(napi_env env, napi_value exports) {\n'
            '    napi_value fn;\n'
            '    napi_create_function(env, "missing", NAPI_AUTO_LENGTH, Missing, NULL, &fn);\n'
            '    return exports;\n'
            '}\n'
        )

        js_sym = _make_js_symbol("app", kind="module", path="index.js")
        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:missing:unresolved",
            edge_type="calls",
            line=3,
            evidence_type="function_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[],
            edges=[call_edge],
        )

        assert len(result.edges) == 0

    def test_ignores_resolved_edges(self, tmp_path: Path) -> None:
        """Only processes unresolved edges."""
        from hypergumbo_core.linkers.napi import link_napi

        c_file = tmp_path / "addon.c"
        c_file.write_text(
            '#include <node_api.h>\n'
            'napi_value Add(napi_env env, napi_callback_info info) {\n'
            '    return NULL;\n'
            '}\n'
            'napi_value Init(napi_env env, napi_value exports) {\n'
            '    napi_create_function(env, "add", NAPI_AUTO_LENGTH, Add, NULL, &fn);\n'
            '    return exports;\n'
            '}\n'
        )

        c_func = _make_c_symbol("Add", path=str(c_file))
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        # Already-resolved edge
        resolved_edge = Edge.create(
            src=js_sym.id,
            dst=c_func.id,
            edge_type="calls",
            line=3,
            evidence_type="function_call",
            confidence=0.85,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[c_func],
            edges=[resolved_edge],
        )

        assert len(result.edges) == 0

    def test_deduplicates_edges(self, tmp_path: Path) -> None:
        """Same export name called twice creates only one edge."""
        from hypergumbo_core.linkers.napi import link_napi

        c_file = tmp_path / "addon.c"
        c_file.write_text(
            '#include <node_api.h>\n'
            'napi_value Add(napi_env env, napi_callback_info info) { return NULL; }\n'
            'napi_value Init(napi_env env, napi_value exports) {\n'
            '    napi_create_function(env, "add", NAPI_AUTO_LENGTH, Add, NULL, &fn);\n'
            '    return exports;\n'
            '}\n'
        )

        c_func = _make_c_symbol("Add", path=str(c_file))
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        edge1 = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:add:unresolved",
            edge_type="calls",
            line=3,
            evidence_type="function_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )
        edge2 = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:add:unresolved",
            edge_type="calls",
            line=7,
            evidence_type="function_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[c_func],
            edges=[edge1, edge2],
        )

        assert len(result.edges) == 1

    def test_short_dst_ignored(self, tmp_path: Path) -> None:
        """Unresolved edges with too few colon-separated parts are ignored."""
        from hypergumbo_core.linkers.napi import link_napi

        c_file = tmp_path / "addon.c"
        c_file.write_text(
            '#include <node_api.h>\n'
            'napi_value Add(napi_env env, napi_callback_info info) { return NULL; }\n'
            'napi_value Init(napi_env env, napi_value exports) {\n'
            '    napi_create_function(env, "add", NAPI_AUTO_LENGTH, Add, NULL, &fn);\n'
            '    return exports;\n'
            '}\n'
        )

        c_func = _make_c_symbol("Add", path=str(c_file))
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        bad_edge = Edge.create(
            src=js_sym.id,
            dst="x:y:unresolved",
            edge_type="calls",
            line=3,
            evidence_type="function_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[c_func],
            edges=[bad_edge],
        )

        assert len(result.edges) == 0

    def test_nonexistent_c_file_skipped(self, tmp_path: Path) -> None:
        """C/C++ files that don't exist on disk are silently skipped."""
        from hypergumbo_core.linkers.napi import link_napi

        c_func = _make_c_symbol("Add", path=str(tmp_path / "nonexistent.c"))
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:add:unresolved",
            edge_type="calls",
            line=3,
            evidence_type="function_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[c_func],
            edges=[call_edge],
        )

        assert len(result.edges) == 0

    def test_non_function_symbols_ignored(self, tmp_path: Path) -> None:
        """C/C++ struct/variable symbols are not matched for N-API linking."""
        from hypergumbo_core.linkers.napi import link_napi

        c_file = tmp_path / "addon.c"
        c_file.write_text(
            '#include <node_api.h>\n'
            'napi_value Init(napi_env env, napi_value exports) {\n'
            '    napi_create_function(env, "data", NAPI_AUTO_LENGTH, data, NULL, &fn);\n'
            '    return exports;\n'
            '}\n'
        )

        c_struct = _make_c_symbol("data", kind="struct", path=str(c_file))
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:data:unresolved",
            edge_type="calls",
            line=3,
            evidence_type="function_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[c_struct],
            edges=[call_edge],
        )

        assert len(result.edges) == 0

    def test_multiple_exports_in_one_file(self, tmp_path: Path) -> None:
        """Multiple napi_create_function calls create multiple export mappings."""
        from hypergumbo_core.linkers.napi import link_napi

        c_file = tmp_path / "addon.c"
        c_file.write_text(
            '#include <node_api.h>\n'
            'napi_value Add(napi_env env, napi_callback_info info) { return NULL; }\n'
            'napi_value Sub(napi_env env, napi_callback_info info) { return NULL; }\n'
            'napi_value Init(napi_env env, napi_value exports) {\n'
            '    napi_create_function(env, "add", NAPI_AUTO_LENGTH, Add, NULL, &fn1);\n'
            '    napi_create_function(env, "subtract", NAPI_AUTO_LENGTH, Sub, NULL, &fn2);\n'
            '    return exports;\n'
            '}\n'
        )

        c_add = _make_c_symbol("Add", path=str(c_file), start_line=2, end_line=2)
        c_sub = _make_c_symbol("Sub", path=str(c_file), start_line=3, end_line=3)
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        edge1 = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:add:unresolved",
            edge_type="calls",
            line=3,
            evidence_type="function_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )
        edge2 = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:subtract:unresolved",
            edge_type="calls",
            line=4,
            evidence_type="function_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[c_add, c_sub],
            edges=[edge1, edge2],
        )

        assert len(result.edges) == 2
        dst_ids = {e.dst for e in result.edges}
        assert c_add.id in dst_ids
        assert c_sub.id in dst_ids

    def test_relative_path_resolved_to_repo_root(self, tmp_path: Path) -> None:
        """Relative paths in C/C++ symbols are resolved relative to repo_root."""
        from hypergumbo_core.linkers.napi import link_napi

        c_file = tmp_path / "addon.c"
        c_file.write_text(
            '#include <node_api.h>\n'
            'napi_value Add(napi_env env, napi_callback_info info) { return NULL; }\n'
            'napi_value Init(napi_env env, napi_value exports) {\n'
            '    napi_create_function(env, "add", NAPI_AUTO_LENGTH, Add, NULL, &fn);\n'
            '    return exports;\n'
            '}\n'
        )

        # Symbol with relative path (not absolute)
        c_func = _make_c_symbol("Add", path="addon.c")
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:add:unresolved",
            edge_type="calls",
            line=3,
            evidence_type="function_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[c_func],
            edges=[call_edge],
        )

        assert len(result.edges) == 1

    def test_confidence_level(self, tmp_path: Path) -> None:
        """N-API bridge edges have appropriate confidence."""
        from hypergumbo_core.linkers.napi import link_napi

        c_file = tmp_path / "addon.c"
        c_file.write_text(
            '#include <node_api.h>\n'
            'napi_value Add(napi_env env, napi_callback_info info) { return NULL; }\n'
            'napi_value Init(napi_env env, napi_value exports) {\n'
            '    napi_create_function(env, "add", NAPI_AUTO_LENGTH, Add, NULL, &fn);\n'
            '    return exports;\n'
            '}\n'
        )

        c_func = _make_c_symbol("Add", path=str(c_file))
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:add:unresolved",
            edge_type="calls",
            line=3,
            evidence_type="function_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[c_func],
            edges=[call_edge],
        )

        assert len(result.edges) == 1
        assert result.edges[0].confidence >= 0.80

    def test_typescript_symbols_also_linked(self, tmp_path: Path) -> None:
        """TypeScript unresolved calls are also resolved."""
        from hypergumbo_core.linkers.napi import link_napi

        c_file = tmp_path / "addon.c"
        c_file.write_text(
            '#include <node_api.h>\n'
            'napi_value Hash(napi_env env, napi_callback_info info) { return NULL; }\n'
            'napi_value Init(napi_env env, napi_value exports) {\n'
            '    napi_create_function(env, "hash", NAPI_AUTO_LENGTH, Hash, NULL, &fn);\n'
            '    return exports;\n'
            '}\n'
        )

        c_func = _make_c_symbol("Hash", path=str(c_file))
        ts_sym = Symbol(
            id="typescript:app.ts:1-5:app:module",
            name="app",
            kind="module",
            language="typescript",
            path="app.ts",
            span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
            origin="ts",
            origin_run_id=AnalysisRun.create(pass_id="test", version="test").execution_id,
        )

        call_edge = Edge.create(
            src=ts_sym.id,
            dst="typescript:app.ts:0-0:hash:unresolved",
            edge_type="calls",
            line=3,
            evidence_type="function_call",
            confidence=0.50,
            origin="ts",

            origin_run_id="test",
        )

        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[ts_sym],
            c_cpp_symbols=[c_func],
            edges=[call_edge],
        )

        assert len(result.edges) == 1
        assert result.edges[0].edge_type == "calls"


class TestNAPILinkerRegistry:
    """Tests for N-API linker registry integration."""

    @pytest.fixture(autouse=True)
    def ensure_napi_registered(self) -> None:
        """Ensure N-API linker is registered before each test."""
        import importlib
        import hypergumbo_core.linkers.napi as napi_module
        importlib.reload(napi_module)

    def test_napi_linker_registered(self) -> None:
        """N-API linker is registered in the linker registry."""
        from hypergumbo_core.linkers.registry import get_linker

        linker = get_linker("napi-linker")
        assert linker is not None
        assert linker.name == "napi-linker"

    def test_napi_linker_has_requirements(self) -> None:
        """N-API linker declares its requirements."""
        from hypergumbo_core.linkers.registry import get_linker

        linker = get_linker("napi-linker")
        assert linker is not None
        assert len(linker.requirements) >= 2

        req_names = [r.name for r in linker.requirements]
        assert "js_ts_files" in req_names
        assert "c_cpp_functions" in req_names

    def test_napi_linker_activation(self) -> None:
        """N-API linker activates for js+c, js+cpp, typescript+c, typescript+cpp pairs."""
        from hypergumbo_core.linkers.registry import get_linker

        linker = get_linker("napi-linker")
        assert linker is not None

        assert linker.activation.should_run(set(), {"javascript", "c"})
        assert linker.activation.should_run(set(), {"javascript", "cpp"})
        assert linker.activation.should_run(set(), {"typescript", "c"})
        assert linker.activation.should_run(set(), {"typescript", "cpp"})
        assert not linker.activation.should_run(set(), {"javascript"})
        assert not linker.activation.should_run(set(), {"c"})

    def test_napi_requirements_met(self) -> None:
        """N-API requirements report as met when matching data exists."""
        from hypergumbo_core.linkers.registry import check_linker_requirements

        js_func = _make_js_symbol("app", kind="module", path="index.js")
        c_func = _make_c_symbol("Add", path="addon.c")

        ctx = LinkerContext(
            repo_root=Path("/test"),
            symbols=[js_func, c_func],
            edges=[],
        )

        diagnostics = check_linker_requirements(ctx)
        napi_diag = next((d for d in diagnostics if d.linker_name == "napi-linker"), None)
        assert napi_diag is not None
        assert napi_diag.all_met is True

    def test_napi_requirements_unmet_no_native(self) -> None:
        """N-API requirements unmet when no C/C++ functions exist."""
        from hypergumbo_core.linkers.registry import check_linker_requirements

        js_func = _make_js_symbol("app", kind="module", path="index.js")

        ctx = LinkerContext(
            repo_root=Path("/test"),
            symbols=[js_func],
            edges=[],
        )

        diagnostics = check_linker_requirements(ctx)
        napi_diag = next((d for d in diagnostics if d.linker_name == "napi-linker"), None)
        assert napi_diag is not None
        assert napi_diag.all_met is False

    def test_napi_linker_via_registry_dispatch(self, tmp_path: Path) -> None:
        """N-API linker works via registry dispatch."""
        from hypergumbo_core.linkers.registry import run_linker

        c_file = tmp_path / "addon.c"
        c_file.write_text(
            '#include <node_api.h>\n'
            'napi_value Add(napi_env env, napi_callback_info info) { return NULL; }\n'
            'napi_value Init(napi_env env, napi_value exports) {\n'
            '    napi_create_function(env, "add", NAPI_AUTO_LENGTH, Add, NULL, &fn);\n'
            '    return exports;\n'
            '}\n'
        )

        c_func = _make_c_symbol("Add", path=str(c_file))
        js_sym = _make_js_symbol("app", kind="module", path="index.js")

        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:add:unresolved",
            edge_type="calls",
            line=3,
            evidence_type="function_call",
            confidence=0.50,
            origin="js",

            origin_run_id="test",
        )

        ctx = LinkerContext(
            repo_root=tmp_path,
            symbols=[js_sym, c_func],
            edges=[call_edge],
        )

        result = run_linker("napi-linker", ctx)

        assert len(result.edges) == 1
        assert result.edges[0].edge_type == "calls"


# ---------------------------------------------------------------------------
# INV-zuhub property tests: napi cross-file collision fallback (WI-ruzin PR1)
# ---------------------------------------------------------------------------


class TestInvZuhubNapiFallback:
    """INV-zuhub item 1, calls family — napi cross-file symbol collision."""

    def test_single_c_match_keeps_high_confidence(self, tmp_path: Path) -> None:
        from hypergumbo_core.linkers.napi import link_napi

        c_file = tmp_path / "addon.c"
        c_file.write_text(
            '#include <node_api.h>\n'
            'napi_value Add(napi_env env, napi_callback_info info) {\n'
            '    return NULL;\n'
            '}\n'
            'napi_value Init(napi_env env, napi_value exports) {\n'
            '    napi_value fn;\n'
            '    napi_create_function(env, "add", NAPI_AUTO_LENGTH, Add, NULL, &fn);\n'
            '    napi_set_named_property(env, exports, "add", fn);\n'
            '    return exports;\n'
            '}\n'
        )
        c_func = _make_c_symbol("Add", path=str(c_file), start_line=2, end_line=4)
        js_sym = _make_js_symbol("app", kind="module", path="index.js")
        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:add:unresolved",
            edge_type="calls", line=3, evidence_type="function_call",
            confidence=0.50, origin="js",

            origin_run_id="test",
        )
        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym], c_cpp_symbols=[c_func], edges=[call_edge],
        )
        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.confidence == 0.85
        assert (edge.meta or {}).get("disambiguation_fallback") is not True

    def test_registering_files_own_function_wins_a_name_collision(
        self, tmp_path: Path,
    ) -> None:
        """WI-supar (the ruby_ffi mechanism): a registration names the function
        its own file defines; another file's same-named function is not it."""
        from hypergumbo_core.linkers.napi import link_napi

        (tmp_path / "addon.c").write_text(
            "static napi_value Add(napi_env env, napi_callback_info info) {\n"
            "    return NULL;\n"
            "}\n"
            "napi_value Init(napi_env env, napi_value exports) {\n"
            "    napi_value fn;\n"
            '    napi_create_function(env, "add", NAPI_AUTO_LENGTH, Add, NULL, &fn);\n'
            "    return exports;\n"
            "}\n"
        )
        own = _make_c_symbol("Add", path="addon.c", start_line=1, end_line=3)
        other = _make_c_symbol("Add", path="aaa_other.c", start_line=1, end_line=3)
        call_edge = Edge.create(
            src="javascript:index.js:1-3:main:function",
            dst="javascript:index.js:0-0:add:unresolved",
            edge_type="calls", line=2, evidence_type="function_call",
            confidence=0.50, origin="js", origin_run_id="test",
        )

        result = link_napi(tmp_path, [], [other, own], [call_edge])

        assert [(e.dst, e.confidence) for e in result.edges] == [(own.id, 0.85)]
        assert "disambiguation_fallback" not in result.edges[0].meta

    def test_export_with_no_matching_c_symbol_skipped(self, tmp_path: Path) -> None:
        """When a napi_export macro references a C function name that has no
        in-tree symbol, the export is silently skipped (no edge emitted).
        Covers the ``if not candidates: continue`` defensive branch.
        """
        from hypergumbo_core.linkers.napi import link_napi

        c_file = tmp_path / "addon.c"
        c_file.write_text(
            '#include <node_api.h>\n'
            'napi_value Init(napi_env env, napi_value exports) {\n'
            '    napi_value fn;\n'
            '    napi_create_function(env, "missing", NAPI_AUTO_LENGTH, MissingFn, NULL, &fn);\n'
            '    return exports;\n'
            '}\n'
        )
        # Only Init has a symbol; MissingFn is not in the symbol table.
        c_init = _make_c_symbol(
            "Init", path=str(c_file), start_line=2, end_line=6,
        )
        js_sym = _make_js_symbol("app", kind="module", path="index.js")
        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym], c_cpp_symbols=[c_init], edges=[],
        )
        assert result.edges == []

    def test_multiple_c_matches_emit_fallback_edge(self, tmp_path: Path) -> None:
        from hypergumbo_core.linkers.napi import link_napi

        c_file = tmp_path / "addon.c"
        c_file.write_text(
            '#include <node_api.h>\n'
            'napi_value Add(napi_env env, napi_callback_info info) {\n'
            '    return NULL;\n'
            '}\n'
            'napi_value Init(napi_env env, napi_value exports) {\n'
            '    napi_value fn;\n'
            '    napi_create_function(env, "add", NAPI_AUTO_LENGTH, Add, NULL, &fn);\n'
            '    napi_set_named_property(env, exports, "add", fn);\n'
            '    return exports;\n'
            '}\n'
        )
        # Two C functions both named ``Add`` in two OTHER files: the
        # registering file defines none, so which one it reaches is unknown.
        c_func_a = _make_c_symbol(
            "Add", path="add_a.c", start_line=2, end_line=4,
        )
        c_func_b = _make_c_symbol(
            "Add", path="other.c", start_line=10, end_line=15,
        )
        c_init = _make_c_symbol("Init", path=str(c_file), start_line=5, end_line=10)
        js_sym = _make_js_symbol("app", kind="module", path="index.js")
        call_edge = Edge.create(
            src=js_sym.id,
            dst="javascript:index.js:0-0:add:unresolved",
            edge_type="calls", line=3, evidence_type="function_call",
            confidence=0.50, origin="js",

            origin_run_id="test",
        )
        result = link_napi(
            repo_root=tmp_path,
            js_symbols=[js_sym],
            c_cpp_symbols=[c_func_a, c_func_b, c_init],
            edges=[call_edge],
        )
        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.dst == c_func_a.id  # the lowest id of the two
        assert edge.confidence <= 0.5
        assert edge.meta is not None
        assert edge.meta.get("disambiguation_fallback") is True
        assert edge.meta.get("bridge_kind") == "napi"


class TestNapiNameRegisteredTwice:
    """WI-rumuv: a JS name registered in several C files keeps every binding.

    The export map was keyed by JS name, last writer wins, over C files taken
    from a ``set``: which C function the JS call reached followed the hash
    salt, and the other registrations were never linked.
    """

    @staticmethod
    def _registration(stem: str, js_name: str = "hello") -> str:
        return (
            f"static napi_value impl_{stem}(napi_env env, napi_callback_info i) {{\n"
            "    return NULL;\n"
            "}\n"
            "napi_value Init(napi_env env, napi_value exports) {\n"
            "    napi_value fn;\n"
            f'    napi_create_function(env, "{js_name}", NAPI_AUTO_LENGTH, impl_{stem}, NULL, &fn);\n'
            "    return exports;\n"
            "}\n"
        )

    @staticmethod
    def _call(name: str = "hello") -> Edge:
        return Edge.create(
            src="javascript:index.js:1-3:main:function",
            dst=f"javascript:index.js:0-0:{name}:unresolved",
            edge_type="calls", line=2, evidence_type="function_call",
            confidence=0.50, origin="js", origin_run_id="test",
        )

    def test_two_files_two_functions_two_downgraded_edges(self, tmp_path: Path) -> None:
        from hypergumbo_core.linkers.napi import link_napi

        c_syms = []
        for stem in ("b", "a"):
            (tmp_path / f"{stem}.c").write_text(self._registration(stem))
            c_syms.append(_make_c_symbol(f"impl_{stem}", path=f"{stem}.c", start_line=1, end_line=3))

        result = link_napi(tmp_path, [], c_syms, [self._call()])

        # Reach: both registered functions are linked, in file order.
        assert [e.dst for e in result.edges] == [
            "c:a.c:1-3:impl_a:function", "c:b.c:1-3:impl_b:function",
        ]
        for edge in result.edges:
            assert edge.src == "javascript:index.js:1-3:main:function"
            assert edge.confidence == 0.5
            assert edge.meta["disambiguation_fallback"] is True

    def test_one_function_registered_twice_is_one_edge_at_full_confidence(
        self, tmp_path: Path,
    ) -> None:
        """Control: two registrations of ONE function decide nothing."""
        from hypergumbo_core.linkers.napi import link_napi

        (tmp_path / "a.c").write_text(self._registration("a") + self._registration("a"))
        c_syms = [_make_c_symbol("impl_a", path="a.c", start_line=1, end_line=3)]

        result = link_napi(tmp_path, [], c_syms, [self._call()])

        assert [e.dst for e in result.edges] == ["c:a.c:1-3:impl_a:function"]
        assert result.edges[0].confidence == 0.85
        assert "disambiguation_fallback" not in result.edges[0].meta

    def test_other_names_are_not_downgraded(self, tmp_path: Path) -> None:
        """Control: ``hello`` registered twice leaves ``bye`` at full confidence."""
        from hypergumbo_core.linkers.napi import link_napi

        (tmp_path / "a.c").write_text(self._registration("a"))
        (tmp_path / "b.c").write_text(self._registration("b"))
        (tmp_path / "c.c").write_text(self._registration("c", js_name="bye"))
        c_syms = [
            _make_c_symbol(f"impl_{s}", path=f"{s}.c", start_line=1, end_line=3)
            for s in ("a", "b", "c")
        ]

        result = link_napi(tmp_path, [], c_syms, [self._call("bye")])

        assert [(e.dst, e.confidence) for e in result.edges] == [
            ("c:c.c:1-3:impl_c:function", 0.85),
        ]


def test_every_scan_pattern_needs_one_of_the_scan_needles():
    """A file holding no ``_SCAN_NEEDLES`` entry is not parsed for masking,
    so every pattern the scan runs must contain one of them literally."""
    from hypergumbo_core.linkers import napi

    scan = napi._scan_c_cpp_file_for_napi_exports
    patterns = [
        getattr(napi, name) for name in scan.__code__.co_names
        if name.endswith("_RE")
    ]
    assert len(patterns) == 8
    for pattern in patterns:
        assert any(needle in pattern.pattern for needle in napi._SCAN_NEEDLES), (
            pattern.pattern
        )


def test_file_without_a_needle_scans_to_nothing(tmp_path: Path):
    from hypergumbo_core.linkers.napi import _scan_c_cpp_file_for_napi_exports

    f = tmp_path / "plain.cc"
    f.write_text('void Init(Env env) { exports.Set("x", Fn); }\n')
    assert _scan_c_cpp_file_for_napi_exports(f) == []
