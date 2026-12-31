# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the linkers.registry module."""

from pathlib import Path

import pytest

from hypergumbo_core.ir import AnalysisRun, Edge, Span, Symbol, _default_config_fingerprint
from hypergumbo_core.linkers.registry import (
    LinkerContext,
    LinkerRequirement,
    LinkerResult,
    _run_linker_with_cache,
    _stamp_config_fingerprint,
    _stamp_pass_version,
    check_linker_requirements,
    clear_registry,
    get_all_linkers,
    get_linker,
    list_registered,
    register_linker,
    run_all_linkers,
    run_linker,
)


@pytest.fixture(autouse=True)
def clean_registry():
    """Save, clear, and restore registry around each test.

    Tests in this file need a clean registry to test registration mechanics.
    But clearing globally would break other test files that depend on linkers
    registered at import time (e.g., test_vue_component_linker).
    """
    from hypergumbo_core.linkers.registry import _LINKER_REGISTRY

    saved = dict(_LINKER_REGISTRY)
    clear_registry()
    yield
    clear_registry()
    _LINKER_REGISTRY.update(saved)


class TestLinkerContext:
    """Tests for LinkerContext dataclass."""

    def test_defaults(self):
        """Default values are set correctly."""
        ctx = LinkerContext(repo_root=Path("/test"))
        assert ctx.repo_root == Path("/test")
        assert ctx.symbols == []
        assert ctx.edges == []
        assert ctx.captured_symbols == {}

    def test_custom_values(self):
        """Custom values can be set."""
        ctx = LinkerContext(
            repo_root=Path("/test"),
            symbols=["sym1"],  # type: ignore
            edges=["edge1"],  # type: ignore
            captured_symbols={"c": ["c_sym"]},  # type: ignore
        )
        assert ctx.symbols == ["sym1"]
        assert ctx.edges == ["edge1"]
        assert ctx.captured_symbols == {"c": ["c_sym"]}


class TestLinkerContextSymbolLookup:
    """Tests for LinkerContext symbol lookup methods."""

    def _make_symbol(
        self, name: str, lang: str = "go", kind: str = "function"
    ) -> Symbol:
        """Helper to create a symbol."""
        from hypergumbo_core.ir import Span, Symbol

        sym_id = f"{lang}:test.go:1-10:{name}:{kind}"
        return Symbol(
            id=sym_id,
            name=name,
            kind=kind,
            language=lang,
            path="test.go",
            span=Span(start_line=1, end_line=10, start_col=0, end_col=0),
            origin="test",
            origin_run_id="test",
        )

    def test_get_symbol_by_id_found(self):
        """get_symbol_by_id returns symbol when found."""
        sym = self._make_symbol("foo")
        ctx = LinkerContext(repo_root=Path("/test"), symbols=[sym])

        result = ctx.get_symbol_by_id(sym.id)
        assert result is not None
        assert result.name == "foo"

    def test_get_symbol_by_id_not_found(self):
        """get_symbol_by_id returns None when not found."""
        sym = self._make_symbol("foo")
        ctx = LinkerContext(repo_root=Path("/test"), symbols=[sym])

        result = ctx.get_symbol_by_id("nonexistent:id")
        assert result is None

    def test_find_symbols_by_name_found(self):
        """find_symbols_by_name returns matching symbols."""
        sym1 = self._make_symbol("RegisterUserServer")
        sym2 = self._make_symbol("RegisterUserServer", lang="python")
        sym3 = self._make_symbol("OtherFunc")
        ctx = LinkerContext(repo_root=Path("/test"), symbols=[sym1, sym2, sym3])

        result = ctx.find_symbols_by_name("RegisterUserServer")
        assert len(result) == 2
        assert all(s.name == "RegisterUserServer" for s in result)

    def test_find_symbols_by_name_not_found(self):
        """find_symbols_by_name returns empty list when not found."""
        sym = self._make_symbol("foo")
        ctx = LinkerContext(repo_root=Path("/test"), symbols=[sym])

        result = ctx.find_symbols_by_name("nonexistent")
        assert result == []

    def test_find_symbols_by_name_with_dot_qualified(self):
        """find_symbols_by_name indexes by short name from qualified names."""
        from hypergumbo_core.ir import Span, Symbol

        # Create a symbol with qualified name
        sym = Symbol(
            id="go:test.go:1-10:MyClass.method:method",
            name="MyClass.method",
            kind="method",
            language="go",
            path="test.go",
            span=Span(start_line=1, end_line=10, start_col=0, end_col=0),
            origin="test",
            origin_run_id="test",
        )
        ctx = LinkerContext(repo_root=Path("/test"), symbols=[sym])

        # Should find by short name
        result = ctx.find_symbols_by_name("method")
        assert len(result) == 1
        assert result[0].name == "MyClass.method"

    def test_find_symbols_by_name_language_scoped(self):
        """WI-gopok: ``languages=`` keeps only candidates in that set.

        A name a mechanism resolves can only denote a symbol in the languages
        that mechanism reaches; the unscoped call keeps every language.
        """
        go_sym = self._make_symbol("RegisterUserServer")
        py_sym = self._make_symbol("RegisterUserServer", lang="python")
        ctx = LinkerContext(repo_root=Path("/test"), symbols=[go_sym, py_sym])

        assert ctx.find_symbols_by_name("RegisterUserServer") == [go_sym, py_sym]
        assert ctx.find_symbols_by_name(
            "RegisterUserServer", languages={"python"},
        ) == [py_sym]
        assert ctx.find_symbols_by_name(
            "RegisterUserServer", languages=frozenset({"go", "python"}),
        ) == [go_sym, py_sym]
        assert ctx.find_symbols_by_name(
            "RegisterUserServer", languages={"ruby"},
        ) == []

    def test_indexes_built_lazily(self):
        """Symbol indexes are built lazily on first lookup."""
        sym = self._make_symbol("foo")
        ctx = LinkerContext(repo_root=Path("/test"), symbols=[sym])

        # Before lookup, indexes should be None
        assert ctx._symbol_by_id is None
        assert ctx._symbols_by_name is None

        # After lookup, indexes should be built
        ctx.get_symbol_by_id(sym.id)
        assert ctx._symbol_by_id is not None
        assert ctx._symbols_by_name is not None


