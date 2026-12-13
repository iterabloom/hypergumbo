# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Erlang language analyzer.

Erlang is a functional, concurrent programming language designed for
telecommunications and distributed systems. It runs on the BEAM VM.

Key constructs: -module, fun_decl, -record, -behaviour, -export.

Test strategy:
- Module detection (-module)
- Function detection with arity
- Record detection
- Macro detection
- Behaviour implementation
- Function calls (local and remote)
- Import statements
"""

from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_lang_common import erlang as erlang_module
from hypergumbo_lang_common.erlang import analyze_erlang, is_erlang_tree_sitter_available


def make_erl_file(tmp: Path, name: str, content: str) -> Path:
    """Create a .erl file for testing."""
    f = tmp / name
    f.write_text(content, encoding="utf-8")
    return f


class TestErlangAnalyzer:
    """Test Erlang symbol and edge detection."""

    def test_detects_module(self, tmp_path: Path) -> None:
        """Detect module definitions."""
        make_erl_file(
            tmp_path,
            "myapp.erl",
            """
-module(myapp).
-export([start/0]).

start() ->
    ok.
""",
        )
        result = analyze_erlang(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "myapp" in names

        mod = next(s for s in result.symbols if s.name == "myapp")
        assert mod.kind == "module"
        assert mod.language == "erlang"

    def test_detects_functions_with_arity(self, tmp_path: Path) -> None:
        """Detect function definitions with arity."""
        make_erl_file(
            tmp_path,
            "math.erl",
            """
-module(math).
-export([add/2, double/1]).

add(A, B) ->
    A + B.

double(X) ->
    X * 2.
""",
        )
        result = analyze_erlang(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "add/2" in names
        assert "double/1" in names

        add = next(s for s in result.symbols if s.name == "add/2")
        assert add.kind == "function"
        assert add.meta is not None
        assert add.meta.get("arity") == 2

    def test_detects_records(self, tmp_path: Path) -> None:
        """Detect record definitions."""
        make_erl_file(
            tmp_path,
            "models.erl",
            """
-module(models).

-record(user, {name, email, age}).
-record(product, {id, title, price}).
""",
        )
        result = analyze_erlang(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "user" in names
        assert "product" in names

        user = next(s for s in result.symbols if s.name == "user")
        assert user.kind == "record"

    def test_detects_macros(self, tmp_path: Path) -> None:
        """Detect macro definitions."""
        make_erl_file(
            tmp_path,
            "constants.erl",
            """
-module(constants).

-define(PI, 3.14159).
-define(MAX_SIZE, 1024).
""",
        )
        result = analyze_erlang(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "PI" in names
        assert "MAX_SIZE" in names

        pi = next(s for s in result.symbols if s.name == "PI")
        assert pi.kind == "macro"

    def test_detects_type_alias(self, tmp_path: Path) -> None:
        """Detect type alias definitions."""
        make_erl_file(
            tmp_path,
            "types.erl",
            """
-module(types).

-type user() :: #{name := binary(), age := integer()}.
-type response() :: {ok, term()} | {error, term()}.
""",
        )
        result = analyze_erlang(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "user" in names
        assert "response" in names

        user = next(s for s in result.symbols if s.name == "user")
        assert user.kind == "type"

    def test_detects_import(self, tmp_path: Path) -> None:
        """Detect import statements as import edges."""
        make_erl_file(
            tmp_path,
            "app.erl",
            """
-module(app).
-import(lists, [map/2, filter/2]).
-import(io, [format/2]).

-export([run/0]).

run() ->
    ok.
""",
        )
        result = analyze_erlang(tmp_path)
        assert not result.skipped

        imports = [e for e in result.edges if e.edge_type == "imports"]
        assert len(imports) >= 2

        # Should have imports for lists and io
        import_dsts = [e.dst for e in imports]
        assert any("lists" in dst for dst in import_dsts)
        assert any("io" in dst for dst in import_dsts)

    def test_detects_behaviour(self, tmp_path: Path) -> None:
        """Detect behaviour implementation as import edge."""
        make_erl_file(
            tmp_path,
            "server.erl",
            """