class TestLinkerContextUnresolvedEdges:
    """Tests for LinkerContext unresolved edge methods."""

    def _make_edge(self, src: str, dst: str, edge_type: str = "calls") -> Edge:
        """Helper to create an edge."""
        from hypergumbo_core.ir import Edge

        return Edge.create(
            src=src,
            dst=dst,
            edge_type=edge_type,
            line=1,
            confidence=0.9,
            origin="test",
            origin_run_id="test",
        )

    def test_get_unresolved_edges_finds_unresolved(self):
        """get_unresolved_edges finds edges with :unresolved suffix."""
        edge1 = self._make_edge(
            "go:main.go:1-10:main:function",
            "go:github.com/pkg:0-0:Foo:unresolved"
        )
        edge2 = self._make_edge(
            "go:main.go:1-10:main:function",
            "go:main.go:20-30:bar:function"  # resolved
        )
        ctx = LinkerContext(repo_root=Path("/test"), edges=[edge1, edge2])

        result = ctx.get_unresolved_edges()
        assert len(result) == 1
        assert result[0].dst.endswith(":unresolved")

    def test_get_unresolved_edges_filter_by_lang(self):
        """get_unresolved_edges can filter by language."""
        edge_go = self._make_edge(
            "go:main.go:1-10:main:function",
            "go:github.com/pkg:0-0:Foo:unresolved"
        )
        edge_py = self._make_edge(
            "python:main.py:1-10:main:function",
            "python:os:0-0:path:unresolved"
        )
        ctx = LinkerContext(repo_root=Path("/test"), edges=[edge_go, edge_py])

        result = ctx.get_unresolved_edges(lang="go")
        assert len(result) == 1
        assert result[0].dst.startswith("go:")

    def test_get_unresolved_edges_returns_empty_when_none(self):
        """get_unresolved_edges returns empty list when no unresolved edges."""
        edge = self._make_edge(
            "go:main.go:1-10:main:function",
            "go:main.go:20-30:bar:function"
        )
        ctx = LinkerContext(repo_root=Path("/test"), edges=[edge])

        result = ctx.get_unresolved_edges()
        assert result == []

    def test_parse_unresolved_dst_valid(self):
        """parse_unresolved_dst parses valid unresolved IDs."""
        ctx = LinkerContext(repo_root=Path("/test"))

        result = ctx.parse_unresolved_dst(
            "go:github.com/grpc/pkg:0-0:RegisterUserServer:unresolved"
        )
        assert result is not None
        assert result["lang"] == "go"
        assert result["package"] == "github.com/grpc/pkg"
        assert result["name"] == "RegisterUserServer"

    def test_parse_unresolved_dst_not_unresolved(self):
        """parse_unresolved_dst returns None for resolved IDs."""
        ctx = LinkerContext(repo_root=Path("/test"))

        result = ctx.parse_unresolved_dst("go:main.go:1-10:main:function")
        assert result is None

    def test_parse_unresolved_dst_too_few_parts(self):
        """parse_unresolved_dst returns None for malformed IDs."""
        ctx = LinkerContext(repo_root=Path("/test"))

        result = ctx.parse_unresolved_dst("go:foo:unresolved")
        assert result is None


class TestLinkerResult:
    """Tests for LinkerResult dataclass."""

    def test_defaults(self):
        """Default values are set correctly."""
        result = LinkerResult()
        assert result.symbols == []
        assert result.edges == []
        assert result.run is None

    def test_with_run(self):
        """Run can be set."""
        run = AnalysisRun(
            execution_id="test-exec",
            pass_id="test-linker",
            version="1.0",
        )
        result = LinkerResult(run=run)
        assert result.run is not None
        assert result.run.pass_id == "test-linker"