-module(server).
-behaviour(gen_server).

-export([init/1]).

init([]) ->
    {ok, #{}}.
""",
        )
        result = analyze_erlang(tmp_path)
        assert not result.skipped

        imports = [e for e in result.edges if e.edge_type == "imports"]
        assert len(imports) >= 1

        # Should have import to gen_server
        import_dsts = [e.dst for e in imports]
        assert any("gen_server" in dst for dst in import_dsts)

    def test_detects_local_function_calls(self, tmp_path: Path) -> None:
        """Detect local function call edges."""
        make_erl_file(
            tmp_path,
            "app.erl",
            """
-module(app).
-export([main/0, helper/1]).

helper(X) ->
    X * 2.

main() ->
    helper(21).
""",
        )
        result = analyze_erlang(tmp_path)
        assert not result.skipped

        edges = result.edges
        call_edges = [e for e in edges if e.edge_type == "calls"]
        assert len(call_edges) >= 1

        # main should call helper
        main_sym = next(s for s in result.symbols if s.name == "main/0")
        helper_sym = next(s for s in result.symbols if s.name == "helper/1")
        edge_pairs = [(e.src, e.dst) for e in call_edges]
        assert (main_sym.id, helper_sym.id) in edge_pairs

    def test_detects_remote_function_calls(self, tmp_path: Path) -> None:
        """Detect remote function calls (module:function)."""
        # First module
        make_erl_file(
            tmp_path,
            "utils.erl",
            """
-module(utils).
-export([double/1]).

double(X) ->
    X * 2.
""",
        )
        # Second module calling first
        make_erl_file(
            tmp_path,
            "app.erl",
            """
-module(app).
-export([quadruple/1]).

quadruple(X) ->
    utils:double(utils:double(X)).
""",
        )
        result = analyze_erlang(tmp_path)
        assert not result.skipped

        # quadruple calls utils:double/1. The analyzer reports it with the
        # module the call writes and the callee spelled with its arity, and
        # hands over the module's file in app.erl's table: the shared linker
        # binds it (ADR-0064; test_erlang_call_facts.py runs the pipeline).
        quad_sym = next(s for s in result.symbols if s.name == "quadruple/1")
        stubs = [
            e for e in result.edges
            if e.edge_type == "calls" and e.src == quad_sym.id and not e.is_resolved
        ]
        assert {(e.dst, e.meta["qualifier"], e.meta["argument_count"]) for e in stubs} == {
            ("erlang:utils:0-0:double/1:unresolved", "utils", 1),
        }
        assert result.import_scopes["app.erl"].namespace("utils") == "utils.erl"

    def test_handles_empty_file(self, tmp_path: Path) -> None:
        """Handle empty Erlang file gracefully."""
        make_erl_file(tmp_path, "empty.erl", "")
        result = analyze_erlang(tmp_path)
        assert not result.skipped

    def test_handles_syntax_error(self, tmp_path: Path) -> None:
        """Handle files with syntax errors gracefully."""
        make_erl_file(tmp_path, "bad.erl", "-module(bad.\n-export([")
        result = analyze_erlang(tmp_path)
        # Should not crash, may produce partial results
        assert result is not None

    def test_handles_header_files(self, tmp_path: Path) -> None:
        """Handle .hrl header files."""
        make_erl_file(
            tmp_path,
            "records.hrl",
            """
-record(config, {host, port, timeout}).
""",
        )
        result = analyze_erlang(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "config" in names

    def test_multiple_function_clauses(self, tmp_path: Path) -> None:
        """Multiple clauses of same function/arity produce exactly one symbol.

        Tree-sitter Erlang grammar emits separate fun_decl nodes per clause.
        The analyzer must coalesce them into a single symbol whose span covers
        all clauses (first clause start_line to last clause end_line).
        """
        make_erl_file(
            tmp_path,
            "fib.erl",
            """
-module(fib).
-export([fib/1]).

fib(0) -> 0;
fib(1) -> 1;
fib(N) -> fib(N-1) + fib(N-2).
""",
        )
        result = analyze_erlang(tmp_path)
        assert not result.skipped

        # Exactly one symbol for fib/1 (not 3 separate clause nodes)
        funcs = [s for s in result.symbols if s.kind == "function"]
        fib_funcs = [f for f in funcs if f.name == "fib/1"]
        assert len(fib_funcs) == 1, (
            f"Expected 1 fib/1 symbol, got {len(fib_funcs)}: "
            f"{[f.id for f in fib_funcs]}"
        )

        # Span covers all 3 clauses
        fib = fib_funcs[0]
        assert fib.span is not None
        # First clause starts at "fib(0)" line, last clause ends at "fib(N)" line
        assert fib.span.end_line > fib.span.start_line

    def test_multi_clause_coalesce_with_calls(self, tmp_path: Path) -> None:
        """Calls from any clause of a multi-clause function create valid edges."""
        make_erl_file(
            tmp_path,
            "dispatch.erl",
            """
-module(dispatch).
-export([handle/1, process_a/0, process_b/0]).

handle(a) -> process_a();
handle(b) -> process_b();
handle(_) -> error.

process_a() -> ok.
process_b() -> ok.
""",
        )
        result = analyze_erlang(tmp_path)
        assert not result.skipped

        # handle/1 should be exactly one symbol
        handle_syms = [s for s in result.symbols
                       if s.kind == "function" and s.name == "handle/1"]
        assert len(handle_syms) == 1

        # Calls from handle to process_a and process_b should exist
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        handle_calls = [e for e in call_edges if "handle" in e.src]
        dst_names = {e.dst.split(":")[-2] for e in handle_calls}
        assert "process_a/0" in dst_names, f"Expected process_a call, got {dst_names}"
        assert "process_b/0" in dst_names, f"Expected process_b call, got {dst_names}"

    def test_skipped_when_unavailable(self, tmp_path: Path) -> None:
        """Analysis skips gracefully when tree-sitter unavailable."""
        make_erl_file(tmp_path, "test.erl", "-module(test).")

        with patch.object(
            erlang_module._analyzer,
            "_check_grammar_available",
            return_value=False,
        ):
            with pytest.warns(UserWarning, match="erlang analysis skipped"):
                result = erlang_module.analyze_erlang(tmp_path)

        assert result.skipped is True
        assert "not available" in result.skip_reason


class TestErlangSignatureExtraction:
    """Tests for Erlang function signature extraction."""

    def test_positional_params(self, tmp_path: Path) -> None:
        """Extracts signature with positional parameters."""
        make_erl_file(
            tmp_path,
            "calc.erl",
            """
-module(calc).
-export([add/2]).

add(X, Y) ->
    X + Y.
""",
        )
        result = analyze_erlang(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and "add" in s.name]
        assert len(funcs) == 1
        assert funcs[0].signature == "(X, Y)"

    def test_no_params_function(self, tmp_path: Path) -> None:
        """Extracts signature for function with no parameters."""
        make_erl_file(
            tmp_path,
            "simple.erl",
            """
-module(simple).
-export([answer/0]).

answer() ->
    42.
""",
        )
        result = analyze_erlang(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and "answer" in s.name]
        assert len(funcs) == 1
        assert funcs[0].signature == "()"

    def test_pattern_matching_params(self, tmp_path: Path) -> None:
        """Extracts signature with pattern matching in parameters."""
        make_erl_file(
            tmp_path,
            "pattern.erl",
            """
-module(pattern).
-export([greet/1]).

greet({name, Name}) ->
    io:format("Hello ~s~n", [Name]).
""",
        )
        result = analyze_erlang(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and "greet" in s.name]
        assert len(funcs) == 1
        assert funcs[0].signature == "({name, Name})"


class TestErlangImportAliases:
    """Tests for Erlang import alias tracking (ADR-0007)."""

    def test_extracts_import_aliases(self, tmp_path: Path) -> None:
        """-import statements land in the file's table, name AND arity.

        A module the tree does not declare is recorded under its atom, which
        names no file of the tree (ADR-0064: the table replaced the alias
        dict of ADR-0007).
        """
        (tmp_path / "test.erl").write_text(
            "-module(test).\n-import(lists, [map/2, filter/2]).\n-import(string, [join/2]).\n"
        )
        scope = analyze_erlang(tmp_path).import_scopes["test.erl"]

        assert (scope.named("map/2").module, scope.named("map/2").name) == ("lists", "map/2")
        assert scope.named("filter/2").module == "lists"
        assert scope.named("join/2").module == "string"
        assert scope.named("map") is None

    def test_import_alias_used_for_path_hint(self, tmp_path: Path) -> None:
        """Imported functions use module as path_hint for resolution."""
        # Module with a function
        make_erl_file(
            tmp_path,
            "myutils.erl",
            """
-module(myutils).
-export([process/1]).

process(X) ->
    X * 2.
""",
        )
        # Module that imports and calls it without module prefix
        make_erl_file(
            tmp_path,
            "app.erl",
            """
-module(app).
-import(myutils, [process/1]).
-export([run/1]).

run(X) ->
    process(X).
""",
        )

        result = analyze_erlang(tmp_path)
        assert not result.skipped

        # The analyzer does not bind an imported call: it reports process/1
        # with no fact, and app.erl's table names process/1 in myutils.erl,
        # through which the shared linker binds it (test_erlang_call_facts.py).
        run_sym = next(s for s in result.symbols if s.name == "run/1")
        stubs = [
            e for e in result.edges
            if e.edge_type == "calls" and e.src == run_sym.id and not e.is_resolved
        ]
        assert [(e.dst, e.meta.get("qualifier")) for e in stubs] == [
            ("erlang:external:0-0:process/1:unresolved", None),
        ]
        bound = result.import_scopes["app.erl"].named("process/1")
        assert (bound.module, bound.name) == ("myutils.erl", "process/1")


class TestIsErlangTreeSitterAvailable:
    """Tests for is_erlang_tree_sitter_available function."""

    def test_returns_true_when_available(self) -> None:
        """Returns True when tree-sitter-language-pack is installed."""
        assert is_erlang_tree_sitter_available() is True

    def test_returns_false_when_unavailable(self) -> None:
        """Returns False when tree-sitter-language-pack is not installed."""
        with patch.object(
            erlang_module._analyzer,
            "_check_grammar_available",
            return_value=False,
        ):
            assert is_erlang_tree_sitter_available() is False


class TestErlangBehaviourCallbacks:
    """Tests for OTP behaviour callback edge creation.

    When a module declares -behaviour(gen_server), the OTP framework invokes
    callback functions like init/1, handle_call/3, etc. The analyzer creates
    invokes_callback edges from the module to each implemented callback,
    making the OTP contract visible in the graph.
    """

    def test_gen_server_callbacks_detected(self, tmp_path: Path) -> None:
        """gen_server callbacks get invokes_callback edges."""
        make_erl_file(
            tmp_path,
            "my_server.erl",
            """
-module(my_server).
-behaviour(gen_server).

-export([init/1, handle_call/3, handle_cast/2]).

init([]) ->
    {ok, #{}}.

handle_call(Request, _From, State) ->
    {reply, ok, State}.

handle_cast(_Msg, State) ->
    {noreply, State}.
""",
        )
        result = analyze_erlang(tmp_path)
        assert not result.skipped

        callback_edges = [e for e in result.edges if e.edge_type == "dispatches_to" and (e.meta or {}).get("mechanism") == "callback"]
        assert len(callback_edges) == 3

        callback_dsts = {e.dst for e in callback_edges}
        func_syms = {s.id: s for s in result.symbols if s.kind == "function"}
        callback_names = {func_syms[dst].name for dst in callback_dsts if dst in func_syms}
        assert "init/1" in callback_names
        assert "handle_call/3" in callback_names
        assert "handle_cast/2" in callback_names

        # All edges should come from the module symbol
        module_sym = next(s for s in result.symbols if s.kind == "module")
        for e in callback_edges:
            assert e.src == module_sym.id
            assert e.confidence == 0.90

    def test_supervisor_init_callback(self, tmp_path: Path) -> None:
        """supervisor behaviour creates callback edge for init/1."""
        make_erl_file(
            tmp_path,
            "my_sup.erl",
            """
-module(my_sup).
-behaviour(supervisor).

-export([init/1]).

init([]) ->
    {ok, {{one_for_one, 5, 10}, []}}.
""",
        )
        result = analyze_erlang(tmp_path)

        callback_edges = [e for e in result.edges if e.edge_type == "dispatches_to" and (e.meta or {}).get("mechanism") == "callback"]
        assert len(callback_edges) == 1
        func_syms = {s.id: s for s in result.symbols if s.kind == "function"}
        assert func_syms[callback_edges[0].dst].name == "init/1"

    def test_unimplemented_callbacks_skipped(self, tmp_path: Path) -> None:
        """Only implemented callbacks get edges; missing ones are skipped."""
        make_erl_file(
            tmp_path,
            "partial_server.erl",
            """
-module(partial_server).
-behaviour(gen_server).

-export([init/1]).

init([]) ->
    {ok, #{}}.
""",
        )
        result = analyze_erlang(tmp_path)

        # Only init/1 is implemented, others are not
        callback_edges = [e for e in result.edges if e.edge_type == "dispatches_to" and (e.meta or {}).get("mechanism") == "callback"]
        assert len(callback_edges) == 1

    def test_unknown_behaviour_no_callbacks(self, tmp_path: Path) -> None:
        """Unknown behaviour names don't produce callback edges."""
        make_erl_file(
            tmp_path,
            "custom.erl",
            """
-module(custom).
-behaviour(my_custom_behaviour).

-export([init/1]).

init([]) ->
    ok.
""",
        )
        result = analyze_erlang(tmp_path)

        callback_edges = [e for e in result.edges if e.edge_type == "dispatches_to" and (e.meta or {}).get("mechanism") == "callback"]
        assert len(callback_edges) == 0

    def test_imports_edge_still_created(self, tmp_path: Path) -> None:
        """Behaviour import edge coexists with callback edges."""
        make_erl_file(
            tmp_path,
            "both.erl",
            """
-module(both).
-behaviour(gen_server).

-export([init/1]).

init([]) ->
    {ok, #{}}.
""",
        )
        result = analyze_erlang(tmp_path)

        import_edges = [e for e in result.edges if e.edge_type == "imports"]
        callback_edges = [e for e in result.edges if e.edge_type == "dispatches_to" and (e.meta or {}).get("mechanism") == "callback"]

        # Both import and callback edges should exist
        assert any("gen_server" in e.dst for e in import_edges)
        assert len(callback_edges) == 1


class TestErlangDocstrings:
    """Tests for Erlang comment extraction via populate_docstrings_from_tree."""

    def test_percent_comment_on_function(self, tmp_path: Path) -> None:
        """Extracts %% comment preceding a function."""
        make_erl_file(
            tmp_path,
            "myapp.erl",
            "-module(myapp).\n"
            "-export([start/0]).\n"
            "%% Starts the application.\n"
            "start() -> ok.\n",
        )
        result = analyze_erlang(tmp_path)
        func = next(
            (s for s in result.symbols if "start" in s.name and s.kind == "function"),
            None,
        )
        assert func is not None
        assert func.docstring == "Starts the application."

    def test_percent_comment_on_module(self, tmp_path: Path) -> None:
        """Extracts %% comment preceding the module attribute."""
        make_erl_file(
            tmp_path,
            "myapp.erl",
            "%% Main application module.\n"
            "-module(myapp).\n"
            "-export([run/0]).\n"
            "run() -> ok.\n",
        )
        result = analyze_erlang(tmp_path)
        mod = next(
            (s for s in result.symbols if s.kind == "module"),
            None,
        )
        assert mod is not None
        assert mod.docstring == "Main application module."

    def test_no_comment_no_docstring(self, tmp_path: Path) -> None:
        """Function without preceding comment has no docstring."""
        make_erl_file(
            tmp_path,
            "myapp.erl",
            "-module(myapp).\n"
            "-export([run/0]).\n"
            "run() -> ok.\n",
        )
        result = analyze_erlang(tmp_path)
        func = next(
            (s for s in result.symbols if "run" in s.name and s.kind == "function"),
            None,
        )
        assert func is not None
        assert func.docstring is None

    def test_find_erlang_files(self, tmp_path: Path) -> None:
        """find_erlang_files yields .erl and .hrl files."""
        from hypergumbo_lang_common.erlang import find_erlang_files

        (tmp_path / "mod.erl").write_text("-module(mod).\n")
        (tmp_path / "hdr.hrl").write_text("-define(X, 1).\n")
        (tmp_path / "other.txt").write_text("not erlang\n")
        files = list(find_erlang_files(tmp_path))
        names = {f.name for f in files}
        assert "mod.erl" in names
        assert "hdr.hrl" in names
        assert "other.txt" not in names

    def test_local_call_resolves_by_base_name(self, tmp_path: Path) -> None:
        """Local calls resolve to same-file functions by base_name (without arity)."""
        (tmp_path / "my_module.erl").write_text(
            "-module(my_module).\n"
            "-export([run/0, helper/1]).\n"
            "run() -> helper(42).\n"
            "helper(X) -> X + 1.\n",
        )
        result = analyze_erlang(tmp_path)
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        # run/0 should call helper/1 via local resolution
        run_calls = [e for e in call_edges if "run" in e.src and "helper" in e.dst]
        assert len(run_calls) == 1

    def test_unresolved_local_call_no_crash(self, tmp_path: Path) -> None:
        """Calling a function that doesn't exist locally or globally doesn't crash."""
        (tmp_path / "caller.erl").write_text(
            "-module(caller).\n"
            "run() -> nonexistent_function(42).\n",
        )
        result = analyze_erlang(tmp_path)
        # Should not crash; the call is reported as an unresolved stub
        # (it made no edge at all before ADR-0064).
        call_edges = [e for e in result.edges if e.edge_type == "calls"
                      and "nonexistent" in e.dst]
        assert [(e.dst, e.is_resolved) for e in call_edges] == [
            ("erlang:external:0-0:nonexistent_function/1:unresolved", False),
        ]

    def test_unresolved_remote_call_creates_external_edge(self, tmp_path: Path) -> None:
        """Remote calls to external OTP modules create edges to synthetic nodes.

        This is critical for I/O boundary tagging: file:read_file, gen_tcp:send,
        ets:insert etc. are external to the analyzed repo but must produce edges
        so the I/O boundary tagger can match them.
        """
        (tmp_path / "my_io.erl").write_text(
            "-module(my_io).\n"
            "-export([read_config/1, send_data/2]).\n"
            "read_config(Path) -> file:read_file(Path).\n"
            "send_data(Socket, Data) -> gen_tcp:send(Socket, Data).\n",
        )
        result = analyze_erlang(tmp_path)
        call_edges = [e for e in result.edges if e.edge_type == "calls"]

        # External edges should have synthetic dst IDs
        ext_edges = [e for e in call_edges
                     if (e.evidence_type == "ast_call" and e.meta.get("call_construct") == "remote")]
        assert len(ext_edges) >= 2, (
            f"Expected >= 2 external edges, got {len(ext_edges)}: "
            f"{[(e.src, e.dst) for e in ext_edges]}"
        )

        # file:read_file edge
        file_edges = [e for e in ext_edges if "file" in e.dst and "read_file" in e.dst]
        assert len(file_edges) == 1
        assert file_edges[0].dst == "erlang:file:0-0:read_file:function"

        # gen_tcp:send edge
        tcp_edges = [e for e in ext_edges if "gen_tcp" in e.dst and "send" in e.dst]
        assert len(tcp_edges) == 1
        assert tcp_edges[0].dst == "erlang:gen_tcp:0-0:send:function"

        # Confidence is derived from the ast_call evidence type (was 0.70)
        assert all(e.confidence == 0.85 for e in ext_edges)


class TestErlangCyclomaticComplexity:
    """INV-loguk slice C: callable Erlang symbols carry non-null
    cyclomatic_complexity (aggregated across coalesced clauses) and
    line_span. Real-grammar verification of the erlang BRANCH_NODE_TYPES
    entry (cr_clause / if_clause / receive_after) + andalso/orelse short-circuit."""

    def test_multi_clause_function_aggregates_cc(self, tmp_path: Path) -> None:
        make_erl_file(tmp_path, "branchy.erl", """-module(branchy).
-export([classify/1, lookup/1]).

classify(X) when X > 0 ->
    case X of
        1 -> one;
        2 -> two;
        _ -> other
    end;
classify(X) ->
    if
        X =:= 0 -> zero;
        true -> dunno
    end.

lookup(K) ->
    A = (K > 1) andalso (K < 100),
    B = (K =:= 0) orelse (K =:= 50),
    receive
        ok -> done;
        stop -> halt
    end.
""")
        result = analyze_erlang(tmp_path)
        classify = next(s for s in result.symbols
                        if s.kind == "function" and s.name == "classify/1")
        # base 1 + clause1 case (3 arms) + clause2 if (2 arms) = 6
        assert classify.cyclomatic_complexity == 6
        assert classify.line_span is not None and classify.line_span >= 4
        lookup = next(s for s in result.symbols
                      if s.kind == "function" and s.name == "lookup/1")
        # base 1 + andalso + orelse + receive (2 arms) = 5
        assert lookup.cyclomatic_complexity == 5

    def test_straight_line_function_cc_is_one(self, tmp_path: Path) -> None:
        make_erl_file(tmp_path, "simple.erl", """-module(simple).
-export([id/1]).

id(X) -> X.
""")
        result = analyze_erlang(tmp_path)
        fn = next(s for s in result.symbols
                  if s.kind == "function" and s.name == "id/1")
        assert fn.cyclomatic_complexity == 1
        assert fn.line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path: Path) -> None:
        make_erl_file(tmp_path, "m.erl", """-module(m).
-export([f/1]).

-record(state, {count = 0}).

f(X) when X > 0 -> pos;
f(_) -> nonpos.
""")
        result = analyze_erlang(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function"]
        assert funcs
        for s in funcs:
            assert s.cyclomatic_complexity is not None, s.name
            assert s.line_span is not None, s.name
        # module / record / file (non-callable) keep null CC
        for s in result.symbols:
            if s.kind != "function":
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


class TestErlangShapeId:
    """A function's ``shape_id`` is hashed from the run of its clauses'
    ``fun_decl`` nodes, head and body; a ``-callback`` has no body and takes
    none (spec §6 ``shape_id``, WI-gifak)."""

    def test_clones_share_a_shape_and_another_body_does_not(self, tmp_path: Path) -> None:
        make_erl_file(tmp_path, "shapes.erl", (
            "-module(shapes).\n"
            "-callback area() -> integer().\n"
            "alpha(X) ->\n    if X > 10 -> 1;\n       true -> 2\n    end.\n"
            "beta(Y) ->\n    if Y > 20 -> 3;\n       true -> 4\n    end.\n"
            "gamma(Z) ->\n    case Z of\n        0 -> 0;\n        _ -> gamma(Z - 1)\n    end.\n"
            "one(0) -> 1;\none(N) -> N.\n"
            "two(0) -> 1.\n"
        ))
        result = analyze_erlang(tmp_path)
        by_name = {s.name: s for s in result.symbols if s.kind == "function"}
        for name in ("alpha/1", "beta/1", "gamma/1", "one/1", "two/1", "area/0"):
            assert name in by_name, name  # reach
        assert by_name["alpha/1"].shape_id is not None
        assert by_name["alpha/1"].shape_id == by_name["beta/1"].shape_id
        assert by_name["gamma/1"].shape_id != by_name["alpha/1"].shape_id
        # Every clause is in the shape: a second clause makes another one.
        assert by_name["one/1"].shape_id is not None
        assert by_name["one/1"].shape_id != by_name["two/1"].shape_id
        assert by_name["area/0"].shape_id is None
        module = next(s for s in result.symbols if s.kind == "module")
        assert module.shape_id is None