class TestRegisterLinker:
    """Tests for register_linker decorator."""

    def test_basic_registration(self):
        """Basic linker registration works."""

        @register_linker("test-linker")
        def link_test(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        linker = get_linker("test-linker")
        assert linker is not None
        assert linker.name == "test-linker"
        assert linker.priority == 50

    def test_with_priority(self):
        """Priority can be set."""

        @register_linker("early-linker", priority=10)
        def link_early(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        linker = get_linker("early-linker")
        assert linker is not None
        assert linker.priority == 10

    def test_with_description(self):
        """Description can be set."""

        @register_linker("desc-linker", description="A test linker")
        def link_desc(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        linker = get_linker("desc-linker")
        assert linker is not None
        assert linker.description == "A test linker"

    def test_returns_original_function(self):
        """Decorator returns the original function."""

        @register_linker("func-linker")
        def link_func(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult(symbols=["test"])  # type: ignore

        ctx = LinkerContext(repo_root=Path("/test"))
        result = link_func(ctx)
        assert result.symbols == ["test"]

    def test_depends_on_defaults_to_empty_list(self):
        """WI-dilab: depends_on field defaults to [] (CNF: empty outer list)."""

        @register_linker("nodeps-linker")
        def link_nodeps(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        linker = get_linker("nodeps-linker")
        assert linker is not None
        assert linker.depends_on == []

    def test_with_depends_on_cnf(self):
        """WI-dilab: depends_on kwarg flows into RegisteredLinker as CNF."""

        @register_linker(
            "jni-test-linker",
            depends_on=[["java"], ["c", "cpp", "rust"]],
        )
        def link_jni_test(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        linker = get_linker("jni-test-linker")
        assert linker is not None
        assert linker.depends_on == [["java"], ["c", "cpp", "rust"]]


class TestGetLinker:
    """Tests for get_linker function."""

    def test_returns_registered(self):
        """Returns registered linker."""

        @register_linker("found-linker")
        def link_found(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        linker = get_linker("found-linker")
        assert linker is not None
        assert linker.name == "found-linker"

    def test_returns_none_for_unknown(self):
        """Returns None for unknown linker."""
        linker = get_linker("unknown-linker")
        assert linker is None


class TestGetAllLinkers:
    """Tests for get_all_linkers function."""

    def test_empty_registry(self):
        """Empty registry yields nothing."""
        linkers = list(get_all_linkers())
        assert linkers == []

    def test_returns_all_linkers(self):
        """Returns all registered linkers."""

        @register_linker("linker-a")
        def link_a(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        @register_linker("linker-b")
        def link_b(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        linkers = list(get_all_linkers())
        names = [l.name for l in linkers]
        assert "linker-a" in names
        assert "linker-b" in names

    def test_sorted_by_priority(self):
        """Linkers are sorted by priority."""

        @register_linker("late", priority=90)
        def link_late(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        @register_linker("early", priority=10)
        def link_early(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        @register_linker("middle", priority=50)
        def link_middle(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        linkers = list(get_all_linkers())
        names = [l.name for l in linkers]
        assert names == ["early", "middle", "late"]


class TestRunLinker:
    """Tests for run_linker function."""

    def test_runs_linker(self):
        """Runs the named linker."""
        call_count = [0]

        @register_linker("run-test")
        def link_run(ctx: LinkerContext) -> LinkerResult:
            call_count[0] += 1
            return LinkerResult()

        ctx = LinkerContext(repo_root=Path("/test"))
        run_linker("run-test", ctx)
        assert call_count[0] == 1

    def test_passes_context(self):
        """Context is passed to linker."""
        received_ctx = [None]

        @register_linker("ctx-test")
        def link_ctx(ctx: LinkerContext) -> LinkerResult:
            received_ctx[0] = ctx
            return LinkerResult()

        ctx = LinkerContext(repo_root=Path("/my/path"))
        run_linker("ctx-test", ctx)
        assert received_ctx[0] is not None
        assert received_ctx[0].repo_root == Path("/my/path")

    def test_returns_result(self):
        """Returns linker result."""

        @register_linker("result-test")
        def link_result(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult(symbols=["sym"])  # type: ignore

        ctx = LinkerContext(repo_root=Path("/test"))
        result = run_linker("result-test", ctx)
        assert result.symbols == ["sym"]

    def test_raises_for_unknown(self):
        """Raises KeyError for unknown linker."""
        ctx = LinkerContext(repo_root=Path("/test"))
        with pytest.raises(KeyError, match="Unknown linker"):
            run_linker("unknown", ctx)


class TestRunAllLinkers:
    """Tests for run_all_linkers function."""

    def test_runs_all_linkers(self):
        """Runs all registered linkers."""
        calls = []

        @register_linker("all-a")
        def link_all_a(ctx: LinkerContext) -> LinkerResult:
            calls.append("a")
            return LinkerResult()

        @register_linker("all-b")
        def link_all_b(ctx: LinkerContext) -> LinkerResult:
            calls.append("b")
            return LinkerResult()

        ctx = LinkerContext(repo_root=Path("/test"))
        run_all_linkers(ctx)
        assert "a" in calls
        assert "b" in calls

    def test_returns_name_result_pairs(self):
        """Returns list of (name, result) tuples."""

        @register_linker("pair-test")
        def link_pair(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult(symbols=["s"])  # type: ignore

        ctx = LinkerContext(repo_root=Path("/test"))
        results = run_all_linkers(ctx)
        # The enclosure post-pass is always recorded after the linkers (WI-tivif).
        assert [name for name, _ in results] == ["pair-test", "enclosure"]
        name, result = results[0]
        assert name == "pair-test"
        assert result.symbols == ["s"]

    def test_runs_in_priority_order(self):
        """Linkers run in priority order."""
        order = []

        @register_linker("order-late", priority=90)
        def link_late(ctx: LinkerContext) -> LinkerResult:
            order.append("late")
            return LinkerResult()

        @register_linker("order-early", priority=10)
        def link_early(ctx: LinkerContext) -> LinkerResult:
            order.append("early")
            return LinkerResult()

        ctx = LinkerContext(repo_root=Path("/test"))
        run_all_linkers(ctx)
        assert order == ["early", "late"]

    def test_parallel_linkers_accumulate_symbols(self):
        """Linkers at the same priority run in parallel and accumulate symbols."""
        from hypergumbo_core.ir import Span

        span = Span(start_line=1, end_line=1, start_col=0, end_col=0)
        sym_a = Symbol(
            id="test:a.py:1-1:alpha:function",
            name="alpha",
            kind="function",
            language="python",
            path="a.py",
            span=span,
        )
        sym_b = Symbol(
            id="test:b.py:1-1:beta:function",
            name="beta",
            kind="function",
            language="python",
            path="b.py",
            span=span,
        )

        @register_linker("par-sym-a", priority=50)
        def link_par_a(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult(symbols=[sym_a])

        @register_linker("par-sym-b", priority=50)
        def link_par_b(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult(symbols=[sym_b])

        ctx = LinkerContext(repo_root=Path("/test"))
        results = run_all_linkers(ctx)
        # Both linkers ran
        names = {name for name, _ in results}
        assert "par-sym-a" in names
        assert "par-sym-b" in names
        # Both symbols were returned
        all_syms = []
        for _, result in results:
            all_syms.extend(result.symbols)
        assert sym_a in all_syms
        assert sym_b in all_syms


    def test_a_parallel_linker_sees_its_group_start_not_a_sibling_s_output(self):
        """A linker of a parallel group reads the state the group started from.

        The group's results were added to the shared lists as each finished,
        while later linkers of the group were still running and reading them:
        whether one saw a sibling's symbols depended on thread timing.
        """
        import time

        span = Span(start_line=1, end_line=1, start_col=0, end_col=0)
        sym_a = Symbol(id="test:a.py:1-1:alpha:function", name="alpha", kind="function",
                       language="python", path="a.py", span=span)
        seen: list[int] = []

        @register_linker("race-a", priority=50)
        def link_race_a(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult(symbols=[sym_a])

        @register_linker("race-b", priority=50)
        def link_race_b(ctx: LinkerContext) -> LinkerResult:
            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline and not ctx.symbols:
                time.sleep(0.01)
            seen.append(len(ctx.symbols))
            return LinkerResult()

        run_all_linkers(LinkerContext(repo_root=Path("/test")))
        assert seen == [0]


class TestClearRegistry:
    """Tests for clear_registry function."""

    def test_clears_all_linkers(self):
        """Clears all registered linkers."""

        @register_linker("clear-test")
        def link_clear(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        assert get_linker("clear-test") is not None
        clear_registry()
        assert get_linker("clear-test") is None


class TestListRegistered:
    """Tests for list_registered function."""

    def test_empty_registry(self):
        """Empty registry returns empty list."""
        assert list_registered() == []

    def test_returns_names(self):
        """Returns list of registered names."""

        @register_linker("list-a")
        def link_a(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        @register_linker("list-b")
        def link_b(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        names = list_registered()
        assert "list-a" in names
        assert "list-b" in names


class TestLinkerRequirements:
    """Tests for linker requirements/contracts system."""

    def test_register_with_requirements(self):
        """Linker can be registered with requirements."""

        def count_java_native(ctx: LinkerContext) -> int:
            return sum(
                1 for s in ctx.symbols
                if s.language == "java" and "native" in s.modifiers  # type: ignore
            )

        req = LinkerRequirement(
            name="java_native",
            description="Java native methods",
            check=count_java_native,
        )

        @register_linker("req-linker", requirements=[req])
        def link_req(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        linker = get_linker("req-linker")
        assert linker is not None
        assert len(linker.requirements) == 1
        assert linker.requirements[0].name == "java_native"

    def test_check_requirements_all_met(self):
        """check_linker_requirements reports all_met=True when requirements are met."""
        from hypergumbo_core.ir import Symbol, Span

        def count_items(ctx: LinkerContext) -> int:
            return len(ctx.symbols)

        req = LinkerRequirement(
            name="symbols",
            description="Any symbols",
            check=count_items,
        )

        @register_linker("check-met", description="Test linker", requirements=[req])
        def link_check(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        # Create context with one symbol
        sym = Symbol(
            id="test:a.py:1-1:foo:function",
            name="foo",
            kind="function",
            language="test",
            path="a.py",
            span=Span(start_line=1, end_line=1, start_col=0, end_col=10),
            origin="test",
            origin_run_id="test",
        )
        ctx = LinkerContext(repo_root=Path("/test"), symbols=[sym])

        diagnostics = check_linker_requirements(ctx)

        assert len(diagnostics) == 1
        diag = diagnostics[0]
        assert diag.linker_name == "check-met"
        assert diag.linker_description == "Test linker"
        assert diag.all_met is True
        assert len(diag.requirements) == 1
        assert diag.requirements[0].met is True
        assert diag.requirements[0].count == 1

    def test_check_requirements_unmet(self):
        """check_linker_requirements reports all_met=False when requirements are unmet."""

        def count_nothing(ctx: LinkerContext) -> int:
            return 0

        req = LinkerRequirement(
            name="nothing",
            description="Nothing found",
            check=count_nothing,
        )

        @register_linker("check-unmet", requirements=[req])
        def link_unmet(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        ctx = LinkerContext(repo_root=Path("/test"))

        diagnostics = check_linker_requirements(ctx)

        assert len(diagnostics) == 1
        diag = diagnostics[0]
        assert diag.all_met is False
        assert diag.requirements[0].met is False
        assert diag.requirements[0].count == 0

    def test_check_requirements_multiple(self):
        """check_linker_requirements handles multiple requirements correctly."""

        def count_symbols(ctx: LinkerContext) -> int:
            return len(ctx.symbols)

        def count_edges(ctx: LinkerContext) -> int:
            return len(ctx.edges)

        reqs = [
            LinkerRequirement(name="symbols", description="Symbols", check=count_symbols),
            LinkerRequirement(name="edges", description="Edges", check=count_edges),
        ]

        @register_linker("multi-req", requirements=reqs)
        def link_multi(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        # Context with symbols but no edges
        ctx = LinkerContext(repo_root=Path("/test"), symbols=["s"], edges=[])  # type: ignore

        diagnostics = check_linker_requirements(ctx)

        assert len(diagnostics) == 1
        diag = diagnostics[0]
        # Has symbols (met) but no edges (unmet)
        assert diag.all_met is False
        assert diag.requirements[0].met is True  # symbols
        assert diag.requirements[1].met is False  # edges

    def test_check_requirements_skips_linkers_without_requirements(self):
        """Linkers without requirements are omitted from diagnostics."""

        @register_linker("no-req")
        def link_no_req(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        ctx = LinkerContext(repo_root=Path("/test"))

        diagnostics = check_linker_requirements(ctx)

        # Linker without requirements should not appear in diagnostics
        assert len(diagnostics) == 0


class TestFindEnclosingSymbol:
    """Tests for find_enclosing_symbol method."""

    def test_finds_enclosing_function(self):
        """Finds function that contains a given line."""
        from hypergumbo_core.ir import Symbol, Span

        func = Symbol(
            id="python:test.py:10-20:my_func:function",
            name="my_func",
            kind="function",
            language="python",
            path="test.py",
            span=Span(start_line=10, end_line=20, start_col=0, end_col=0),
            origin="test",
            origin_run_id="test",
        )

        ctx = LinkerContext(repo_root=Path("/test"), symbols=[func])
        result = ctx.find_enclosing_symbol("test.py", 15)

        assert result is not None
        assert result.name == "my_func"

    def test_returns_none_when_no_match(self):
        """Returns None when no enclosing symbol found."""
        from hypergumbo_core.ir import Symbol, Span

        func = Symbol(
            id="python:test.py:10-20:my_func:function",
            name="my_func",
            kind="function",
            language="python",
            path="test.py",
            span=Span(start_line=10, end_line=20, start_col=0, end_col=0),
            origin="test",
            origin_run_id="test",
        )

        ctx = LinkerContext(repo_root=Path("/test"), symbols=[func])
        result = ctx.find_enclosing_symbol("test.py", 5)  # Line outside function

        assert result is None

    def test_prefers_method_over_class(self):
        """Prefers method (more specific) over class when both enclose the line."""
        from hypergumbo_core.ir import Symbol, Span

        cls = Symbol(
            id="python:test.py:5-30:MyClass:class",
            name="MyClass",
            kind="class",
            language="python",
            path="test.py",
            span=Span(start_line=5, end_line=30, start_col=0, end_col=0),
            origin="test",
            origin_run_id="test",
        )
        method = Symbol(
            id="python:test.py:10-20:my_method:method",
            name="my_method",
            kind="method",
            language="python",
            path="test.py",
            span=Span(start_line=10, end_line=20, start_col=4, end_col=0),
            origin="test",
            origin_run_id="test",
        )

        ctx = LinkerContext(repo_root=Path("/test"), symbols=[cls, method])
        result = ctx.find_enclosing_symbol("test.py", 15)

        assert result is not None
        assert result.name == "my_method"  # Method preferred over class

    def test_suffix_matching_for_paths(self):
        """Matches paths by suffix (handles absolute vs relative)."""
        from hypergumbo_core.ir import Symbol, Span

        func = Symbol(
            id="python:/home/user/project/src/test.py:10-20:my_func:function",
            name="my_func",
            kind="function",
            language="python",
            path="/home/user/project/src/test.py",
            span=Span(start_line=10, end_line=20, start_col=0, end_col=0),
            origin="test",
            origin_run_id="test",
        )

        ctx = LinkerContext(repo_root=Path("/test"), symbols=[func])

        # Should match by suffix
        result = ctx.find_enclosing_symbol("src/test.py", 15)
        assert result is not None
        assert result.name == "my_func"

    def test_filters_by_kinds(self):
        """Only considers symbols of specified kinds."""
        from hypergumbo_core.ir import Symbol, Span

        # A variable (not in default kinds)
        var = Symbol(
            id="python:test.py:15-15:x:variable",
            name="x",
            kind="variable",
            language="python",
            path="test.py",
            span=Span(start_line=15, end_line=15, start_col=0, end_col=0),
            origin="test",
            origin_run_id="test",
        )
        func = Symbol(
            id="python:test.py:10-20:my_func:function",
            name="my_func",
            kind="function",
            language="python",
            path="test.py",
            span=Span(start_line=10, end_line=20, start_col=0, end_col=0),
            origin="test",
            origin_run_id="test",
        )

        ctx = LinkerContext(repo_root=Path("/test"), symbols=[var, func])

        # Default kinds should skip variable, return function
        result = ctx.find_enclosing_symbol("test.py", 15)
        assert result is not None
        assert result.name == "my_func"


class TestEnclosureLinker:
    """Tests for enclosure post-processing in run_all_linkers."""

    def test_creates_uses_edges_for_synthetic_nodes(self):
        """Creates 'uses' edges from enclosing functions to synthetic nodes.

        The synthetic node has the shape linkers emit: canonical
        ``kind="function"`` plus the framework role on
        ``Symbol.meta["framework_role"]`` (ADR-0027 §6). Role names such as
        ``grpc_stub`` are not ``Symbol.kind`` values.
        """
        from hypergumbo_core.ir import Symbol, Span

        # A function in the analyzer output
        func = Symbol(
            id="python:test.py:10-20:my_func:function",
            name="my_func",
            kind="function",
            language="python",
            path="test.py",
            span=Span(start_line=10, end_line=20, start_col=0, end_col=0),
            origin="python",
            origin_run_id="test",
        )

        # A synthetic gRPC stub created by a linker.
        stub = Symbol(
            id="grpc:test.py:15:EmailService:function",
            name="EmailService",
            kind="function",
            language="python",
            path="test.py",
            span=Span(start_line=15, end_line=15, start_col=0, end_col=0),
            origin="grpc-linker",
            origin_run_id="test",
            meta={"framework_role": "grpc_stub"},
        )

        @register_linker("synthetic-test", priority=50)
        def link_synthetic(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult(symbols=[stub])

        ctx = LinkerContext(repo_root=Path("/test"), symbols=[func])
        results = run_all_linkers(ctx)

        # Should have the linker result AND the enclosure linker result
        assert len(results) == 2
        assert results[0][0] == "synthetic-test"
        assert results[1][0] == "enclosure"

        # Check enclosure edges
        enclosure_result = results[1][1]
        assert len(enclosure_result.edges) == 1
        edge = enclosure_result.edges[0]
        assert edge.src == func.id
        assert edge.dst == stub.id
        assert edge.edge_type == "uses"
        assert edge.evidence_type == "enclosing_scope"

    def test_skips_non_synthetic_kinds(self):
        """Doesn't create edges for non-synthetic node kinds."""
        from hypergumbo_core.ir import Symbol, Span

        func = Symbol(
            id="python:test.py:10-20:my_func:function",
            name="my_func",
            kind="function",
            language="python",
            path="test.py",
            span=Span(start_line=10, end_line=20, start_col=0, end_col=0),
            origin="python",
            origin_run_id="test",
        )

        # A regular symbol (not synthetic)
        other = Symbol(
            id="python:test.py:15:x:variable",
            name="x",
            kind="variable",  # Not in SYNTHETIC_FRAMEWORK_ROLES
            language="python",
            path="test.py",
            span=Span(start_line=15, end_line=15, start_col=0, end_col=0),
            origin="other-linker",
            origin_run_id="test",
        )

        @register_linker("non-synthetic-test", priority=50)
        def link_non_synthetic(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult(symbols=[other])

        ctx = LinkerContext(repo_root=Path("/test"), symbols=[func])
        results = run_all_linkers(ctx)

        # The linker result, and the enclosure run recorded with no edges
        # because there was no synthetic node to connect (WI-tivif).
        assert [name for name, _ in results] == ["non-synthetic-test", "enclosure"]
        assert results[1][1].edges == []
        assert results[1][1].run.silence_reason == "no_candidate_construct"

    def test_handles_no_enclosing_function(self):
        """Gracefully handles synthetic nodes with no enclosing function."""
        from hypergumbo_core.ir import Symbol, Span

        # Synthetic node at module level (no enclosing function).
        # Shape: kind=function + meta['framework_role'].
        stub = Symbol(
            id="grpc:test.py:5:Service:function",
            name="Service",
            kind="function",
            language="python",
            path="test.py",
            span=Span(start_line=5, end_line=5, start_col=0, end_col=0),
            origin="grpc-linker",
            origin_run_id="test",
            meta={"framework_role": "grpc_stub"},
        )

        @register_linker("no-enclosing-test", priority=50)
        def link_no_enclosing(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult(symbols=[stub])

        # Empty symbols list - no functions to enclose
        ctx = LinkerContext(repo_root=Path("/test"), symbols=[])
        results = run_all_linkers(ctx)

        # No enclosure edge: the synthetic node was found but nothing encloses
        # it, which the recorded run says (WI-tivif).
        assert [name for name, _ in results] == ["no-enclosing-test", "enclosure"]
        assert results[1][1].edges == []
        assert results[1][1].run.silence_reason == "candidates_unresolved"

    def test_creates_uses_edges_for_post_phase3_framework_role_shape(self):
        """A synthetic node with kind="method" + meta['framework_role'] is
        recognised as synthetic and gets an enclosure edge.

        Pins that ``is_call_site_stand_in`` reads the role from ``Symbol.meta``
        for both callable kinds, not just ``kind="function"`` (ADR-0027
        §"Phase 3" Wave 5).
        """
        from hypergumbo_core.ir import Symbol, Span

        func = Symbol(
            id="python:test.py:10-20:my_func:function",
            name="my_func",
            kind="function",
            language="python",
            path="test.py",
            span=Span(start_line=10, end_line=20, start_col=0, end_col=0),
            origin="python",
            origin_run_id="test",
        )

        # Emit shape: kind="method" (canonical construct) plus the
        # framework_role label on meta.
        stub = Symbol(
            id="grpc:test.py:15:EmailService.SendMail:method",
            name="EmailService.SendMail",
            kind="method",
            language="python",
            path="test.py",
            span=Span(start_line=15, end_line=15, start_col=0, end_col=0),
            origin="grpc-linker",
            origin_run_id="test",
            meta={"framework_role": "grpc_stub"},
        )

        @register_linker("post-phase3-test", priority=50)
        def link_post_phase3(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult(symbols=[stub])

        ctx = LinkerContext(repo_root=Path("/test"), symbols=[func])
        results = run_all_linkers(ctx)

        assert len(results) == 2
        assert results[1][0] == "enclosure"
        enclosure_result = results[1][1]
        assert len(enclosure_result.edges) == 1
        edge = enclosure_result.edges[0]
        assert edge.src == func.id
        assert edge.dst == stub.id
        assert edge.edge_type == "uses"

    def test_post_phase3_shape_skipped_when_framework_role_unknown(self):
        """A method with meta['framework_role'] outside SYNTHETIC_FRAMEWORK_ROLES does
        not get an enclosure edge — guards against leakage of unrelated
        framework_role values into the synthetic-node pipeline.
        """
        from hypergumbo_core.ir import Symbol, Span

        func = Symbol(
            id="python:test.py:10-20:my_func:function",
            name="my_func",
            kind="function",
            language="python",
            path="test.py",
            span=Span(start_line=10, end_line=20, start_col=0, end_col=0),
            origin="python",
            origin_run_id="test",
        )

        # kind=method + meta['framework_role'] that is NOT a synthetic role
        # (e.g., a future framework_role for a different consumer pathway).
        non_synth = Symbol(
            id="python:test.py:15:Handler.handle:method",
            name="Handler.handle",
            kind="method",
            language="python",
            path="test.py",
            span=Span(start_line=15, end_line=15, start_col=0, end_col=0),
            origin="some-linker",
            origin_run_id="test",
            meta={"framework_role": "some_other_role"},
        )

        @register_linker("non-synth-role-test", priority=50)
        def link_non_synth(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult(symbols=[non_synth])

        ctx = LinkerContext(repo_root=Path("/test"), symbols=[func])
        results = run_all_linkers(ctx)

        # No enclosure edge — the predicate rejects unknown roles, so the run
        # found no synthetic node (WI-tivif records it anyway).
        assert [name for name, _ in results] == ["non-synth-role-test", "enclosure"]
        assert results[1][1].edges == []
        assert results[1][1].run.silence_reason == "no_candidate_construct"


class TestLinkerPipelineAccumulation:
    """Tests that linker outputs are accumulated into ctx for subsequent linkers.

    Linkers run in priority order. Earlier linkers may produce edges and symbols
    that later linkers depend on. For example, the inheritance linker (priority 15)
    creates implements edges from base_classes metadata, and the type_hierarchy
    linker (priority 60) needs those edges to create dispatches_to edges.
    """

    def test_later_linker_sees_earlier_linker_edges(self):
        """Edges produced by earlier linkers are visible in ctx.edges for later ones."""
        from hypergumbo_core.ir import Edge

        observed_edges: list[list[Edge]] = []

        @register_linker("accum-early", priority=10)
        def link_early(ctx: LinkerContext) -> LinkerResult:
            observed_edges.append(list(ctx.edges))
            new_edge = Edge.create(
                src="a", dst="b", edge_type="implements",
                line=1, confidence=1.0,

                origin="test", origin_run_id="test",
            )
            return LinkerResult(edges=[new_edge])

        @register_linker("accum-late", priority=50)
        def link_late(ctx: LinkerContext) -> LinkerResult:
            observed_edges.append(list(ctx.edges))
            return LinkerResult()

        ctx = LinkerContext(repo_root=Path("/test"))
        run_all_linkers(ctx)

        # Early linker sees empty edges
        assert len(observed_edges[0]) == 0
        # Late linker should see the edge produced by early linker
        assert len(observed_edges[1]) == 1
        assert observed_edges[1][0].edge_type == "implements"

    def test_later_linker_sees_earlier_linker_symbols(self):
        """Symbols produced by earlier linkers are visible in ctx.symbols for later ones."""
        from hypergumbo_core.ir import Symbol

        observed_symbols: list[list[Symbol]] = []

        @register_linker("sym-early", priority=10)
        def link_sym_early(ctx: LinkerContext) -> LinkerResult:
            observed_symbols.append(list(ctx.symbols))
            new_sym = Symbol(
                id="iface:method", name="IFace.Method",
                kind="method", language="go", path="f.go",
                span=None,
            )
            return LinkerResult(symbols=[new_sym])

        @register_linker("sym-late", priority=50)
        def link_sym_late(ctx: LinkerContext) -> LinkerResult:
            observed_symbols.append(list(ctx.symbols))
            return LinkerResult()

        ctx = LinkerContext(repo_root=Path("/test"))
        run_all_linkers(ctx)

        assert len(observed_symbols[0]) == 0
        assert len(observed_symbols[1]) == 1
        assert observed_symbols[1][0].name == "IFace.Method"


class TestLinkerContextCreateRun:
    """Tests for LinkerContext.create_run() factory method."""

    def test_create_run_stamps_pass_version(self):
        """create_run() stamps linker_pass_version onto AnalysisRun.pass_version."""
        ctx = LinkerContext(
            repo_root=Path("/test"),
            linker_pass_id="test-linker",
            linker_pass_version="abc123",
        )
        run = ctx.create_run()
        assert run.pass_version == "abc123"
        assert run.pass_id == "test-linker"

    def test_create_run_stamps_pass_id(self):
        """create_run() uses linker_pass_id as the AnalysisRun.pass_id."""
        ctx = LinkerContext(
            repo_root=Path("/test"),
            linker_pass_id="my-linker",
            linker_pass_version="def456",
        )
        run = ctx.create_run()
        assert run.pass_id == "my-linker"

    def test_create_run_uses_package_version(self):
        """create_run() uses PASS_VERSION (package version) as AnalysisRun.version."""
        from hypergumbo_core.ir import PASS_VERSION

        ctx = LinkerContext(
            repo_root=Path("/test"),
            linker_pass_id="ver-linker",
            linker_pass_version="xyz",
        )
        run = ctx.create_run()
        assert run.version == PASS_VERSION

    def test_create_run_without_fields_raises(self):
        """create_run() raises ValueError when linker_pass_id is empty."""
        ctx = LinkerContext(repo_root=Path("/test"))
        with pytest.raises(ValueError, match="linker_pass_id"):
            ctx.create_run()


class TestRunAllLinkersPassVersion:
    """Tests that run_all_linkers stamps pass_version on returned runs.

    Linker bodies call AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)
    without pass_version — run_all_linkers stamps it centrally from the
    RegisteredLinker's code-hash pass_version.
    """

    def test_stamps_pass_version_on_manual_run(self):
        """pass_version is stamped even when the linker creates its own run."""
        from hypergumbo_core.ir import PASS_VERSION as PV

        @register_linker("pv-manual")
        def link_pv_manual(ctx: LinkerContext) -> LinkerResult:
            run = AnalysisRun.create(pass_id="pv-manual", version=PV)
            return LinkerResult(run=run)

        ctx = LinkerContext(repo_root=Path("/test"))
        results = run_all_linkers(ctx)

        linker_results = [(n, r) for n, r in results if n == "pv-manual"]
        assert len(linker_results) == 1
        _, result = linker_results[0]
        assert result.run is not None
        assert result.run.pass_version != ""

    def test_stamps_pass_version_via_create_run(self):
        """pass_version is also correct when linker uses ctx.create_run()."""

        @register_linker("pv-factory")
        def link_pv_factory(ctx: LinkerContext) -> LinkerResult:
            run = ctx.create_run()
            return LinkerResult(run=run)

        ctx = LinkerContext(repo_root=Path("/test"))
        results = run_all_linkers(ctx)

        linker_results = [(n, r) for n, r in results if n == "pv-factory"]
        assert len(linker_results) == 1
        _, result = linker_results[0]
        assert result.run is not None
        assert result.run.pass_version != ""

    def test_parallel_linkers_get_own_pass_version(self):
        """Parallel linkers at the same priority each get their own pass_version."""
        from hypergumbo_core.ir import PASS_VERSION as PV

        @register_linker("pv-par-a", priority=50)
        def link_pv_par_a(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult(run=AnalysisRun.create(pass_id="pv-par-a", version=PV))

        @register_linker("pv-par-b", priority=50)
        def link_pv_par_b(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult(run=AnalysisRun.create(pass_id="pv-par-b", version=PV))

        ctx = LinkerContext(repo_root=Path("/test"))
        results = run_all_linkers(ctx)

        by_name = {n: r for n, r in results if n.startswith("pv-par")}
        assert "pv-par-a" in by_name
        assert "pv-par-b" in by_name
        assert by_name["pv-par-a"].run is not None
        assert by_name["pv-par-b"].run is not None
        assert by_name["pv-par-a"].run.pass_version != ""
        assert by_name["pv-par-b"].run.pass_version != ""

    def test_no_run_is_fine(self):
        """Linkers that return no run are not affected."""

        @register_linker("pv-no-run")
        def link_pv_no_run(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        ctx = LinkerContext(repo_root=Path("/test"))
        results = run_all_linkers(ctx)
        linker_results = [(n, r) for n, r in results if n == "pv-no-run"]
        assert len(linker_results) == 1
        assert linker_results[0][1].run is None

    def test_preserves_existing_pass_version(self):
        """If linker already sets pass_version, don't overwrite it."""

        @register_linker("pv-preset")
        def link_pv_preset(ctx: LinkerContext) -> LinkerResult:
            run = ctx.create_run()
            return LinkerResult(run=run)

        ctx = LinkerContext(repo_root=Path("/test"))
        results = run_all_linkers(ctx)
        linker_results = [(n, r) for n, r in results if n == "pv-preset"]
        assert len(linker_results) == 1
        _, result = linker_results[0]
        assert result.run is not None
        assert result.run.pass_version != ""


class TestStampPassVersion:
    """Tests for _stamp_pass_version helper."""

    def test_stamps_empty_pass_version(self):
        """Stamps pass_version when run has empty pass_version."""
        from hypergumbo_core.linkers.registry import RegisteredLinker

        run = AnalysisRun.create(pass_id="test", version="1.0.0")
        assert run.pass_version == ""
        result = LinkerResult(run=run)
        linker = RegisteredLinker(
            name="test", func=lambda ctx: LinkerResult(), pass_version="abc123"
        )
        _stamp_pass_version(result, linker)
        assert run.pass_version == "abc123"

    def test_skips_none_run(self):
        """Does not raise when run is None."""
        from hypergumbo_core.linkers.registry import RegisteredLinker

        result = LinkerResult()
        linker = RegisteredLinker(
            name="test", func=lambda ctx: LinkerResult(), pass_version="abc123"
        )
        _stamp_pass_version(result, linker)
        assert result.run is None

    def test_preserves_nonempty_pass_version(self):
        """Does not overwrite an already-set pass_version."""
        from hypergumbo_core.linkers.registry import RegisteredLinker

        run = AnalysisRun.create(
            pass_id="test", version="1.0.0", pass_version="original"
        )
        result = LinkerResult(run=run)
        linker = RegisteredLinker(
            name="test", func=lambda ctx: LinkerResult(), pass_version="different"
        )
        _stamp_pass_version(result, linker)
        assert run.pass_version == "original"


class TestStampConfigFingerprint:
    """Tests for the _stamp_config_fingerprint linker helper (INV-lidul/WI-mipul)."""

    def _linker(self, name="lk"):
        from hypergumbo_core.linkers.registry import RegisteredLinker
        return RegisteredLinker(
            name=name, func=lambda ctx: LinkerResult(), pass_version="abc123",
        )

    def test_stamps_default_config_fingerprint(self):
        """A run carrying the default sentinel gets a real producer-identity
        fingerprint."""
        run = AnalysisRun.create(pass_id="test", version="1.0.0")
        assert run.config_fingerprint == _default_config_fingerprint()
        result = LinkerResult(run=run)
        _stamp_config_fingerprint(result, self._linker())
        assert run.config_fingerprint != _default_config_fingerprint()
        assert run.config_fingerprint.startswith("sha256:")

    def test_skips_none_run(self):
        """No-op when run is None (mirrors _stamp_pass_version)."""
        result = LinkerResult()
        _stamp_config_fingerprint(result, self._linker())
        assert result.run is None

    def test_preserves_nondefault_config_fingerprint(self):
        """Does not overwrite a fingerprint the linker body already set."""
        run = AnalysisRun.create(
            pass_id="test", version="1.0.0", config_fingerprint="sha256:deadbeefdeadbeef"
        )
        result = LinkerResult(run=run)
        _stamp_config_fingerprint(result, self._linker())
        assert run.config_fingerprint == "sha256:deadbeefdeadbeef"

    def test_distinct_linkers_get_distinct_fingerprints(self):
        """Two differently-identified linkers produce distinct fingerprints."""
        run_a = AnalysisRun.create(pass_id="a", version="1.0.0")
        run_b = AnalysisRun.create(pass_id="b", version="1.0.0")
        _stamp_config_fingerprint(LinkerResult(run=run_a), self._linker("alpha"))
        _stamp_config_fingerprint(LinkerResult(run=run_b), self._linker("beta"))
        assert run_a.config_fingerprint != run_b.config_fingerprint


class TestRunLinkerWithCacheStampsEmissionAndDuration:
    """_run_linker_with_cache is the per-linker chokepoint that stamps
    nodes_emitted/edges_emitted, duration_ms and cpu_ms (INV-gizik /
    INV-pitab)."""

    def _ctx(self):
        return LinkerContext(repo_root=Path("/test"))

    # The chokepoint also reads each edge's endpoints and each symbol's id
    # (the non-id endpoint count), so the output is real records.
    @staticmethod
    def _sym(name: str) -> Symbol:
        return Symbol(
            id=f"python:a.py:1-2:{name}:function", name=name, kind="function",
            language="python", path="a.py", span=Span(1, 2, 0, 1), origin="lk",
        )

    @staticmethod
    def _edge() -> Edge:
        return Edge.create(
            src="python:a.py:1-2:f:function", dst="python:a.py:1-2:g:function",
            edge_type="calls", line=1, origin="lk", origin_run_id="run",
        )

    def test_stamps_counts_and_duration_when_run_present(self):
        run = AnalysisRun.create(pass_id="lk", version="1.0.0")
        assert run.duration_ms == 0
        result = LinkerResult(
            symbols=[self._sym("f"), self._sym("g")], edges=[self._edge()], run=run,
        )
        out = _run_linker_with_cache(lambda ctx: result, self._ctx())
        assert out is result
        assert run.nodes_emitted == 2
        assert run.edges_emitted == 1
        assert run.duration_ms >= 0  # measured (>=0; floored to 1 at to_dict if 0)

    def test_replaces_self_timed_duration_with_the_whole_call(self):
        """A body's self-timed duration_ms is REPLACED by the wrapper's
        reading: cpu_ms is read over the whole call, and a wall figure over a
        different span cannot be compared with it. The 999 here is a body
        figure the call did not take. (WI-nuvam)"""
        run = AnalysisRun.create(pass_id="lk", version="1.0.0")
        run.duration_ms = 999
        result = LinkerResult(symbols=[], edges=[self._edge()], run=run)
        _run_linker_with_cache(lambda ctx: result, self._ctx())
        assert run.duration_ms < 999
        assert isinstance(run.cpu_ms, int) and run.cpu_ms >= 1
        assert run.edges_emitted == 1

    def test_no_run_is_noop(self):
        """A result with no run does not raise."""
        result = LinkerResult(symbols=[object()], edges=[], run=None)
        out = _run_linker_with_cache(lambda ctx: result, self._ctx())
        assert out is result


class TestAllRegisteredLinkersHavePassVersion:
    """Structural invariant: every registered linker has a non-empty pass_version.

    Imports cli module to trigger all linker registrations, then checks
    pass_version on every registered linker. Uses its own fixture override
    to avoid the module-level clean_registry (which would clear the real
    linkers before we can inspect them).
    """

    @pytest.fixture(autouse=True)
    def clean_registry(self):
        """Override the module-level autouse fixture — keep real linkers."""
        yield

    def test_all_linkers_have_pass_version(self):
        """All real registered linkers must have non-empty pass_version."""
        import hypergumbo_core.cli

        from hypergumbo_core.linkers.registry import _LINKER_REGISTRY

        assert len(_LINKER_REGISTRY) > 0, "No linkers registered"
        missing = [
            name for name, lnk in _LINKER_REGISTRY.items()
            if not lnk.pass_version
        ]
        assert missing == [], f"Linkers with empty pass_version: {missing}"


class TestRunStatusLinkerCount:
    """The linker phase counts linkers finished out of the active ones (item 9)."""

    def test_each_finished_or_crashed_linker_is_counted(self, monkeypatch):
        from hypergumbo_core.linkers import registry

        seen: list = []
        monkeypatch.setattr(registry, "status_item",
                            lambda label, current, total: seen.append((label, current, total)))

        @register_linker("count-solo", priority=10)
        def link_solo(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        @register_linker("count-par-a", priority=20)
        def link_par_a(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        @register_linker("count-par-b", priority=20)
        def link_par_b(ctx: LinkerContext) -> LinkerResult:
            raise RuntimeError("boom")

        @register_linker("count-crash", priority=30)
        def link_crash(ctx: LinkerContext) -> LinkerResult:
            raise RuntimeError("boom")

        run_all_linkers(LinkerContext(repo_root=Path("/test")))
        assert seen == [("linkers done", n, 4) for n in range(5)]


class TestGroupIndexes:
    """An index the linkers of one priority group share is built once, and
    lives with that group only."""

    def test_one_group_shares_one_object_and_the_next_gets_its_own(self):
        from hypergumbo_core.linkers.registry import GroupIndexes

        seen: dict[str, GroupIndexes | None] = {}

        def recorder(name: str):
            def link(ctx: LinkerContext) -> LinkerResult:
                seen[name] = ctx.group_indexes
                assert ctx.group_indexes is not None
                ctx.group_indexes.get("built", lambda: name)
                return LinkerResult()
            return link

        register_linker("idx-par-a", priority=20)(recorder("a"))
        register_linker("idx-par-b", priority=20)(recorder("b"))
        register_linker("idx-solo", priority=30)(recorder("solo"))
        run_all_linkers(LinkerContext(repo_root=Path("/test")))
        assert seen["a"] is not None and seen["a"] is seen["b"]
        assert seen["solo"] is not None and seen["solo"] is not seen["a"]
        # What a group built is dropped when the group is done.
        assert [g.get("built", lambda: "dropped") for g in (seen["a"], seen["solo"]) if g] == [
            "dropped", "dropped",
        ]
        # A context made by hand (a test, ``run_linker``) shares nothing.
        assert LinkerContext(repo_root=Path("/test")).group_indexes is None

    def test_threads_asking_at_once_get_one_build(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor

        from hypergumbo_core.linkers.registry import GroupIndexes

        indexes = GroupIndexes()
        builds: list[int] = []
        start = threading.Barrier(4)

        def build() -> object:
            builds.append(1)
            return object()

        def ask(_: int) -> object:
            start.wait()
            return indexes.get("key", build)

        with ThreadPoolExecutor(4) as pool:
            got = list(pool.map(ask, range(4)))
        assert len(builds) == 1 and all(g is got[0] for g in got)
        assert indexes.get("other", lambda: "x") == "x" and len(builds) == 1
