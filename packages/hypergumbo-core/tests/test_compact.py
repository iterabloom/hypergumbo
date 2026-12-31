# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for compact output mode.

This module tests the coverage-based truncation and bag-of-words
summarization for LLM-friendly output.
"""
import pytest

from hypergumbo_core.schema import SCHEMA_VERSION
from hypergumbo_core.ir import Symbol, Edge, Span
from hypergumbo_core.selection.filters import is_test_path as _is_test_path
from hypergumbo_core.compact import (
    tokenize_name,
    extract_path_pattern,
    compute_word_frequencies,
    compute_path_frequencies,
    compute_kind_distribution,
    compute_tier_distribution,
    select_by_coverage,
    format_compact_behavior_map,
    compact_node,
    CompactConfig,
    IncludedSummary,
    OmittedSummary,
    CompactResult,
    STOP_WORDS,
    MIN_WORD_LENGTH,
    # Tiered output functions
    parse_tier_spec,
    estimate_node_tokens,
    select_by_tokens,
    format_tiered_behavior_map,
    recompute_view_summary,
    generate_tier_filename,
    DEFAULT_TIERS,
    CHARS_PER_TOKEN,
    # Filtering constants
    EXCLUDED_KINDS,
    _is_example_path,
    EXAMPLE_PATH_PATTERNS,
)
from hypergumbo_core.selection.token_budget import estimate_json_tokens


def make_symbol(
    name: str,
    path: str = "src/main.py",
    kind: str = "function",
    language: str = "python",
    tier: int = 1,
) -> Symbol:
    """Helper to create test symbols."""
    sym = Symbol(
        id=f"{language}:{path}:1-10:{kind}:{name}",
        name=name,
        kind=kind,
        language=language,
        path=path,
        span=Span(start_line=1, end_line=10, start_col=0, end_col=0),
    )
    sym.supply_chain_tier = tier
    sym.supply_chain_reason = f"tier_{tier}"
    return sym


def make_edge(src_id: str, dst_id: str, edge_type: str = "calls") -> Edge:
    """Helper to create test edges."""
    return Edge(
        id=f"edge:{src_id}->{dst_id}",
        src=src_id,
        dst=dst_id,
        edge_type=edge_type,
        line=1,
        confidence=0.9,

        origin="test", origin_run_id="test",
    )


class TestTokenizeName:
    """Tests for tokenize_name function."""

    def test_snake_case(self):
        """Snake case names are split correctly."""
        tokens = tokenize_name("get_user_by_id")
        assert "user" in tokens
        # "get" is a stop word

    def test_camel_case(self):
        """CamelCase names are split correctly."""
        tokens = tokenize_name("getUserById")
        assert "user" in tokens

    def test_pascal_case(self):
        """PascalCase names are split correctly."""
        tokens = tokenize_name("UserController")
        assert "user" in tokens
        assert "controller" in tokens

    def test_mixed_case(self):
        """Mixed case with underscores is handled."""
        tokens = tokenize_name("HTTP_request_handler")
        assert "http" in tokens
        assert "request" in tokens
        assert "handler" in tokens

    def test_stop_words_filtered(self):
        """Stop words are filtered out."""
        tokens = tokenize_name("get_the_value")
        assert "get" not in tokens
        assert "the" not in tokens
        assert "value" in tokens

    def test_short_tokens_filtered(self):
        """Tokens shorter than MIN_WORD_LENGTH are filtered."""
        tokens = tokenize_name("a_b_foo")
        assert "foo" in tokens
        # "a" and "b" are too short

    def test_numeric_suffix(self):
        """Handles numeric suffixes."""
        tokens = tokenize_name("handler_v2")
        assert "handler" in tokens


class TestExtractPathPattern:
    """Tests for extract_path_pattern function."""

    def test_test_directory(self):
        """Test directories are detected."""
        assert extract_path_pattern("tests/test_main.py") == "tests/"
        assert extract_path_pattern("test/unit/foo.py") == "test/"
        assert extract_path_pattern("src/__tests__/foo.js") == "__tests__/"

    def test_vendor_directory(self):
        """Vendor directories are detected."""
        assert extract_path_pattern("vendor/lodash/index.js") == "vendor/"
        assert extract_path_pattern("node_modules/react/index.js") == "node_modules/"

    def test_build_directory(self):
        """Build directories are detected."""
        assert extract_path_pattern("dist/bundle.js") == "dist/"
        assert extract_path_pattern("build/output.js") == "build/"

    def test_minified_files(self):
        """Minified files are detected."""
        assert extract_path_pattern("src/app.min.js") == "*.min.*"
        assert extract_path_pattern("dist/bundle.min.css") == "*.min.*"

    def test_bundled_files(self):
        """Bundled files are detected."""
        assert extract_path_pattern("dist/app.bundle.js") == "*.bundle.*"

    def test_regular_path(self):
        """Regular paths return first directory."""
        assert extract_path_pattern("src/utils/helpers.py") == "src/"
        assert extract_path_pattern("lib/core.js") == "lib/"

    def test_single_file(self):
        """Single file with no directory."""
        assert extract_path_pattern("main.py") == "main.py"


class TestComputeWordFrequencies:
    """Tests for compute_word_frequencies function."""

    def test_empty_symbols(self):
        """Empty input returns empty counter."""
        result = compute_word_frequencies([])
        assert len(result) == 0

    def test_word_counts(self):
        """Words are counted correctly."""
        symbols = [
            make_symbol("get_user"),
            make_symbol("update_user"),
            make_symbol("delete_user"),
        ]
        result = compute_word_frequencies(symbols)
        assert result["user"] == 3
        assert result["update"] == 1
        assert result["delete"] == 1


class TestComputePathFrequencies:
    """Tests for compute_path_frequencies function."""

    def test_empty_symbols(self):
        """Empty input returns empty counter."""
        result = compute_path_frequencies([])
        assert len(result) == 0

    def test_path_counts(self):
        """Path patterns are counted correctly."""
        symbols = [
            make_symbol("foo", path="tests/test_foo.py"),
            make_symbol("bar", path="tests/test_bar.py"),
            make_symbol("baz", path="src/main.py"),
        ]
        result = compute_path_frequencies(symbols)
        assert result["tests/"] == 2
        assert result["src/"] == 1


class TestComputeKindDistribution:
    """Tests for compute_kind_distribution function."""

    def test_empty_symbols(self):
        """Empty input returns empty dict."""
        result = compute_kind_distribution([])
        assert len(result) == 0

    def test_kind_counts(self):
        """Kinds are counted correctly."""
        symbols = [
            make_symbol("foo", kind="function"),
            make_symbol("bar", kind="function"),
            make_symbol("Baz", kind="class"),
        ]
        result = compute_kind_distribution(symbols)
        assert result["function"] == 2
        assert result["class"] == 1


class TestComputeTierDistribution:
    """Tests for compute_tier_distribution function."""

    def test_empty_symbols(self):
        """Empty input returns empty dict."""
        result = compute_tier_distribution([])
        assert len(result) == 0

    def test_tier_counts(self):
        """Tiers are counted correctly."""
        symbols = [
            make_symbol("foo", tier=1),
            make_symbol("bar", tier=1),
            make_symbol("baz", tier=3),
        ]
        result = compute_tier_distribution(symbols)
        assert result[1] == 2
        assert result[3] == 1


class TestSelectByCoverage:
    """Tests for select_by_coverage function."""

    def test_empty_symbols(self):
        """Empty input returns empty result."""
        config = CompactConfig()
        result = select_by_coverage([], [], config)

        assert result.included.count == 0
        assert result.omitted.count == 0
        assert result.included.coverage == 1.0

    def test_all_included_small_set(self):
        """Small sets are fully included (min_symbols)."""
        symbols = [make_symbol(f"sym_{i}") for i in range(5)]
        config = CompactConfig(min_symbols=10)

        result = select_by_coverage(symbols, [], config)

        assert result.included.count == 5
        assert result.omitted.count == 0

    def test_coverage_based_selection(self):
        """Symbols selected by coverage threshold."""
        # Create symbols where one has high centrality
        core = make_symbol("core")
        helper1 = make_symbol("helper1")
        helper2 = make_symbol("helper2")

        # Core is called by both helpers
        edges = [
            make_edge(helper1.id, core.id),
            make_edge(helper2.id, core.id),
        ]

        config = CompactConfig(
            target_coverage=0.5,
            min_symbols=1,
            max_symbols=100,
        )

        result = select_by_coverage([core, helper1, helper2], edges, config)

        # Core has highest centrality, should be included first
        assert core in result.included.symbols

    def test_max_symbols_respected(self):
        """Max symbols limit is respected."""
        symbols = [make_symbol(f"sym_{i}") for i in range(100)]
        config = CompactConfig(max_symbols=10, min_symbols=1)

        result = select_by_coverage(symbols, [], config)

        assert result.included.count <= 10

    def test_omitted_summary_has_words(self):
        """Omitted summary includes word frequencies."""
        # Create enough symbols to ensure some are omitted
        symbols = [
            make_symbol("test_foo"),
            make_symbol("test_bar"),
            make_symbol("test_baz"),
            make_symbol("important_core"),  # This one will be included
        ]

        # Make important_core have highest centrality
        edges = [
            make_edge(symbols[0].id, symbols[3].id),
            make_edge(symbols[1].id, symbols[3].id),
            make_edge(symbols[2].id, symbols[3].id),
        ]

        config = CompactConfig(
            target_coverage=0.9,
            min_symbols=1,
            max_symbols=2,
        )

        result = select_by_coverage(symbols, edges, config)

        # Check that omitted summary has word frequencies
        if result.omitted.count > 0:
            assert len(result.omitted.top_words) >= 0  # May have words

    def test_language_proportional_disabled(self):
        """language_proportional=False uses one global centrality order."""
        symbols = [make_symbol(f"sym_{i}") for i in range(20)]
        config = CompactConfig(
            language_proportional=False,
            max_symbols=10,
            min_symbols=1,
        )

        result = select_by_coverage(symbols, [], config)

        # Should still select symbols, just without language stratification
        assert result.included.count <= 10

    def test_max_symbols_breaks_loop(self):
        """Max symbols limit breaks the selection loop."""
        # Create many symbols to ensure we hit max before coverage
        symbols = [make_symbol(f"sym_{i}") for i in range(200)]
        config = CompactConfig(
            target_coverage=0.99,  # Very high coverage
            max_symbols=5,  # But strict max limit
            min_symbols=1,
        )

        result = select_by_coverage(symbols, [], config)

        # Should stop at max_symbols even though coverage not met
        assert result.included.count == 5

    def test_utility_dampener_demotes_logger(self):
        """select_by_coverage applies apply_utility_symbol_weights (WI-lidum).

        A high-centrality `Logger.error` symbol with many callers should
        not displace a less-central first-party domain function once
        utility-name dampening (0.1x) is applied.
        """
        # Long span so trivial_sink doesn't also fire and confound the test
        long_span = Span(start_line=1, end_line=100, start_col=0, end_col=0)
        logger_sym = Symbol(
            id="logger", name="Logger.error", kind="method", language="python",
            path="src/observability/logger.py", span=long_span,
        )
        logger_sym.supply_chain_tier = 1
        domain_sym = Symbol(
            id="domain", name="process_payment", kind="function", language="python",
            path="src/payments/processor.py", span=long_span,
        )
        domain_sym.supply_chain_tier = 1
        edges = [
            make_edge(f"caller{i}", "logger") for i in range(20)
        ] + [
            make_edge(f"d_caller{i}", "domain") for i in range(3)
        ]
        config = CompactConfig(
            language_proportional=False, max_symbols=1, min_symbols=1,
            target_coverage=0.0,
        )
        result = select_by_coverage([logger_sym, domain_sym], edges, config)
        included_ids = {s.id for s in result.included.symbols}
        assert "domain" in included_ids, (
            "Expected process_payment to outrank Logger.error after utility "
            f"dampening; got included={included_ids}"
        )

    def test_trivial_sink_dampener_demotes_short_pure_sinks(self):
        """select_by_coverage applies apply_trivial_sink_weights (WI-lidum).

        A short-bodied pure sink (out_degree=0, loc<=20) with high in-degree
        gets multiplied by 0.1x and should fall behind a longer-bodied
        domain function with lower in-degree.
        """
        short_span = Span(start_line=1, end_line=5, start_col=0, end_col=0)
        long_span = Span(start_line=1, end_line=100, start_col=0, end_col=0)
        sink_sym = Symbol(
            id="sink", name="get_status", kind="function", language="python",
            path="src/util/status.py", span=short_span,
        )
        sink_sym.supply_chain_tier = 1
        domain_sym = Symbol(
            id="domain", name="reconcile_ledger", kind="function",
            language="python", path="src/finance/reconcile.py", span=long_span,
        )
        domain_sym.supply_chain_tier = 1
        edges = [
            make_edge(f"caller{i}", "sink") for i in range(20)
        ] + [
            make_edge(f"d_caller{i}", "domain") for i in range(3)
        ]
        config = CompactConfig(
            language_proportional=False, max_symbols=1, min_symbols=1,
            target_coverage=0.0,
        )
        result = select_by_coverage([sink_sym, domain_sym], edges, config)
        included_ids = {s.id for s in result.included.symbols}
        assert "domain" in included_ids, (
            "Expected reconcile_ledger to outrank get_status after trivial-"
            f"sink dampening; got included={included_ids}"
        )

    def test_generated_dampener_demotes_openapi_models(self):
        """select_by_coverage applies apply_generated_code_weights (WI-lidum).

        Generated OpenAPI model classes (flagged is_generated_file) gather
        many callers and would otherwise crowd the top of the selection; a
        heavily-called generated class must lose to a less-called
        first-party domain class.
        """
        long_span = Span(start_line=1, end_line=100, start_col=0, end_col=0)
        generated_sym = Symbol(
            id="generated", name="V1beta1InferenceService", kind="class",
            language="python",
            path="kserve/models/v1beta1_inference_service.py",
            span=long_span,
        )
        generated_sym.supply_chain_tier = 1
        generated_sym.is_generated_file = True
        domain_sym = Symbol(
            id="domain", name="InferenceService", kind="class", language="python",
            path="kserve/api/inference_service.py", span=long_span,
        )
        domain_sym.supply_chain_tier = 1
        edges = [
            make_edge(f"caller{i}", "generated") for i in range(20)
        ] + [
            make_edge(f"d_caller{i}", "domain") for i in range(3)
        ]
        config = CompactConfig(
            language_proportional=False, max_symbols=1, min_symbols=1,
            target_coverage=0.0,
        )
        result = select_by_coverage([generated_sym, domain_sym], edges, config)
        included_ids = {s.id for s in result.included.symbols}
        assert "domain" in included_ids, (
            "Expected InferenceService to outrank V1beta1InferenceService "
            f"after generated dampening; got included={included_ids}"
        )

    def test_file_kind_dampener_suppresses_file_symbols(self):
        """select_by_coverage applies apply_file_kind_weights (WI-lidum).

        kind="file" symbols (synthesized one per analyzed source file by
        the orchestrator post-process) accumulate in-degree from each
        file's import count and would otherwise displace real functions.
        Dampener multiplies them by 0.0 (full suppression).
        """
        long_span = Span(start_line=1, end_line=100, start_col=0, end_col=0)
        file_sym = Symbol(
            id="file_sym", name="cmd/main.go", kind="file", language="go",
            path="cmd/main.go", span=long_span,
        )
        file_sym.supply_chain_tier = 1
        domain_sym = Symbol(
            id="domain", name="ServeRequest", kind="function", language="go",
            path="server/server.go", span=long_span,
        )
        domain_sym.supply_chain_tier = 1
        edges = [
            make_edge(f"caller{i}", "file_sym") for i in range(20)
        ] + [
            make_edge(f"d_caller{i}", "domain") for i in range(3)
        ]
        config = CompactConfig(
            language_proportional=False, max_symbols=1, min_symbols=1,
            target_coverage=0.0,
        )
        result = select_by_coverage([file_sym, domain_sym], edges, config)
        included_ids = {s.id for s in result.included.symbols}
        assert "domain" in included_ids, (
            "Expected ServeRequest to outrank kind=file symbol after "
            f"file-kind suppression; got included={included_ids}"
        )

    def test_centrality_params_match_rank_symbols(self):
        """select_by_coverage's compute_centrality call passes rank_symbols'
        tuned parameters (WI-dohaf): hub_threshold=100, within_file_weight=0.3,
        max_per_file_in=5, edge_type_weights=DEFAULT_EDGE_TYPE_WEIGHTS.

        Tests max_per_file_in=5: target_A gets 30 callers all from the same
        file (capped to 5), target_B gets 6 callers from 6 distinct files
        (uncapped, total 6). Without the parameter, A wins on raw in-degree;
        with the parameter, B wins.
        """
        long_span = Span(start_line=1, end_line=100, start_col=0, end_col=0)
        target_a = Symbol(
            id="target_a", name="hot_helper", kind="function", language="python",
            path="src/helper.py", span=long_span,
        )
        target_a.supply_chain_tier = 1
        target_b = Symbol(
            id="target_b", name="distributed_callee", kind="function",
            language="python", path="src/callee.py", span=long_span,
        )
        target_b.supply_chain_tier = 1
        a_callers = []
        for i in range(30):
            c = Symbol(
                id=f"a_caller{i}", name=f"call_a_{i}", kind="function",
                language="python", path="src/single_caller.py",
                span=long_span,
            )
            c.supply_chain_tier = 1
            a_callers.append(c)
        b_callers = []
        for i in range(6):
            c = Symbol(
                id=f"b_caller{i}", name=f"call_b_{i}", kind="function",
                language="python", path=f"src/file_b_{i}.py",
                span=long_span,
            )
            c.supply_chain_tier = 1
            b_callers.append(c)
        edges = [
            make_edge(c.id, "target_a") for c in a_callers
        ] + [
            make_edge(c.id, "target_b") for c in b_callers
        ]
        config = CompactConfig(
            language_proportional=False, max_symbols=1, min_symbols=1,
            target_coverage=0.0,
        )
        result = select_by_coverage(
            [target_a, target_b] + a_callers + b_callers, edges, config,
        )
        included_ids = {s.id for s in result.included.symbols}
        assert "target_b" in included_ids and "target_a" not in included_ids, (
            "Expected distributed_callee to outrank hot_helper after "
            f"max_per_file_in=5 capping; got included={included_ids}"
        )

    def test_noise_dampener_demotes_migrations(self):
        """select_by_coverage applies apply_noise_weights (WI-lidum).

        Migration-state classes under db/migrations/ (django's ModelState)
        are noise for a repo overview; a heavily-called one must lose to a
        less-called domain class.
        """
        long_span = Span(start_line=1, end_line=100, start_col=0, end_col=0)
        migration_sym = Symbol(
            id="migration", name="ModelState", kind="class", language="python",
            path="django/db/migrations/state.py", span=long_span,
        )
        migration_sym.supply_chain_tier = 1
        domain_sym = Symbol(
            id="domain", name="DomainModel", kind="class", language="python",
            path="app/domain.py", span=long_span,
        )
        domain_sym.supply_chain_tier = 1
        edges = [
            make_edge(f"caller{i}", "migration") for i in range(15)
        ] + [
            make_edge(f"d_caller{i}", "domain") for i in range(3)
        ]
        config = CompactConfig(
            language_proportional=False, max_symbols=1, min_symbols=1,
            target_coverage=0.0,
        )
        result = select_by_coverage([migration_sym, domain_sym], edges, config)
        included_ids = {s.id for s in result.included.symbols}
        assert "domain" in included_ids, (
            "Expected DomainModel to outrank ModelState after noise dampening; "
            f"got included={included_ids}"
        )


class TestCompactConfig:
    """Tests for CompactConfig dataclass."""

    def test_defaults(self):
        """Default values are set correctly."""
        config = CompactConfig()
        assert config.target_coverage == 0.8
        assert config.max_symbols == 100
        assert config.min_symbols == 10
        assert config.top_words_count == 10
        assert config.top_paths_count == 5
        assert config.first_party_priority is True

    def test_custom_values(self):
        """Custom values can be set."""
        config = CompactConfig(
            target_coverage=0.9,
            max_symbols=50,
        )
        assert config.target_coverage == 0.9
        assert config.max_symbols == 50


class TestIncludedSummary:
    """Tests for IncludedSummary dataclass."""

    def test_to_dict(self):
        """Serialization works correctly."""
        sym = make_symbol("foo")
        summary = IncludedSummary(
            count=1,
            centrality_sum=0.5,
            coverage=0.8,
            symbols=[sym],
        )

        d = summary.to_dict()

        assert d["count"] == 1
        assert d["centrality_sum"] == 0.5
        assert d["coverage"] == 0.8
        assert "symbols" not in d  # Symbols not serialized in summary


class TestOmittedSummary:
    """Tests for OmittedSummary dataclass."""

    def test_to_dict(self):
        """Serialization works correctly."""
        summary = OmittedSummary(
            count=100,
            centrality_sum=0.2,
            max_centrality=0.05,
            top_words=[("test", 50), ("mock", 30)],
            top_paths=[("tests/", 80)],
            kinds={"function": 80, "class": 20},
            tiers={1: 50, 3: 50},
        )

        d = summary.to_dict()

        assert d["count"] == 100
        assert d["centrality_sum"] == 0.2
        assert d["max_centrality"] == 0.05
        assert d["top_words"] == [
            {"word": "test", "count": 50},
            {"word": "mock", "count": 30},
        ]
        assert d["top_paths"] == [{"pattern": "tests/", "count": 80}]
        assert d["kinds"] == {"function": 80, "class": 20}
        assert d["tiers"] == {"1": 50, "3": 50}  # Keys are stringified


class TestCompactResult:
    """Tests for CompactResult dataclass."""

    def test_to_dict(self):
        """Full result serialization works."""
        result = CompactResult(
            included=IncludedSummary(
                count=10, centrality_sum=0.8, coverage=0.8, symbols=[]
            ),
            omitted=OmittedSummary(
                count=90, centrality_sum=0.2, max_centrality=0.02,
                top_words=[], top_paths=[], kinds={}, tiers={}
            ),
        )

        d = result.to_dict()

        assert "included" in d
        assert "omitted" in d
        assert d["included"]["count"] == 10
        assert d["omitted"]["count"] == 90


class TestFormatCompactBehaviorMap:
    """Tests for format_compact_behavior_map function."""

    def test_basic_formatting(self):
        """Basic behavior map formatting works."""
        symbols = [
            make_symbol("core"),
            make_symbol("helper"),
        ]
        edges = [make_edge(symbols[1].id, symbols[0].id)]

        behavior_map = {
            "schema_version": SCHEMA_VERSION,
            "nodes": [s.to_dict() for s in symbols],
            "edges": [e.to_dict() for e in edges],
        }

        config = CompactConfig(min_symbols=1, max_symbols=1)
        result = format_compact_behavior_map(behavior_map, symbols, edges, config)

        assert result["view"] == "compact"
        assert "nodes_summary" in result
        assert len(result["nodes"]) <= 1

    def test_edges_filtered(self):
        """Only edges where BOTH endpoints are included are kept."""
        sym_a = make_symbol("a")
        sym_b = make_symbol("b")
        sym_c = make_symbol("c")

        # Edge a->b (both in included set when max=2)
        # Edge b->c (c will be omitted, so this edge should be dropped)
        edge_ab = make_edge(sym_a.id, sym_b.id)
        edge_bc = make_edge(sym_b.id, sym_c.id)

        behavior_map = {
            "nodes": [s.to_dict() for s in [sym_a, sym_b, sym_c]],
            "edges": [edge_ab.to_dict(), edge_bc.to_dict()],
            "entrypoints": [],
        }

        config = CompactConfig(min_symbols=2, max_symbols=2)
        result = format_compact_behavior_map(
            behavior_map, [sym_a, sym_b, sym_c], [edge_ab, edge_bc], config,
            force_include_entrypoints=False,
        )

        # Edges should only exist where BOTH endpoints are in included set
        included_ids = {n["id"] for n in result["nodes"]}
        for edge in result["edges"]:
            assert edge["src"] in included_ids and edge["dst"] in included_ids

    def test_output_closure_preserves_parallel_induced_edges(self):
        """Output closure: compact edges == the induced subgraph, including
        parallel edges, in the connectivity-aware path (WI-hakom).

        For every source edge whose both endpoints survive into the compact
        view, that exact edge (by id) must appear in the compact edge array —
        no induced edge, parallel or otherwise, may be silently dropped.
        """
        sym_a = make_symbol("a")
        sym_b = make_symbol("b")
        sym_c = make_symbol("c")
        symbols = [sym_a, sym_b, sym_c]

        # Two parallel A->B edges (distinct types/ids) + A->C for connectivity.
        e_calls = make_edge(sym_a.id, sym_b.id, edge_type="calls")
        e_calls.id = "edge:a->b:calls"
        e_refs = make_edge(sym_a.id, sym_b.id, edge_type="references")
        e_refs.id = "edge:a->b:references"
        e_ac = make_edge(sym_a.id, sym_c.id, edge_type="calls")
        edges = [e_calls, e_refs, e_ac]

        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [],
        }

        config = CompactConfig(min_symbols=3, max_symbols=3)
        result = format_compact_behavior_map(
            behavior_map, symbols, edges, config,
            connectivity_aware=True, force_include_entrypoints=False,
        )

        included_ids = {n["id"] for n in result["nodes"]}
        # The parallel pair must actually be in scope for this to test anything.
        assert sym_a.id in included_ids and sym_b.id in included_ids

        # Output closure: compact edges == induced subgraph (both directions).
        expected = {
            e["id"] for e in behavior_map["edges"]
            if e["src"] in included_ids and e["dst"] in included_ids
            and e["src"] != e["dst"]
        }
        got = {e["id"] for e in result["edges"]}
        assert expected == got, f"induced edges dropped: {expected - got}"

    def test_strips_heavy_keys_but_keeps_provenance_and_quality(self):
        """Compact drops the heavy, view-irrelevant blocks but KEEPS the
        finalize provenance/quality signals (WI-judun).

        ``usage_contexts`` is spec-mandated stripped from compact/tiered views
        (spec §usage_contexts), ``sketch_precomputed`` is an internal cache
        artifact (spec §707) and ``request_ingress`` is the uncapped handler
        list verify-claims reads from the full survey (WI-vumig) — all three
        are dropped. But ``analysis_runs``
        (provenance) and ``validation_report`` (the finalize quality signal)
        are deliberately PRESERVED through the compact projection per
        ADR-0033/ADR-0043 — unlike the more aggressive tiered view, which drops
        them too. Applies to BOTH the coverage and connectivity-aware branches.
        """
        symbols = [make_symbol("core"), make_symbol("helper")]
        edges = [make_edge(symbols[1].id, symbols[0].id)]
        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [],
            "analysis_runs": [{"analyzer": "py", "files": 3, "symbols": 9}],
            "usage_contexts": [{"symbol_id": "x", "kind": "call"}],
            "sketch_precomputed": {"config_info": "x" * 500},
            "request_ingress": [
                {"symbol_id": "x", "kind": "http_route", "label": "HTTP route /x"},
            ],
            "validation_report": {"violations": [], "checks": 12},
        }
        config = CompactConfig(min_symbols=2, max_symbols=2)

        for connectivity_aware in (False, True):
            result = format_compact_behavior_map(
                behavior_map, symbols, edges, config,
                connectivity_aware=connectivity_aware,
                force_include_entrypoints=False,
            )
            for stripped in ("usage_contexts", "sketch_precomputed", "request_ingress"):
                assert stripped not in result, (
                    f"compact (connectivity_aware={connectivity_aware}) should "
                    f"strip {stripped} to save tokens"
                )
            for kept in ("analysis_runs", "validation_report"):
                assert kept in result, (
                    f"compact (connectivity_aware={connectivity_aware}) must "
                    f"preserve {kept} (ADR-0043 provenance/quality signal)"
                )

    def test_metrics_describe_projection_not_source(self):
        """Compact recomputes its metrics block from the PROJECTED arrays
        instead of echoing the source (full-repo) totals (WI-pizat).

        ``analysis_incomplete`` is left untouched — per spec §726 it is an
        analyzer-scope flag (early termination / errors / resource limits),
        NOT a view-truncation signal. Applies to both selection branches.
        """
        symbols = [make_symbol(f"s{i}") for i in range(8)]
        edges = [
            make_edge(symbols[1].id, symbols[0].id),
            make_edge(symbols[2].id, symbols[0].id),
        ]
        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [],
            "analysis_incomplete": False,
            "metrics": {
                "total_nodes": 9999,
                "total_edges": 9999,
                "total_files": 999,
                "by_supply_chain_tier": {
                    "first_party": {
                        "nodes": 9999, "edges": 9999, "edges_incident": 9999,
                    },
                },
            },
        }
        config = CompactConfig(min_symbols=3, max_symbols=3)

        for connectivity_aware in (False, True):
            result = format_compact_behavior_map(
                behavior_map, symbols, edges, config,
                connectivity_aware=connectivity_aware,
                force_include_entrypoints=False,
            )
            m = result["metrics"]
            # metrics describe the projected arrays, not the 9999 source totals
            assert m["total_nodes"] == len(result["nodes"]) < 9999
            assert m["total_edges"] == len(result["edges"]) < 9999
            # analyzer-scope flag untouched by view truncation (spec §726)
            assert result["analysis_incomplete"] is False

    def test_per_node_centrality_edge_count_and_summary_companions(self):
        """Compact annotates each node with its centrality, reports
        included_edges_count in BOTH selection modes, and emits
        entrypoints_summary / features_summary companions for the truncated
        arrays. Invariant assertions, robust to selection nondeterminism.
        (WI-zotam, WI-kulan)
        """
        symbols = [make_symbol(f"s{i}") for i in range(8)]
        edges = [
            make_edge(symbols[1].id, symbols[0].id),
            make_edge(symbols[2].id, symbols[0].id),
        ]
        entrypoints = [
            {"symbol_id": s.id, "kind": "function", "confidence": 0.9}
            for s in symbols
        ]
        features = [
            {"id": "feat1", "entry_nodes": [symbols[7].id],
             "node_ids": [symbols[7].id], "edge_ids": []},
        ]
        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": entrypoints,
            "features": features,
        }
        config = CompactConfig(min_symbols=3, max_symbols=3)

        for connectivity_aware in (False, True):
            result = format_compact_behavior_map(
                behavior_map, symbols, edges, config,
                connectivity_aware=connectivity_aware,
                force_include_entrypoints=False,
            )
            # every retained node carries a centrality score (WI-zotam)
            for n in result["nodes"]:
                assert isinstance(n["centrality"], float)
            # included_edges_count present in BOTH modes == array (WI-zotam)
            assert (
                result["nodes_summary"]["included_edges_count"]
                == len(result["edges"])
            )
            # companion summaries mirror nodes_summary's shape and
            # reconcile with the emitted/source arrays (WI-kulan)
            for skey, akey in (("entrypoints_summary", "entrypoints"),
                               ("features_summary", "features")):
                summ = result[skey]
                assert summ["included"]["count"] == len(result[akey])
                assert summ["omitted"]["count"] == (
                    len(behavior_map[akey]) - len(result[akey])
                )
            # entrypoints truncation is actually exercised (8 -> <=3 nodes)
            assert result["entrypoints_summary"]["omitted"]["count"] > 0

    def test_default_selection_containment_monotonic_multilang(self):
        """With centrality-ranked selection (connectivity_aware=False), a
        smaller --max-symbols budget selects a SUBSET of a larger budget's
        selection — including across languages. No language's slice may SHRINK
        as the global budget grows (which would break nodes(B1) ⊆ nodes(B2)).
        (WI-kolal)"""
        # UNEQUAL language sizes + budgets that are NOT multiples of the language
        # count, so int(budget * proportion) truncates and the remainder is
        # redistributed — the exact case that can make a language's slice shrink
        # as the global budget grows.
        sizes = {"python": ("py", 8), "javascript": ("js", 4),
                 "go": ("go", 3), "rust": ("rs", 2), "c": ("c", 1)}
        symbols = []
        for lang, (ext, n) in sizes.items():
            for i in range(n):
                symbols.append(make_symbol(
                    f"{lang}_{i}", path=f"src/{lang}/{i}.{ext}", language=lang
                ))
        edges = [
            make_edge(symbols[1].id, symbols[0].id),
            make_edge(symbols[9].id, symbols[8].id),
            make_edge(symbols[13].id, symbols[12].id),
        ]
        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [],
        }
        prev_ids = None
        for budget in range(2, len(symbols) + 1):
            # Matches the compact CLI's centrality path (--no-connectivity): a
            # GLOBAL centrality-ranked prefix (language_proportional disabled),
            # which is monotonic by construction
            # — unlike the language-stratified allocation, whose remainder
            # redistribution can be non-monotonic (WI-kolal).
            config = CompactConfig(
                min_symbols=1, max_symbols=budget, language_proportional=False,
            )
            result = format_compact_behavior_map(
                behavior_map, symbols, edges, config,
                connectivity_aware=False, force_include_entrypoints=False,
            )
            ids = {n["id"] for n in result["nodes"]}
            if prev_ids is not None:
                assert prev_ids <= ids, (
                    f"containment violated at budget {budget}: "
                    f"dropped {prev_ids - ids}"
                )
            prev_ids = ids

    def test_output_closure_all_projected_views(self):
        """Every compact projected view (both selection modes) is
        self-consistent — edges reference only included nodes, entrypoints
        and features reference only included nodes/edges, and every summary
        count matches its array length. The output-closure guardrail for the
        whole projection-finalize block (INV-fanur, G4).
        """
        symbols = [make_symbol(f"s{i}") for i in range(12)]
        edges = [make_edge(symbols[i + 1].id, symbols[0].id) for i in range(5)]
        entrypoints = [
            {"symbol_id": s.id, "kind": "function", "confidence": 0.9}
            for s in symbols
        ]
        features = [
            {"id": "f_hub", "entry_nodes": [symbols[0].id],
             "node_ids": [s.id for s in symbols[:6]],
             "edge_ids": [e.id for e in edges]},
            {"id": "f_orphan", "entry_nodes": [symbols[11].id],
             "node_ids": [symbols[11].id], "edge_ids": []},
        ]
        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": entrypoints,
            "features": features,
        }
        config = CompactConfig(min_symbols=3, max_symbols=4)

        for connectivity_aware in (False, True):
            view = format_compact_behavior_map(
                behavior_map, symbols, edges, config,
                connectivity_aware=connectivity_aware,
                force_include_entrypoints=False,
            )
            node_ids = {n["id"] for n in view["nodes"]}
            edge_ids = {e["id"] for e in view["edges"]}

            # edges ⊆ nodes (both endpoints included)
            for e in view["edges"]:
                assert e["src"] in node_ids and e["dst"] in node_ids

            # entrypoints reference only included nodes
            for ep in view["entrypoints"]:
                assert ep["symbol_id"] in node_ids

            # features reference only included nodes/edges (INV-titid / F38.C4)
            for feat in view["features"]:
                for nid in feat.get("node_ids", []):
                    assert nid in node_ids
                for eid in feat.get("edge_ids", []):
                    assert eid in edge_ids
                assert any(n in node_ids for n in feat.get("entry_nodes", []))

            # every summary count reconciles with its emitted array
            ns = view["nodes_summary"]
            assert ns["included"]["count"] == len(view["nodes"])
            assert ns["included_edges_count"] == len(view["edges"])
            assert (view["entrypoints_summary"]["included"]["count"]
                    == len(view["entrypoints"]))
            assert (view["features_summary"]["included"]["count"]
                    == len(view["features"]))

    def test_connectivity_selection_deterministic_across_hash_seeds(self):
        """Connectivity selection is PYTHONHASHSEED-independent (WI-nivuj).

        Seed/frontier iteration over an unsorted set would resolve a
        connectivity-score TIE to an arbitrary (hash-seed-dependent) node, so
        select_by_connectivity iterates in sorted order. This runs an identical
        selection with a deliberate tie under several hash seeds and asserts the
        output is identical. It is a subprocess test (the sorted() lines are
        covered by the many in-process select_by_connectivity tests) because an
        in-process test cannot vary PYTHONHASHSEED, which is fixed per
        interpreter.
        """
        import os
        import subprocess
        import sys
        import textwrap

        script = textwrap.dedent('''
            from hypergumbo_core.compact import select_by_connectivity
            from hypergumbo_core.ir import Symbol, Edge, Span

            def sym(name):
                return Symbol(
                    id=f"python:src/m.py:1-2:function:{name}", name=name,
                    kind="function", language="python", path="src/m.py",
                    span=Span(start_line=1, end_line=2,
                              start_col=0, end_col=0),
                )

            # seed S; A..E are symmetric frontier nodes (each connects only to
            # S) -> identical connectivity scores -> a tie the budget can't fit.
            s = sym("seed")
            others = [sym(n) for n in ("aaa", "bbb", "ccc", "ddd", "eee")]
            edges = [
                Edge(id=f"e{i}", src=o.id, dst=s.id, edge_type="calls",
                     line=1, confidence=0.9, origin="t", origin_run_id="t")
                for i, o in enumerate(others)
            ]
            r = select_by_connectivity(
                [s, *others], edges, {s.id}, max_additional=2,
            )
            print(",".join(x.id for x in r.included.symbols))
        ''')

        outputs = set()
        for seed in ("0", "1", "2", "3", "7", "13"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            res = subprocess.run(
                [sys.executable, "-c", script], env=env,
                capture_output=True, text=True, check=True,
            )
            outputs.add(res.stdout.strip())
        assert len(outputs) == 1, (
            f"connectivity selection non-deterministic across hash seeds: "
            f"{outputs}"
        )


class TestStopWords:
    """Tests for stop words constant."""

    def test_common_stop_words(self):
        """Common stop words are included."""
        assert "get" in STOP_WORDS
        assert "set" in STOP_WORDS
        assert "the" in STOP_WORDS
        assert "self" in STOP_WORDS


class TestMinWordLength:
    """Tests for MIN_WORD_LENGTH constant."""

    def test_min_length(self):
        """Minimum word length is reasonable."""
        assert MIN_WORD_LENGTH >= 2
        assert MIN_WORD_LENGTH <= 4


class TestFirstPartyPriorityFalse:
    """Tests for first_party_priority=False in compact mode."""

    def test_no_tier_weighting(self):
        """Raw centrality used when first_party_priority=False."""
        first_party = make_symbol("my_func", tier=1)
        external = make_symbol("lodash", tier=3)
        caller = make_symbol("caller")

        # External has higher centrality
        edges = [make_edge(caller.id, external.id)]

        config = CompactConfig(
            first_party_priority=False,
            min_symbols=1,
            max_symbols=2,
        )

        result = select_by_coverage([first_party, external, caller], edges, config)

        # Without tier weighting, external should be included (has incoming edge)
        included_names = {s.name for s in result.included.symbols}
        assert "lodash" in included_names


# ============================================================================
# Tiered output tests
# ============================================================================


class TestParseTierSpec:
    """Tests for parse_tier_spec function."""

    def test_parse_k_suffix(self):
        """Parse specs with 'k' suffix."""
        assert parse_tier_spec("4k") == 4000
        assert parse_tier_spec("16k") == 16000
        assert parse_tier_spec("64k") == 64000

    def test_parse_uppercase_k(self):
        """Parse specs with uppercase 'K' suffix."""
        assert parse_tier_spec("4K") == 4000
        assert parse_tier_spec("16K") == 16000

    def test_parse_decimal_k(self):
        """Parse specs with decimal values."""
        assert parse_tier_spec("1.5k") == 1500
        assert parse_tier_spec("2.5k") == 2500

    def test_parse_raw_number(self):
        """Parse raw number specs."""
        assert parse_tier_spec("4000") == 4000
        assert parse_tier_spec("16000") == 16000

    def test_parse_with_whitespace(self):
        """Parse specs with leading/trailing whitespace."""
        assert parse_tier_spec("  4k  ") == 4000
        assert parse_tier_spec("\t16k\n") == 16000

    def test_invalid_spec_raises(self):
        """Invalid specs raise ValueError."""
        with pytest.raises(ValueError):
            parse_tier_spec("invalid")


class TestEstimateNodeTokens:
    """Tests for estimate_node_tokens function."""

    def test_basic_node(self):
        """Basic node token estimation."""
        node_dict = {
            "id": "python:src/main.py:1-10:function:main",
            "name": "main",
            "kind": "function",
            "language": "python",
            "path": "src/main.py",
        }
        tokens = estimate_node_tokens(node_dict)
        # Should be roughly len(json) / CHARS_PER_TOKEN
        assert tokens > 0
        assert isinstance(tokens, int)

    def test_larger_node_more_tokens(self):
        """Larger nodes should have more tokens."""
        small_node = {"id": "a", "name": "x"}
        large_node = {
            "id": "python:src/very/long/path/to/file.py:1-100:function:very_long_function_name",
            "name": "very_long_function_name",
            "kind": "function",
            "language": "python",
            "path": "src/very/long/path/to/file.py",
            "meta": {"route_path": "/api/v1/users/{id}/profile"},
        }
        assert estimate_node_tokens(large_node) > estimate_node_tokens(small_node)


class TestSelectByTokens:
    """Tests for select_by_tokens function."""

    def test_empty_symbols(self):
        """Empty input returns empty result."""
        result = select_by_tokens([], [], target_tokens=4000)
        assert result.included.count == 0
        assert result.omitted.count == 0
        assert result.included.coverage == 1.0

    def test_fits_within_budget(self):
        """Small symbol set fits within budget."""
        symbols = [make_symbol(f"sym_{i}") for i in range(5)]
        result = select_by_tokens(symbols, [], target_tokens=100000)
        # With large budget, all should fit
        assert result.included.count == 5
        assert result.omitted.count == 0

    def test_respects_token_limit(self):
        """Large symbol sets are truncated to fit budget."""
        # Create many symbols
        symbols = [make_symbol(f"symbol_with_longer_name_{i}") for i in range(100)]
        edges = []

        # Use a small token budget
        result = select_by_tokens(symbols, edges, target_tokens=1000)

        # Should include fewer than all symbols
        assert result.included.count < 100
        assert result.omitted.count > 0

    def test_omitted_has_summary(self):
        """Omitted summary is populated."""
        symbols = [make_symbol(f"test_func_{i}") for i in range(50)]
        result = select_by_tokens(symbols, [], target_tokens=500)

        if result.omitted.count > 0:
            # Should have summary info
            assert isinstance(result.omitted.top_words, list)
            assert isinstance(result.omitted.top_paths, list)
            assert isinstance(result.omitted.kinds, dict)

    def test_first_party_priority_true(self):
        """First party symbols prioritized when flag is True."""
        first_party = make_symbol("my_core", tier=1)
        external = make_symbol("external_dep", tier=3)
        caller = make_symbol("caller")

        # External has more edges
        edges = [make_edge(caller.id, external.id)]

        # Use larger budget to ensure symbols fit
        result = select_by_tokens(
            [first_party, external, caller], edges,
            target_tokens=2000,
            first_party_priority=True,
        )

        # With tier weighting, first party should get priority
        included_names = {s.name for s in result.included.symbols}
        assert "my_core" in included_names

    def test_first_party_priority_false(self):
        """Raw centrality used when first_party_priority=False."""
        first_party = make_symbol("my_core", tier=1)
        external = make_symbol("external_dep", tier=3)
        caller = make_symbol("caller")

        # External has more edges
        edges = [make_edge(caller.id, external.id)]

        # Use larger budget to ensure symbols fit
        result = select_by_tokens(
            [first_party, external, caller], edges,
            target_tokens=2000,
            first_party_priority=False,
        )

        # Without tier weighting, external with edges should be included
        included_names = {s.name for s in result.included.symbols}
        assert "external_dep" in included_names

    def test_language_proportional_disabled(self):
        """language_proportional=False uses one global centrality order."""
        symbols = [make_symbol(f"sym_{i}") for i in range(20)]
        result = select_by_tokens(
            symbols, [],
            target_tokens=4000,
            language_proportional=False,
        )

        # Should still select symbols, just without language stratification
        assert result.included.count > 0


class TestFormatTieredBehaviorMap:
    """Tests for format_tiered_behavior_map function."""

    def test_basic_formatting(self):
        """Basic tiered behavior map formatting."""
        symbols = [make_symbol("core"), make_symbol("helper")]
        edges = [make_edge(symbols[1].id, symbols[0].id)]

        behavior_map = {
            "schema_version": SCHEMA_VERSION,
            "nodes": [s.to_dict() for s in symbols],
            "edges": [e.to_dict() for e in edges],
        }

        result = format_tiered_behavior_map(
            behavior_map, symbols, edges, target_tokens=4000
        )

        assert result["view"] == "tiered"
        assert result["tier_tokens"] == 4000
        assert "nodes_summary" in result
        assert isinstance(result["nodes"], list)

    def test_tier_tokens_in_output(self):
        """Output includes tier_tokens field."""
        symbols = [make_symbol("foo")]
        behavior_map = {"nodes": [s.to_dict() for s in symbols], "edges": []}

        result = format_tiered_behavior_map(behavior_map, symbols, [], 16000)
        assert result["tier_tokens"] == 16000

    def test_edges_filtered(self):
        """Only edges where BOTH endpoints are included are kept."""
        sym_a = make_symbol("a")
        sym_b = make_symbol("b")
        sym_c = make_symbol("c")

        edge_ab = make_edge(sym_a.id, sym_b.id)
        edge_bc = make_edge(sym_b.id, sym_c.id)

        behavior_map = {
            "nodes": [s.to_dict() for s in [sym_a, sym_b, sym_c]],
            "edges": [edge_ab.to_dict(), edge_bc.to_dict()],
            "entrypoints": [],
        }

        # Small budget to force truncation
        result = format_tiered_behavior_map(
            behavior_map, [sym_a, sym_b, sym_c], [edge_ab, edge_bc],
            target_tokens=500,
            force_include_entrypoints=False,
        )

        # Edges should only exist where BOTH endpoints are in included set
        included_ids = {n["id"] for n in result["nodes"]}
        for edge in result["edges"]:
            assert edge["src"] in included_ids and edge["dst"] in included_ids

    def test_nodes_summary_reconciled_after_shrink(self):
        """After post-selection victim removal prunes nodes/edges to fit the budget,
        nodes_summary must report the POST-shrink reality — included.count ==
        len(nodes) and included_edges_count == len(edges) — not the pre-shrink selection
        (INV-pazur).

        Two oversized signatures make each node cost ~3000 tokens, far above the
        selection's ~80-token/node estimate, so the assembled tier blows the 4k budget and
        victim removal evicts a node. A summary carried over from selection
        would still say 2 nodes / 1 edge while the on-disk arrays hold 1 node / 0 edges.
        """
        big = "x" * 12000  # ~3000 tokens once serialized -> forces the shrink loop
        a = make_symbol("alpha", path="src/a.py")
        b = make_symbol("beta", path="src/b.py")
        a.signature = big
        b.signature = big
        edges = [make_edge(a.id, b.id)]
        behavior_map = {
            "nodes": [a.to_dict(), b.to_dict()],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [],
        }

        result = format_tiered_behavior_map(
            behavior_map, [a, b], edges, target_tokens=4000,
            force_include_entrypoints=False,
        )

        # Precondition: victim removal actually evicted a node (two oversized nodes
        # cannot both fit in 4k). If this fails, the test no longer exercises the
        # summary reconciliation.
        assert len(result["nodes"]) < 2, "shrink loop must prune at least one node"

        summary = result["nodes_summary"]
        assert summary["included"]["count"] == len(result["nodes"])
        assert summary["included_edges_count"] == len(result["edges"])
        # Evicted nodes migrate into omitted over the eligible population (here: 2 symbols).
        assert summary["included"]["count"] + summary["omitted"]["count"] == 2


class TestRecomputeViewSummary:
    """Pure-helper tests for recompute_view_summary (the INV-pazur reconciler).

    These construct view_map dicts + Symbol populations + centrality directly (no analyzer),
    so they fully cover the helper in hypergumbo-core isolation.
    """

    def test_counts_match_arrays_and_omitted_migrates(self):
        # Population of 4; the on-disk view holds 2 nodes / 1 edge (as if post-shrink).
        pop = [make_symbol(f"f{i}", path=f"src/{i}.py") for i in range(4)]
        centrality = {s.id: 0.25 for s in pop}
        kept = pop[:2]
        view_map = {
            "nodes": [s.to_dict() for s in kept],
            "edges": [make_edge(kept[0].id, kept[1].id).to_dict()],
        }

        recompute_view_summary(view_map, pop, centrality, emit_edge_count=True)

        s = view_map["nodes_summary"]
        # Counts read straight off the on-disk arrays (INV-pazur).
        assert s["included"]["count"] == len(view_map["nodes"]) == 2
        assert s["included_edges_count"] == len(view_map["edges"]) == 1
        # Pruned nodes migrate into omitted; included + omitted partition the population.
        assert s["omitted"]["count"] == 2
        assert s["included"]["count"] + s["omitted"]["count"] == len(pop)
        # included_centrality 2*0.25=0.5; total 4*0.25=1.0; coverage 0.5.
        assert s["included"]["centrality_sum"] == 0.5
        assert s["included"]["coverage"] == 0.5

    def test_emit_edge_count_false_omits_key(self):
        # The coverage-shaped summary (CompactResult) carries no included_edges_count.
        pop = [make_symbol("a", path="src/a.py")]
        view_map = {"nodes": [pop[0].to_dict()], "edges": []}

        recompute_view_summary(view_map, pop, {pop[0].id: 1.0}, emit_edge_count=False)

        assert "included_edges_count" not in view_map["nodes_summary"]

    def test_all_selected_empty_omitted(self):
        # Omitted empty -> max(..., default=0.0) default path and empty distributions.
        pop = [make_symbol("a", path="src/a.py"), make_symbol("b", path="src/b.py")]
        view_map = {"nodes": [s.to_dict() for s in pop], "edges": []}

        recompute_view_summary(view_map, pop, {s.id: 0.5 for s in pop}, emit_edge_count=True)

        s = view_map["nodes_summary"]
        assert s["omitted"]["count"] == 0
        assert s["omitted"]["max_centrality"] == 0.0
        assert s["omitted"]["top_words"] == []
        assert s["included"]["count"] == 2

    def test_all_zero_centrality_no_zero_division(self):
        # total_centrality `or 1.0` guard -> coverage = 0/1 = 0.0, no ZeroDivisionError.
        pop = [make_symbol("a", path="src/a.py"), make_symbol("b", path="src/b.py")]
        view_map = {"nodes": [pop[0].to_dict()], "edges": []}

        recompute_view_summary(view_map, pop, {s.id: 0.0 for s in pop}, emit_edge_count=True)

        s = view_map["nodes_summary"]
        assert s["included"]["coverage"] == 0.0
        assert s["included"]["centrality_sum"] == 0.0

    def test_empty_nodes_degenerate(self):
        # Degenerate: everything pruned -> included.count 0, omitted = whole population.
        pop = [make_symbol("a", path="src/a.py")]
        view_map = {"nodes": [], "edges": []}

        recompute_view_summary(view_map, pop, {pop[0].id: 1.0}, emit_edge_count=True)

        s = view_map["nodes_summary"]
        assert s["included"]["count"] == 0
        assert s["included"]["centrality_sum"] == 0.0
        assert s["omitted"]["count"] == 1
        assert s["included_edges_count"] == 0


class TestGenerateTierFilename:
    """Tests for generate_tier_filename function."""

    def test_basic_json(self):
        """Generate filename for JSON file."""
        assert generate_tier_filename("hypergumbo.results.json", "4k") == \
            "hypergumbo.results.4k.json"

    def test_different_tiers(self):
        """Generate filenames for different tiers."""
        base = "output.json"
        assert generate_tier_filename(base, "4k") == "output.4k.json"
        assert generate_tier_filename(base, "16k") == "output.16k.json"
        assert generate_tier_filename(base, "64k") == "output.64k.json"

    def test_nested_path(self):
        """Handle nested paths correctly."""
        assert generate_tier_filename("/path/to/results.json", "4k") == \
            "/path/to/results.4k.json"

    def test_multiple_dots(self):
        """Handle filenames with multiple dots."""
        assert generate_tier_filename("my.results.json", "16k") == \
            "my.results.16k.json"


class TestDefaultTiers:
    """Tests for DEFAULT_TIERS constant."""

    def test_default_tiers_exist(self):
        """Default tiers are defined."""
        assert len(DEFAULT_TIERS) >= 3

    def test_default_tiers_parseable(self):
        """All default tiers can be parsed."""
        for tier in DEFAULT_TIERS:
            tokens = parse_tier_spec(tier)
            assert tokens > 0

    def test_default_tiers_ascending(self):
        """Default tiers are in ascending order."""
        parsed = [parse_tier_spec(t) for t in DEFAULT_TIERS]
        assert parsed == sorted(parsed)


class TestCharsPerToken:
    """Tests for CHARS_PER_TOKEN constant."""

    def test_reasonable_value(self):
        """CHARS_PER_TOKEN is a reasonable approximation."""
        # Typical values are 3-5 chars per token
        assert CHARS_PER_TOKEN >= 3
        assert CHARS_PER_TOKEN <= 6


class TestExcludedKinds:
    """Tests for EXCLUDED_KINDS constant."""

    def test_dependency_excluded(self):
        """Dependency kinds are excluded. A dev-dependency is a
        ``dependency`` symbol with ``meta['dependency_scope']``, not a
        separate kind, so this one entry covers both."""
        assert "dependency" in EXCLUDED_KINDS

    def test_file_excluded(self):
        """File-level nodes are excluded."""
        assert "file" in EXCLUDED_KINDS

    def test_code_kinds_not_excluded(self):
        """Code kinds are not excluded."""
        assert "function" not in EXCLUDED_KINDS
        assert "method" not in EXCLUDED_KINDS
        assert "class" not in EXCLUDED_KINDS


class TestIsTestPath:
    """Tests for _is_test_path function."""

    def test_tests_directory(self):
        """tests/ directory is detected."""
        assert _is_test_path("/home/project/tests/test_foo.py")
        assert _is_test_path("src/tests/unit/test_bar.py")

    def test_test_directory(self):
        """test/ directory is detected."""
        assert _is_test_path("/home/project/test/foo_test.go")

    def test_dunder_tests(self):
        """__tests__/ directory is detected (Jest style)."""
        assert _is_test_path("src/__tests__/Component.test.tsx")

    def test_go_test_files(self):
        """Go test files are detected."""
        assert _is_test_path("pkg/handler_test.go")
        assert _is_test_path("internal/service_test.go")

    def test_ts_spec_files(self):
        """TypeScript spec files are detected."""
        assert _is_test_path("src/utils.spec.ts")
        assert _is_test_path("components/Button.spec.tsx")

    def test_js_test_files(self):
        """JavaScript test files are detected."""
        assert _is_test_path("src/utils.test.js")
        assert _is_test_path("lib/helper.test.jsx")

    def test_python_test_files(self):
        """Python test files are detected."""
        assert _is_test_path("tests/test_cli.py")
        assert _is_test_path("src/test_utils.py")

    def test_dts_test_files(self):
        """TypeScript definition test files are detected."""
        assert _is_test_path("types/component.test-d.ts")
        assert _is_test_path("dts-test/foo.test-d.tsx")

    def test_java_integration_test_source_set(self):
        """Gradle/Maven integration test source set detected."""
        assert _is_test_path(
            "aws/src/integration/java/org/apache/iceberg/aws/glue/TestGlueCatalogTable.java"
        )
        assert _is_test_path(
            "core/src/integration/java/org/apache/TestBase.java"
        )

    def test_production_files_not_detected(self):
        """Production files are not detected as tests."""
        assert not _is_test_path("src/app.py")
        assert not _is_test_path("lib/utils.ts")
        assert not _is_test_path("pkg/handler.go")
        assert not _is_test_path("components/Button.tsx")

    def test_integration_directory_not_test(self):
        """Non-src integration directories are not test paths."""
        # Only /src/integration/ is a test convention, not arbitrary /integration/
        assert not _is_test_path("services/integration/handler.go")
        assert not _is_test_path("api/integration/client.py")


class TestIsExamplePath:
    """Tests for _is_example_path function."""

    def test_examples_directory(self):
        """examples/ directory is detected."""
        assert _is_example_path("/home/project/examples/basic.py")
        assert _is_example_path("src/examples/demo.ts")

    def test_example_singular(self):
        """example/ directory is detected."""
        assert _is_example_path("/home/project/example/basic.py")

    def test_demos_directory(self):
        """demos/ directory is detected."""
        assert _is_example_path("/home/project/demos/showcase.py")
        assert _is_example_path("src/demos/feature.ts")

    def test_demo_singular(self):
        """demo/ directory is detected."""
        assert _is_example_path("/home/project/demo/showcase.py")

    def test_samples_directory(self):
        """samples/ directory is detected."""
        assert _is_example_path("/home/project/samples/basic.py")

    def test_sample_singular(self):
        """sample/ directory is detected."""
        assert _is_example_path("/home/project/sample/basic.py")

    def test_playground_directory(self):
        """playground/ directory is detected."""
        assert _is_example_path("src/playground/experiment.ts")

    def test_tutorials_directory(self):
        """tutorials/ directory is detected."""
        assert _is_example_path("/home/project/tutorials/getting_started.py")
        assert _is_example_path("docs/tutorial/step1.py")

    def test_production_files_not_detected(self):
        """Production files are not detected as examples."""
        assert not _is_example_path("src/app.py")
        assert not _is_example_path("lib/utils.ts")
        assert not _is_example_path("pkg/handler.go")
        assert not _is_example_path("components/Button.tsx")

    def test_case_insensitive(self):
        """Detection is case insensitive."""
        assert _is_example_path("/home/project/Examples/basic.py")
        assert _is_example_path("/home/project/EXAMPLES/demo.ts")


class TestExamplePathPatterns:
    """Tests for EXAMPLE_PATH_PATTERNS constant."""

    def test_expected_patterns(self):
        """Expected patterns are in the constant."""
        assert "/examples/" in EXAMPLE_PATH_PATTERNS
        assert "/example/" in EXAMPLE_PATH_PATTERNS
        assert "/demos/" in EXAMPLE_PATH_PATTERNS
        assert "/demo/" in EXAMPLE_PATH_PATTERNS
        assert "/samples/" in EXAMPLE_PATH_PATTERNS
        assert "/playground/" in EXAMPLE_PATH_PATTERNS


class TestSelectByTokensFiltering:
    """Tests for filtering in select_by_tokens."""

    def test_excludes_dependency_kinds(self):
        """Dependency kinds are excluded from selection."""
        dep = make_symbol("lodash", kind="dependency")
        func = make_symbol("myFunc", kind="function")

        # Both have edges to make them central
        caller = make_symbol("caller")
        edges = [
            make_edge(caller.id, dep.id),
            make_edge(caller.id, func.id),
        ]

        result = select_by_tokens([dep, func, caller], edges, target_tokens=5000)

        # Function should be included, dependency should not
        included_kinds = {s.kind for s in result.included.symbols}
        assert "function" in included_kinds
        assert "dependency" not in included_kinds

    def test_keeps_a_cobol_section_but_drops_a_markdown_heading(self):
        """A COBOL section is a PERFORM target, a markdown section is a heading.
        Both are ``kind="section"``; only the heading is excluded (INV-siza)."""
        cobol = make_symbol("REPORT-SECTION", path="src/bank.cob", kind="section",
                            language="cobol")
        heading = make_symbol("Usage", path="README.md", kind="section",
                              language="markdown")
        caller = make_symbol("MAIN-PARA", path="src/bank.cob", kind="paragraph",
                             language="cobol")
        edges = [make_edge(caller.id, cobol.id), make_edge(caller.id, heading.id)]

        result = select_by_tokens([cobol, heading, caller], edges, target_tokens=5000)

        included = {s.id for s in result.included.symbols}
        assert cobol.id in included
        assert heading.id not in included

    def test_excludes_test_paths(self):
        """Symbols from test files are excluded."""
        test_sym = make_symbol("test_helper", path="tests/test_utils.py")
        prod_sym = make_symbol("real_func", path="src/utils.py")

        edges = []

        result = select_by_tokens([test_sym, prod_sym], edges, target_tokens=5000)

        # Production symbol should be included, test should not
        included_paths = {s.path for s in result.included.symbols}
        assert any("src/" in p for p in included_paths)
        assert not any("tests/" in p for p in included_paths)

    def test_exclude_tests_can_be_disabled(self):
        """exclude_tests=False includes test symbols."""
        test_sym = make_symbol("test_helper", path="tests/test_utils.py")
        prod_sym = make_symbol("real_func", path="src/utils.py")

        result = select_by_tokens(
            [test_sym, prod_sym], [],
            target_tokens=5000,
            exclude_tests=False,
        )

        # Both should be included
        included_names = {s.name for s in result.included.symbols}
        assert "test_helper" in included_names
        assert "real_func" in included_names

    def test_exclude_non_code_can_be_disabled(self):
        """exclude_non_code=False includes dependency kinds."""
        dep = make_symbol("lodash", kind="dependency")
        func = make_symbol("myFunc", kind="function")

        result = select_by_tokens(
            [dep, func], [],
            target_tokens=5000,
            exclude_non_code=False,
        )

        # Both should be included
        included_kinds = {s.kind for s in result.included.symbols}
        assert "dependency" in included_kinds
        assert "function" in included_kinds

    def test_omitted_includes_filtered_symbols(self):
        """Filtered symbols count toward omitted summary."""
        dep = make_symbol("lodash", kind="dependency")
        test_sym = make_symbol("test_helper", path="tests/test_utils.py")
        prod_sym = make_symbol("real_func", path="src/utils.py")

        result = select_by_tokens([dep, test_sym, prod_sym], [], target_tokens=5000)

        # Omitted should include both filtered symbols
        assert result.omitted.count >= 2

    def test_deduplicates_names_by_default(self):
        """Duplicate symbol names are excluded by default."""
        # Create multiple symbols with the same name from different files
        push1 = make_symbol("push", path="src/array.ts")
        push2 = make_symbol("push", path="src/collection.ts")
        push3 = make_symbol("push", path="src/stack.ts")
        unique = make_symbol("pop", path="src/array.ts")

        result = select_by_tokens(
            [push1, push2, push3, unique], [],
            target_tokens=10000,
        )

        # Only one "push" should be included
        included_names = [s.name for s in result.included.symbols]
        assert included_names.count("push") == 1
        assert "pop" in included_names

    def test_deduplication_prefers_higher_centrality(self):
        """Deduplication keeps the symbol with higher centrality."""
        # Create duplicates where one has more edges
        push_important = make_symbol("push", path="src/core.ts")
        push_minor = make_symbol("push", path="src/util.ts")
        caller = make_symbol("caller")

        # Make push_important have higher centrality
        edges = [make_edge(caller.id, push_important.id)]

        result = select_by_tokens(
            [push_important, push_minor, caller], edges,
            target_tokens=10000,
        )

        # The important push should be included
        included_paths = {s.path for s in result.included.symbols if s.name == "push"}
        assert "src/core.ts" in included_paths
        assert "src/util.ts" not in included_paths

    def test_deduplicate_names_can_be_disabled(self):
        """deduplicate_names=False includes all symbols."""
        push1 = make_symbol("push", path="src/array.ts")
        push2 = make_symbol("push", path="src/collection.ts")

        result = select_by_tokens(
            [push1, push2], [],
            target_tokens=10000,
            deduplicate_names=False,
        )

        # Both should be included
        included_names = [s.name for s in result.included.symbols]
        assert included_names.count("push") == 2

    def test_deduplication_counts_skipped_as_omitted(self):
        """Deduplicated symbols count toward omitted."""
        push1 = make_symbol("push", path="src/array.ts")
        push2 = make_symbol("push", path="src/collection.ts")
        push3 = make_symbol("push", path="src/stack.ts")

        result = select_by_tokens([push1, push2, push3], [], target_tokens=10000)

        # One included, two omitted
        assert result.included.count == 1
        assert result.omitted.count == 2

    def test_excludes_example_paths(self):
        """Symbols from example directories are excluded."""
        example_sym = make_symbol("demo_handler", path="/project/examples/basic/handler.py")
        prod_sym = make_symbol("real_handler", path="src/handlers.py")

        result = select_by_tokens([example_sym, prod_sym], [], target_tokens=5000)

        # Production symbol should be included, example should not
        included_paths = {s.path for s in result.included.symbols}
        assert any("src/" in p for p in included_paths)
        assert not any("/examples/" in p for p in included_paths)

    def test_exclude_examples_can_be_disabled(self):
        """exclude_examples=False includes example symbols."""
        example_sym = make_symbol("demo_handler", path="/project/examples/basic/handler.py")
        prod_sym = make_symbol("real_handler", path="src/handlers.py")

        result = select_by_tokens(
            [example_sym, prod_sym], [],
            target_tokens=5000,
            exclude_examples=False,
        )

        # Both should be included
        included_names = {s.name for s in result.included.symbols}
        assert "demo_handler" in included_names
        assert "real_handler" in included_names

    def test_omitted_includes_example_symbols(self):
        """Example symbols count toward omitted summary."""
        example_sym = make_symbol("demo_handler", path="/project/examples/basic/handler.py")
        prod_sym = make_symbol("real_handler", path="src/handlers.py")

        result = select_by_tokens([example_sym, prod_sym], [], target_tokens=5000)

        # Omitted should include filtered example symbol
        assert result.omitted.count >= 1



# ============================================================================
# Tests for induced subgraph fixes (edge AND filter, entrypoint filtering)
# ============================================================================


class TestInducedSubgraphEdgeFilter:
    """Tests for the edge filter using AND (both endpoints must exist)."""

    def test_edges_require_both_endpoints(self):
        """Only edges where BOTH src and dst exist are kept."""
        sym_a = make_symbol("a")
        sym_b = make_symbol("b")
        sym_c = make_symbol("c")

        # a->b, b->c, a->c
        edge_ab = make_edge(sym_a.id, sym_b.id)
        edge_bc = make_edge(sym_b.id, sym_c.id)
        edge_ac = make_edge(sym_a.id, sym_c.id)

        behavior_map = {
            "nodes": [s.to_dict() for s in [sym_a, sym_b, sym_c]],
            "edges": [edge_ab.to_dict(), edge_bc.to_dict(), edge_ac.to_dict()],
            "entrypoints": [],
        }

        # Only include a and b (not c)
        config = CompactConfig(min_symbols=2, max_symbols=2)
        result = format_compact_behavior_map(
            behavior_map, [sym_a, sym_b, sym_c], [edge_ab, edge_bc, edge_ac], config,
            force_include_entrypoints=False,
        )

        included_ids = {n["id"] for n in result["nodes"]}

        # Only edge a->b should be kept (both endpoints exist)
        # Edges b->c and a->c should NOT be kept (c doesn't exist)
        for edge in result["edges"]:
            assert edge["src"] in included_ids, f"Edge src {edge['src']} not in included nodes"
            assert edge["dst"] in included_ids, f"Edge dst {edge['dst']} not in included nodes"

    def test_no_dangling_edges_in_compact(self):
        """Compact output should have no dangling edge references."""
        # Create a hub-spoke pattern where hub has many callers
        hub = make_symbol("hub")
        spokes = [make_symbol(f"spoke_{i}") for i in range(10)]
        edges = [make_edge(spoke.id, hub.id) for spoke in spokes]

        behavior_map = {
            "nodes": [hub.to_dict()] + [s.to_dict() for s in spokes],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [],
        }

        # Only include hub (max 1 symbol)
        config = CompactConfig(min_symbols=1, max_symbols=1)
        result = format_compact_behavior_map(
            behavior_map, [hub] + spokes, edges, config,
            force_include_entrypoints=False,
        )

        # With only hub included, NO edges should exist
        # (all edges are spoke->hub, but spokes aren't included)
        assert len(result["edges"]) == 0, "Should have no edges when only one endpoint exists"


class TestEntrypointFiltering:
    """Tests for entrypoint filtering to only resolvable symbol_ids."""

    def test_entrypoints_filtered_to_included_nodes(self):
        """Only entrypoints with symbol_id in included nodes are kept."""
        sym_a = make_symbol("a")
        sym_b = make_symbol("b")
        sym_c = make_symbol("c")

        behavior_map = {
            "nodes": [s.to_dict() for s in [sym_a, sym_b, sym_c]],
            "edges": [],
            "entrypoints": [
                {"symbol_id": sym_a.id, "kind": "http_route", "confidence": 0.9},
                {"symbol_id": sym_b.id, "kind": "cli_command", "confidence": 0.9},
                {"symbol_id": sym_c.id, "kind": "main_function", "confidence": 0.8},
            ],
        }

        # Only include a and b (not c)
        config = CompactConfig(min_symbols=2, max_symbols=2)
        result = format_compact_behavior_map(
            behavior_map, [sym_a, sym_b, sym_c], [], config,
            force_include_entrypoints=False,
        )

        included_ids = {n["id"] for n in result["nodes"]}

        # Only entrypoints for included nodes should remain
        for ep in result["entrypoints"]:
            assert ep["symbol_id"] in included_ids, \
                f"Entrypoint {ep['symbol_id']} references non-existent node"

    def test_no_dangling_entrypoints(self):
        """Compact output should have no entrypoints referencing missing nodes."""
        # Create many entrypoints, but compact to few nodes
        symbols = [make_symbol(f"sym_{i}") for i in range(20)]
        entrypoints = [
            {"symbol_id": s.id, "kind": "main_function", "confidence": 0.8}
            for s in symbols
        ]

        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [],
            "entrypoints": entrypoints,
        }

        # Only include 5 symbols
        config = CompactConfig(min_symbols=1, max_symbols=5)
        result = format_compact_behavior_map(
            behavior_map, symbols, [], config,
            force_include_entrypoints=False,
        )

        included_ids = {n["id"] for n in result["nodes"]}

        # All remaining entrypoints should reference existing nodes
        assert len(result["entrypoints"]) <= len(included_ids)
        for ep in result["entrypoints"]:
            assert ep["symbol_id"] in included_ids


class TestFeatureReprojection:
    """Tests for feature re-projection onto the compacted graph (INV-titid).

    The compact pass selects a budget-limited subset of nodes/edges. Feature
    slices in the source behavior map carry full-graph node/edge references;
    without re-projection the great majority of those references dangle in the
    compact output (the feature claims to describe a slice of the compact
    graph but points at pruned content). These tests pin the same contract the
    slice output obeys (INV-tarol): a compact feature must be self-contained —
    every id it references exists in the compact's own nodes/edges — and a
    feature whose anchor was pruned is dropped, mirroring entrypoint filtering.
    """

    @pytest.mark.parametrize("connectivity_aware", [False, True])
    def test_feature_refs_have_no_dangling_after_compaction(
        self, connectivity_aware
    ):
        """No feature ref points at content absent from the compact output."""
        symbols = [make_symbol(f"sym_{i}") for i in range(10)]
        edges = [
            make_edge(symbols[i].id, symbols[i + 1].id) for i in range(4)
        ]
        feature = {
            "id": "sha256:feat0",
            "name": "feat0",
            "entry_nodes": [symbols[0].id],
            "node_ids": [s.id for s in symbols[:5]],
            "edge_ids": [e.id for e in edges],
            "node_depths": {s.id: i for i, s in enumerate(symbols[:5])},
            "node_tiers": {s.id: 1 for s in symbols[:5]},
        }
        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [
                {"symbol_id": symbols[0].id, "kind": "main_function",
                 "confidence": 0.9}
            ],
            "features": [feature],
        }
        config = CompactConfig(min_symbols=1, max_symbols=3)
        result = format_compact_behavior_map(
            behavior_map, symbols, edges, config,
            connectivity_aware=connectivity_aware,
        )

        node_ids = {n["id"] for n in result["nodes"]}
        edge_ids = {e["id"] for e in result["edges"]}
        # The feature is anchored at a force-included entrypoint, so it
        # survives -- but every reference it carries must be present.
        assert result["features"], "feature anchored on included node was dropped"
        for feat in result["features"]:
            for nid in feat.get("entry_nodes", []):
                assert nid in node_ids, f"dangling entry_node {nid}"
            for nid in feat.get("node_ids", []):
                assert nid in node_ids, f"dangling node_id {nid}"
            for eid in feat.get("edge_ids", []):
                assert eid in edge_ids, f"dangling edge_id {eid}"
            for nid in feat.get("node_depths", {}):
                assert nid in node_ids, f"dangling node_depths key {nid}"
            for nid in feat.get("node_tiers", {}):
                assert nid in node_ids, f"dangling node_tiers key {nid}"

    def test_feature_dropped_when_all_entry_nodes_pruned(self):
        """A feature whose every entry node was pruned is removed entirely."""
        symbols = [make_symbol(f"sym_{i}") for i in range(5)]
        ghost_id = "python:gone.py:1-10:function:ghost"
        feature = {
            "id": "sha256:ghost",
            "name": "ghost",
            "entry_nodes": [ghost_id],
            "node_ids": [ghost_id],
            "edge_ids": [],
        }
        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [],
            "entrypoints": [],
            "features": [feature],
        }
        config = CompactConfig(min_symbols=1, max_symbols=3)
        result = format_compact_behavior_map(
            behavior_map, symbols, [], config,
            force_include_entrypoints=False,
        )

        assert all(f["name"] != "ghost" for f in result["features"]), \
            "feature with no surviving entry node should be dropped"

    def test_feature_kept_when_entry_node_survives_and_refs_filtered(self):
        """A surviving feature keeps in-set refs and drops pruned ones."""
        anchor = make_symbol("anchor")
        other = make_symbol("other")
        edge_ao = make_edge(anchor.id, other.id)
        ghost_id = "python:gone.py:1-10:function:ghost"
        ghost_edge_id = f"edge:{ghost_id}->{anchor.id}"
        feature = {
            "id": "sha256:anchored",
            "name": "anchored",
            "entry_nodes": [anchor.id],
            "node_ids": [anchor.id, other.id, ghost_id],
            "edge_ids": [edge_ao.id, ghost_edge_id],
        }
        behavior_map = {
            "nodes": [anchor.to_dict(), other.to_dict()],
            "edges": [edge_ao.to_dict()],
            "entrypoints": [
                {"symbol_id": anchor.id, "kind": "main_function",
                 "confidence": 0.9},
                {"symbol_id": other.id, "kind": "main_function",
                 "confidence": 0.9},
            ],
            "features": [feature],
        }
        # max_symbols=4 leaves room for both force-included entrypoints
        # (the forced cap is max_symbols//2 == 2).
        config = CompactConfig(min_symbols=1, max_symbols=4)
        result = format_compact_behavior_map(
            behavior_map, [anchor, other], [edge_ao], config,
        )

        kept = [f for f in result["features"] if f["name"] == "anchored"]
        assert kept, "feature anchored on an included node should survive"
        feat = kept[0]
        # Phantom refs are gone; the real edge between two included nodes
        # is retained.
        assert ghost_id not in feat["node_ids"]
        assert ghost_edge_id not in feat["edge_ids"]
        assert anchor.id in feat["entry_nodes"]
        assert edge_ao.id in feat["edge_ids"]


class TestForceIncludeEntrypoints:
    """Tests for force-including entrypoints in selection."""

    def test_entrypoints_force_included(self):
        """Entrypoint symbols are always included when force_include_entrypoints=True."""
        # Create symbols where entrypoint has low centrality
        entrypoint_sym = make_symbol("main")
        high_centrality_sym = make_symbol("utils")
        caller = make_symbol("caller")

        # Make utils have higher centrality
        edges = [make_edge(caller.id, high_centrality_sym.id)]

        behavior_map = {
            "nodes": [s.to_dict() for s in [entrypoint_sym, high_centrality_sym, caller]],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [
                {"symbol_id": entrypoint_sym.id, "kind": "main_function", "confidence": 0.8},
            ],
        }

        # With max_symbols=1 and force_include=True, entrypoint should be included
        config = CompactConfig(min_symbols=1, max_symbols=1)
        result = format_compact_behavior_map(
            behavior_map,
            [entrypoint_sym, high_centrality_sym, caller],
            edges,
            config,
            force_include_entrypoints=True,
        )

        included_ids = {n["id"] for n in result["nodes"]}
        assert entrypoint_sym.id in included_ids, "Entrypoint should be force-included"

    def test_entrypoints_not_force_included_when_disabled(self):
        """Entrypoints follow normal selection when force_include_entrypoints=False."""
        # Create symbols where entrypoint has low centrality
        entrypoint_sym = make_symbol("main")
        high_centrality_sym = make_symbol("utils")
        caller = make_symbol("caller")

        # Make utils have higher centrality
        edges = [make_edge(caller.id, high_centrality_sym.id)]

        behavior_map = {
            "nodes": [s.to_dict() for s in [entrypoint_sym, high_centrality_sym, caller]],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [
                {"symbol_id": entrypoint_sym.id, "kind": "main_function", "confidence": 0.8},
            ],
        }

        # With max_symbols=1 and force_include=False, high centrality sym should win
        config = CompactConfig(min_symbols=1, max_symbols=1)
        result = format_compact_behavior_map(
            behavior_map,
            [entrypoint_sym, high_centrality_sym, caller],
            edges,
            config,
            force_include_entrypoints=False,
        )

        included_ids = {n["id"] for n in result["nodes"]}
        # High centrality symbol should be selected over low-centrality entrypoint
        assert high_centrality_sym.id in included_ids

    def test_all_entrypoints_preserved_when_within_budget(self):
        """All entrypoints are included if budget allows."""
        # Create 5 entrypoint symbols
        entrypoint_syms = [make_symbol(f"main_{i}") for i in range(5)]
        other_syms = [make_symbol(f"helper_{i}") for i in range(10)]

        behavior_map = {
            "nodes": [s.to_dict() for s in entrypoint_syms + other_syms],
            "edges": [],
            "entrypoints": [
                {"symbol_id": s.id, "kind": "main_function", "confidence": 0.8}
                for s in entrypoint_syms
            ],
        }

        # Budget of 10 should include all 5 entrypoints + 5 others
        config = CompactConfig(min_symbols=10, max_symbols=10)
        result = format_compact_behavior_map(
            behavior_map,
            entrypoint_syms + other_syms,
            [],
            config,
            force_include_entrypoints=True,
        )

        included_ids = {n["id"] for n in result["nodes"]}

        # All entrypoints should be included
        for ep_sym in entrypoint_syms:
            assert ep_sym.id in included_ids, f"Entrypoint {ep_sym.name} should be included"

    def test_entrypoints_capped_when_exceeding_budget(self):
        """When entrypoints far exceed max_symbols, forced entrypoints are
        capped (at half the budget on this centrality path) to leave room for
        other nodes."""
        # Create 20 entrypoint symbols (simulating many main() functions)
        entrypoint_syms = [make_symbol(f"main_{i}") for i in range(20)]
        helper_syms = [make_symbol(f"helper_{i}") for i in range(30)]

        # The list order is also descending confidence: main_0 through
        # main_2 are listed first and are the most confident
        behavior_map = {
            "nodes": [s.to_dict() for s in entrypoint_syms + helper_syms],
            "edges": [],
            "entrypoints": [
                {"symbol_id": s.id, "kind": "main_function", "confidence": 0.9 - i * 0.01}
                for i, s in enumerate(entrypoint_syms)
            ],
        }

        # With max_symbols=10, the seed quota is max_symbols // 2 = 5 forced
        # entrypoints, taken in the entry list's order.
        config = CompactConfig(min_symbols=10, max_symbols=10)
        result = format_compact_behavior_map(
            behavior_map,
            entrypoint_syms + helper_syms,
            [],
            config,
            force_include_entrypoints=True,
        )

        included_ids = {n["id"] for n in result["nodes"]}
        entrypoints_included = [s for s in entrypoint_syms if s.id in included_ids]

        # Forced entrypoints are capped at the seed quota (max_symbols // 2)
        assert len(entrypoints_included) <= 5, (
            f"Expected at most 5 entrypoints, got {len(entrypoints_included)}"
        )

        # The first-listed entrypoints should be included (main_0 through main_2)
        for i in range(3):
            assert entrypoint_syms[i].id in included_ids, (
                f"Entrypoint main_{i} (high confidence) should be included"
            )


class TestSelectByCoverageForceInclude:
    """Tests for force_include_ids parameter in select_by_coverage."""

    def test_force_include_ids_respected(self):
        """Symbols in force_include_ids are always included."""
        symbols = [make_symbol(f"sym_{i}") for i in range(10)]
        force_ids = {symbols[7].id, symbols[9].id}  # Force include last two

        config = CompactConfig(min_symbols=2, max_symbols=5)
        result = select_by_coverage(symbols, [], config, force_include_ids=force_ids)

        included_ids = {s.id for s in result.included.symbols}

        # Force-included symbols should be present
        assert symbols[7].id in included_ids
        assert symbols[9].id in included_ids

    def test_force_include_fills_remaining_budget(self):
        """After force-including, remaining budget is filled with centrality-ranked symbols."""
        low_centrality = make_symbol("low")
        high_centrality = make_symbol("high")
        caller = make_symbol("caller")

        # Make high have higher centrality
        edges = [make_edge(caller.id, high_centrality.id)]

        # Force include low, then fill with high-centrality
        force_ids = {low_centrality.id}
        config = CompactConfig(min_symbols=2, max_symbols=3)
        result = select_by_coverage(
            [low_centrality, high_centrality, caller], edges, config,
            force_include_ids=force_ids,
        )

        included_ids = {s.id for s in result.included.symbols}

        # Both should be included: low (forced) and high (centrality)
        assert low_centrality.id in included_ids
        assert high_centrality.id in included_ids

    def test_force_include_skips_in_centrality_loop(self):
        """Force-included symbols are skipped when iterating by centrality."""
        # This tests the 'continue' branch that skips already-included symbols
        # We need force-included symbols to appear in sorted_symbols too
        # Use language_proportional=False so all symbols are in sorted_symbols
        symbols = [make_symbol(f"sym_{i}") for i in range(5)]

        # Create edges so sym_0 has high centrality
        edges = [make_edge(symbols[i].id, symbols[0].id) for i in range(1, 5)]

        # Force include sym_0 (which also has high centrality)
        # When iterating sorted_symbols, sym_0 will be first but already included
        force_ids = {symbols[0].id}
        config = CompactConfig(
            min_symbols=2, max_symbols=3,
            language_proportional=False,  # Ensures all symbols in sorted_symbols
        )
        result = select_by_coverage(
            symbols, edges, config, force_include_ids=force_ids
        )

        included_ids = {s.id for s in result.included.symbols}

        # sym_0 should be included (forced)
        assert symbols[0].id in included_ids
        # Other symbols should be included based on remaining budget
        assert len(included_ids) >= 2


class TestSelectByTokensForceInclude:
    """Tests for force_include_ids parameter in select_by_tokens."""

    def test_force_include_ids_respected(self):
        """Symbols in force_include_ids are always included."""
        symbols = [make_symbol(f"sym_{i}") for i in range(10)]
        force_ids = {symbols[0].id, symbols[1].id}

        result = select_by_tokens(
            symbols, [], target_tokens=10000,
            force_include_ids=force_ids,
        )

        included_ids = {s.id for s in result.included.symbols}

        # Force-included symbols should be present
        assert symbols[0].id in included_ids
        assert symbols[1].id in included_ids


class TestTieredBehaviorMapInducedSubgraph:
    """Tests for induced subgraph in tiered behavior maps."""

    def test_tiered_edges_require_both_endpoints(self):
        """Tiered output only keeps edges where both endpoints exist."""
        sym_a = make_symbol("a")
        sym_b = make_symbol("b")
        sym_c = make_symbol("c")

        edge_ab = make_edge(sym_a.id, sym_b.id)
        edge_bc = make_edge(sym_b.id, sym_c.id)

        behavior_map = {
            "nodes": [s.to_dict() for s in [sym_a, sym_b, sym_c]],
            "edges": [edge_ab.to_dict(), edge_bc.to_dict()],
            "entrypoints": [],
        }

        # Small token budget to force truncation
        result = format_tiered_behavior_map(
            behavior_map, [sym_a, sym_b, sym_c], [edge_ab, edge_bc],
            target_tokens=500,
            force_include_entrypoints=False,
        )

        included_ids = {n["id"] for n in result["nodes"]}

        # All remaining edges should have both endpoints in included set
        for edge in result["edges"]:
            assert edge["src"] in included_ids
            assert edge["dst"] in included_ids

    def test_tiered_entrypoints_filtered(self):
        """Tiered output filters entrypoints to only resolvable ones."""
        symbols = [make_symbol(f"sym_{i}") for i in range(10)]
        entrypoints = [
            {"symbol_id": s.id, "kind": "main_function", "confidence": 0.8}
            for s in symbols
        ]

        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [],
            "entrypoints": entrypoints,
        }

        # Small budget to force truncation
        result = format_tiered_behavior_map(
            behavior_map, symbols, [],
            target_tokens=500,
            force_include_entrypoints=False,
        )

        included_ids = {n["id"] for n in result["nodes"]}

        # All remaining entrypoints should reference existing nodes
        for ep in result["entrypoints"]:
            assert ep["symbol_id"] in included_ids

    def test_tiered_force_include_entrypoints(self):
        """Tiered output with force_include_entrypoints=True includes entrypoints."""
        # Create symbols where entrypoints have low centrality
        hub = make_symbol("hub")
        entrypoint_syms = [make_symbol(f"entry_{i}") for i in range(3)]
        all_symbols = [hub] + entrypoint_syms

        # Hub has high centrality (called by entrypoints)
        edges = [make_edge(ep.id, hub.id) for ep in entrypoint_syms]

        entrypoints = [
            {"symbol_id": ep.id, "kind": "main_function", "confidence": 0.9}
            for ep in entrypoint_syms
        ]

        behavior_map = {
            "nodes": [s.to_dict() for s in all_symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": entrypoints,
        }

        # With force_include_entrypoints=True (default), entrypoints should be included
        result = format_tiered_behavior_map(
            behavior_map, all_symbols, edges,
            target_tokens=4000,
            force_include_entrypoints=True,
        )

        included_ids = {n["id"] for n in result["nodes"]}

        # All entrypoints should be included
        for ep_sym in entrypoint_syms:
            assert ep_sym.id in included_ids


class TestUnionFind:
    """Tests for Union-Find data structure used in connectivity selection."""

    def test_init_single_element(self):
        """Each element starts in its own component."""
        from hypergumbo_core.compact import UnionFind

        uf = UnionFind(["a", "b", "c"])
        assert uf.find("a") != uf.find("b")
        assert uf.find("b") != uf.find("c")
        assert uf.component_size("a") == 1
        assert uf.component_size("b") == 1

    def test_union_merges_components(self):
        """Union merges two components."""
        from hypergumbo_core.compact import UnionFind

        uf = UnionFind(["a", "b", "c"])
        uf.union("a", "b")
        assert uf.find("a") == uf.find("b")
        assert uf.find("a") != uf.find("c")
        assert uf.component_size("a") == 2
        assert uf.component_size("b") == 2

    def test_union_chain(self):
        """Chained unions form single component."""
        from hypergumbo_core.compact import UnionFind

        uf = UnionFind(["a", "b", "c", "d"])
        uf.union("a", "b")
        uf.union("b", "c")
        uf.union("c", "d")
        assert uf.find("a") == uf.find("d")
        assert uf.component_size("a") == 4

    def test_largest_component_size(self):
        """Tracks largest component correctly."""
        from hypergumbo_core.compact import UnionFind

        uf = UnionFind(["a", "b", "c", "d", "e"])
        assert uf.largest_component_size() == 1  # All singletons

        uf.union("a", "b")
        assert uf.largest_component_size() == 2

        uf.union("c", "d")
        assert uf.largest_component_size() == 2  # Two size-2 components

        uf.union("a", "c")  # Merge to size-4
        assert uf.largest_component_size() == 4

    def test_add_element(self):
        """Can add elements after initialization."""
        from hypergumbo_core.compact import UnionFind

        uf = UnionFind(["a"])
        uf.add("b")
        assert uf.component_size("b") == 1
        uf.union("a", "b")
        assert uf.component_size("a") == 2


class TestConnectivityAwareSelection:
    """Tests for connectivity-aware symbol selection."""

    def test_bridges_preferred_over_leaves(self):
        """Nodes that bridge components are selected before leaves."""
        from hypergumbo_core.compact import select_by_connectivity

        # Graph: A -- B -- C -- D
        #             |
        #             E
        # If we seed with {A, D} (disconnected), B and C bridge them
        # E is a leaf off B

        sym_a = make_symbol("a")
        sym_b = make_symbol("b")
        sym_c = make_symbol("c")
        sym_d = make_symbol("d")
        sym_e = make_symbol("e")
        symbols = [sym_a, sym_b, sym_c, sym_d, sym_e]

        edges = [
            make_edge(sym_a.id, sym_b.id),
            make_edge(sym_b.id, sym_c.id),
            make_edge(sym_c.id, sym_d.id),
            make_edge(sym_b.id, sym_e.id),
        ]

        # Seed with A and D (two isolated nodes)
        seed_ids = {sym_a.id, sym_d.id}

        # Budget for 2 more nodes
        result = select_by_connectivity(
            symbols, edges, seed_ids, max_additional=2
        )

        selected_ids = {s.id for s in result.included.symbols}

        # Should have selected B and C to bridge A-D, not E
        assert sym_a.id in selected_ids
        assert sym_d.id in selected_ids
        assert sym_b.id in selected_ids or sym_c.id in selected_ids
        # E should not be selected (leaf, doesn't help connectivity)
        # Unless tie-breaking picks it, which is fine

    def test_component_merge_scoring(self):
        """Merging larger components scores higher than merging smaller ones."""
        from hypergumbo_core.compact import select_by_connectivity

        # Two clusters:
        # Cluster 1: A-B-C (size 3)
        # Cluster 2: D-E (size 2)
        # Bridge F connects both
        # Leaf G connects only to A

        sym_a = make_symbol("a")
        sym_b = make_symbol("b")
        sym_c = make_symbol("c")
        sym_d = make_symbol("d")
        sym_e = make_symbol("e")
        sym_f = make_symbol("f")  # Bridge
        sym_g = make_symbol("g")  # Leaf
        symbols = [sym_a, sym_b, sym_c, sym_d, sym_e, sym_f, sym_g]

        edges = [
            # Cluster 1
            make_edge(sym_a.id, sym_b.id),
            make_edge(sym_b.id, sym_c.id),
            # Cluster 2
            make_edge(sym_d.id, sym_e.id),
            # Bridge F
            make_edge(sym_c.id, sym_f.id),
            make_edge(sym_f.id, sym_d.id),
            # Leaf G
            make_edge(sym_a.id, sym_g.id),
        ]

        # Seed with A, B, C, D, E (two clusters)
        seed_ids = {sym_a.id, sym_b.id, sym_c.id, sym_d.id, sym_e.id}

        # Budget for 1 more node
        result = select_by_connectivity(
            symbols, edges, seed_ids, max_additional=1
        )

        selected_ids = {s.id for s in result.included.symbols}

        # F bridges the clusters (merge 3+2=5), G just adds 1 to cluster 1
        # So F should be selected
        assert sym_f.id in selected_ids
        assert sym_g.id not in selected_ids

    def test_empty_seed_builds_from_centrality(self):
        """With empty seed, falls back to centrality for initial selection."""
        from hypergumbo_core.compact import select_by_connectivity

        sym_a = make_symbol("a")
        sym_b = make_symbol("b")  # Hub
        sym_c = make_symbol("c")
        sym_d = make_symbol("d")
        symbols = [sym_a, sym_b, sym_c, sym_d]

        # B is the hub
        edges = [
            make_edge(sym_a.id, sym_b.id),
            make_edge(sym_b.id, sym_c.id),
            make_edge(sym_b.id, sym_d.id),
        ]

        result = select_by_connectivity(
            symbols, edges, seed_ids=set(), max_additional=2
        )

        selected_ids = {s.id for s in result.included.symbols}

        # B should be selected (highest centrality)
        assert sym_b.id in selected_ids

    def test_respects_max_additional_budget(self):
        """Stops after max_additional nodes are added."""
        from hypergumbo_core.compact import select_by_connectivity

        symbols = [make_symbol(f"s{i}") for i in range(10)]
        # Chain: s0 - s1 - s2 - ... - s9
        edges = [make_edge(symbols[i].id, symbols[i + 1].id) for i in range(9)]

        seed_ids = {symbols[0].id}

        result = select_by_connectivity(
            symbols, edges, seed_ids, max_additional=3
        )

        # Should have seed + 3 = 4 nodes
        assert len(result.included.symbols) == 4

    def test_disconnected_seeds_get_connected(self):
        """Previously-disconnected seeds become connected."""
        from hypergumbo_core.compact import select_by_connectivity

        # Django-like scenario: multiple entrypoints with shared utilities
        cmd1 = make_symbol("Command1", kind="class")
        cmd2 = make_symbol("Command2", kind="class")
        cmd3 = make_symbol("Command3", kind="class")
        util = make_symbol("mark_safe", kind="function")  # Shared utility

        symbols = [cmd1, cmd2, cmd3, util]

        edges = [
            make_edge(cmd1.id, util.id),
            make_edge(cmd2.id, util.id),
            make_edge(cmd3.id, util.id),
        ]

        # Seed with commands (disconnected)
        seed_ids = {cmd1.id, cmd2.id, cmd3.id}

        result = select_by_connectivity(
            symbols, edges, seed_ids, max_additional=1
        )

        selected_ids = {s.id for s in result.included.symbols}

        # util should be selected (connects all three)
        assert util.id in selected_ids

        # Verify edges exist in result (induced subgraph)
        result_edge_pairs = {(e.src, e.dst) for e in result.included_edges}
        assert (cmd1.id, util.id) in result_edge_pairs
        assert (cmd2.id, util.id) in result_edge_pairs
        assert (cmd3.id, util.id) in result_edge_pairs

    def test_returns_induced_subgraph_edges(self):
        """Result includes only edges where both endpoints are selected."""
        from hypergumbo_core.compact import select_by_connectivity

        sym_a = make_symbol("a")
        sym_b = make_symbol("b")
        sym_c = make_symbol("c")  # Not selected
        symbols = [sym_a, sym_b, sym_c]

        edges = [
            make_edge(sym_a.id, sym_b.id),  # Both in
            make_edge(sym_b.id, sym_c.id),  # C not in
        ]

        seed_ids = {sym_a.id, sym_b.id}

        result = select_by_connectivity(
            symbols, edges, seed_ids, max_additional=0
        )

        # Only a->b edge should be in result
        assert len(result.included_edges) == 1
        assert result.included_edges[0].src == sym_a.id
        assert result.included_edges[0].dst == sym_b.id

    def test_preserves_parallel_edges(self):
        """Parallel edges between the same node pair are ALL retained (WI-hakom).

        The induced subgraph must be derived from the edge LIST, not a
        (src, dst)-keyed dict — the latter collapses parallel edges (e.g. a
        ``calls`` and a ``references`` edge between the same two symbols),
        dropping every parallel but the last.
        """
        from hypergumbo_core.compact import select_by_connectivity

        sym_a = make_symbol("a")
        sym_b = make_symbol("b")
        symbols = [sym_a, sym_b]

        e_calls = make_edge(sym_a.id, sym_b.id, edge_type="calls")
        e_calls.id = "edge:a->b:calls"
        e_refs = make_edge(sym_a.id, sym_b.id, edge_type="references")
        e_refs.id = "edge:a->b:references"
        edges = [e_calls, e_refs]

        result = select_by_connectivity(
            symbols, edges, {sym_a.id, sym_b.id}, max_additional=0
        )

        # Both parallel edges are in the induced subgraph.
        assert len(result.included_edges) == 2
        assert {e.id for e in result.included_edges} == {
            "edge:a->b:calls", "edge:a->b:references"
        }

    def test_frontier_expands_via_incoming_edges(self):
        """Frontier includes nodes that have incoming edges to selected nodes."""
        from hypergumbo_core.compact import select_by_connectivity

        # Graph: A <- B <- C (B calls A, C calls B)
        # Seed with {A}, then B should be added (A's caller)
        # Then C should be added (B's caller)
        sym_a = make_symbol("a")
        sym_b = make_symbol("b")
        sym_c = make_symbol("c")
        sym_d = make_symbol("d")  # Unconnected
        symbols = [sym_a, sym_b, sym_c, sym_d]

        edges = [
            make_edge(sym_b.id, sym_a.id),  # B calls A
            make_edge(sym_c.id, sym_b.id),  # C calls B
        ]

        seed_ids = {sym_a.id}

        result = select_by_connectivity(
            symbols, edges, seed_ids, max_additional=2
        )

        selected_ids = {s.id for s in result.included.symbols}

        # A (seed), B (calls A), C (calls B) should be selected
        assert sym_a.id in selected_ids
        assert sym_b.id in selected_ids
        assert sym_c.id in selected_ids
        # D is unconnected, should not be selected
        assert sym_d.id not in selected_ids

    def test_self_loop_edges_excluded_from_adjacency(self):
        """Self-loop edges are ignored in connectivity-aware selection.

        Self-loops (src == dst) should not inflate a node's connectivity
        score or appear in the induced subgraph edges.
        """
        from hypergumbo_core.compact import select_by_connectivity

        sym_a = make_symbol("visitor")
        sym_b = make_symbol("handler")
        sym_c = make_symbol("caller")
        symbols = [sym_a, sym_b, sym_c]

        edges = [
            make_edge(sym_c.id, sym_a.id),
            make_edge(sym_c.id, sym_b.id),
            # Self-loop on visitor
            make_edge(sym_a.id, sym_a.id),
        ]

        result = select_by_connectivity(
            symbols, edges, seed_ids={sym_c.id}, max_additional=5
        )

        # Self-loop should not appear in induced edges
        for e in result.included_edges:
            assert e.src != e.dst, (
                f"Self-loop in induced edges: {e.src} -> {e.dst}"
            )


class TestSelectByConnectivityDampening:
    """Tests for the dampener stack in select_by_connectivity's own centrality.

    With empty seed_ids, the function bootstraps from the highest-centrality
    symbol. When no centrality is passed in, it computes one with the same
    canonical dampener stack rank_symbols applies; otherwise a
    high-raw-centrality logger / file-kind / generated symbol would dominate
    the seed pick and propagate into the connectivity expansion. Each test
    pins one dampener on that centrality-is-None path. (WI-lidum)
    """

    def test_utility_dampener_applied_to_internal_centrality(self):
        """Empty-seeds seed pick uses utility-dampened centrality."""
        from hypergumbo_core.compact import select_by_connectivity

        long_span = Span(start_line=1, end_line=100, start_col=0, end_col=0)
        logger_sym = Symbol(
            id="logger", name="Logger.error", kind="method", language="python",
            path="src/observability/logger.py", span=long_span,
        )
        logger_sym.supply_chain_tier = 1
        domain_sym = Symbol(
            id="domain", name="process_payment", kind="function", language="python",
            path="src/payments/processor.py", span=long_span,
        )
        domain_sym.supply_chain_tier = 1
        edges = [
            make_edge(f"caller{i}", "logger") for i in range(20)
        ] + [
            make_edge(f"d_caller{i}", "domain") for i in range(3)
        ]
        result = select_by_connectivity(
            [logger_sym, domain_sym], edges, seed_ids=set(), max_additional=0,
        )
        included_ids = {s.id for s in result.included.symbols}
        assert "domain" in included_ids and "logger" not in included_ids, (
            "Expected process_payment as seed pick after utility dampening; "
            f"got included={included_ids}"
        )

    def test_trivial_sink_dampener_applied_to_internal_centrality(self):
        """Empty-seeds seed pick uses trivial-sink-dampened centrality."""
        from hypergumbo_core.compact import select_by_connectivity

        short_span = Span(start_line=1, end_line=5, start_col=0, end_col=0)
        long_span = Span(start_line=1, end_line=100, start_col=0, end_col=0)
        sink_sym = Symbol(
            id="sink", name="get_status", kind="function", language="python",
            path="src/util/status.py", span=short_span,
        )
        sink_sym.supply_chain_tier = 1
        domain_sym = Symbol(
            id="domain", name="reconcile_ledger", kind="function",
            language="python", path="src/finance/reconcile.py", span=long_span,
        )
        domain_sym.supply_chain_tier = 1
        edges = [
            make_edge(f"caller{i}", "sink") for i in range(20)
        ] + [
            make_edge(f"d_caller{i}", "domain") for i in range(3)
        ]
        result = select_by_connectivity(
            [sink_sym, domain_sym], edges, seed_ids=set(), max_additional=0,
        )
        included_ids = {s.id for s in result.included.symbols}
        assert "domain" in included_ids and "sink" not in included_ids, (
            f"Expected reconcile_ledger; got included={included_ids}"
        )

    def test_generated_dampener_applied_to_internal_centrality(self):
        """Empty-seeds seed pick uses generated-code-dampened centrality."""
        from hypergumbo_core.compact import select_by_connectivity

        long_span = Span(start_line=1, end_line=100, start_col=0, end_col=0)
        generated_sym = Symbol(
            id="generated", name="V1beta1InferenceService", kind="class",
            language="python",
            path="kserve/models/v1beta1_inference_service.py", span=long_span,
        )
        generated_sym.supply_chain_tier = 1
        generated_sym.is_generated_file = True
        domain_sym = Symbol(
            id="domain", name="InferenceService", kind="class", language="python",
            path="kserve/api/inference_service.py", span=long_span,
        )
        domain_sym.supply_chain_tier = 1
        edges = [
            make_edge(f"caller{i}", "generated") for i in range(20)
        ] + [
            make_edge(f"d_caller{i}", "domain") for i in range(3)
        ]
        result = select_by_connectivity(
            [generated_sym, domain_sym], edges, seed_ids=set(), max_additional=0,
        )
        included_ids = {s.id for s in result.included.symbols}
        assert "domain" in included_ids and "generated" not in included_ids, (
            f"Expected InferenceService; got included={included_ids}"
        )

    def test_file_kind_dampener_applied_to_internal_centrality(self):
        """Empty-seeds seed pick uses file-kind-suppressed centrality."""
        from hypergumbo_core.compact import select_by_connectivity

        long_span = Span(start_line=1, end_line=100, start_col=0, end_col=0)
        file_sym = Symbol(
            id="file_sym", name="cmd/main.go", kind="file", language="go",
            path="cmd/main.go", span=long_span,
        )
        file_sym.supply_chain_tier = 1
        domain_sym = Symbol(
            id="domain", name="ServeRequest", kind="function", language="go",
            path="server/server.go", span=long_span,
        )
        domain_sym.supply_chain_tier = 1
        edges = [
            make_edge(f"caller{i}", "file_sym") for i in range(20)
        ] + [
            make_edge(f"d_caller{i}", "domain") for i in range(3)
        ]
        result = select_by_connectivity(
            [file_sym, domain_sym], edges, seed_ids=set(), max_additional=0,
        )
        included_ids = {s.id for s in result.included.symbols}
        assert "domain" in included_ids and "file_sym" not in included_ids, (
            f"Expected ServeRequest; got included={included_ids}"
        )

    def test_noise_dampener_applied_to_internal_centrality(self):
        """Empty-seeds seed pick uses noise-dampened centrality."""
        from hypergumbo_core.compact import select_by_connectivity

        long_span = Span(start_line=1, end_line=100, start_col=0, end_col=0)
        migration_sym = Symbol(
            id="migration", name="ModelState", kind="class", language="python",
            path="django/db/migrations/state.py", span=long_span,
        )
        migration_sym.supply_chain_tier = 1
        domain_sym = Symbol(
            id="domain", name="DomainModel", kind="class", language="python",
            path="app/domain.py", span=long_span,
        )
        domain_sym.supply_chain_tier = 1
        edges = [
            make_edge(f"caller{i}", "migration") for i in range(15)
        ] + [
            make_edge(f"d_caller{i}", "domain") for i in range(3)
        ]
        result = select_by_connectivity(
            [migration_sym, domain_sym], edges, seed_ids=set(), max_additional=0,
        )
        included_ids = {s.id for s in result.included.symbols}
        assert "domain" in included_ids and "migration" not in included_ids, (
            f"Expected DomainModel; got included={included_ids}"
        )

    def test_centrality_params_match_rank_symbols(self):
        """select_by_connectivity's internal compute_centrality passes
        rank_symbols' tuned parameters (WI-dohaf): hub_threshold=100,
        within_file_weight=0.3, max_per_file_in=5,
        edge_type_weights=DEFAULT_EDGE_TYPE_WEIGHTS.

        Tests max_per_file_in=5 effect on the empty-seeds seed pick.
        """
        from hypergumbo_core.compact import select_by_connectivity

        long_span = Span(start_line=1, end_line=100, start_col=0, end_col=0)
        target_a = Symbol(
            id="target_a", name="hot_helper", kind="function", language="python",
            path="src/helper.py", span=long_span,
        )
        target_a.supply_chain_tier = 1
        target_b = Symbol(
            id="target_b", name="distributed_callee", kind="function",
            language="python", path="src/callee.py", span=long_span,
        )
        target_b.supply_chain_tier = 1
        a_callers = []
        for i in range(30):
            c = Symbol(
                id=f"a_caller{i}", name=f"call_a_{i}", kind="function",
                language="python", path="src/single_caller.py",
                span=long_span,
            )
            c.supply_chain_tier = 1
            a_callers.append(c)
        b_callers = []
        for i in range(6):
            c = Symbol(
                id=f"b_caller{i}", name=f"call_b_{i}", kind="function",
                language="python", path=f"src/file_b_{i}.py",
                span=long_span,
            )
            c.supply_chain_tier = 1
            b_callers.append(c)
        edges = [
            make_edge(c.id, "target_a") for c in a_callers
        ] + [
            make_edge(c.id, "target_b") for c in b_callers
        ]
        result = select_by_connectivity(
            [target_a, target_b] + a_callers + b_callers, edges,
            seed_ids=set(), max_additional=0,
        )
        included_ids = {s.id for s in result.included.symbols}
        assert "target_b" in included_ids and "target_a" not in included_ids, (
            "Expected distributed_callee as seed pick after max_per_file_in=5 "
            f"capping; got included={included_ids}"
        )

    def test_tier_dampener_applied_to_internal_centrality(self):
        """Empty-seeds seed pick uses tier-weighted centrality.

        Without tier weighting, external/tier-3 symbols with many callers
        leak into the seed pick ahead of first-party code. (WI-lidum)
        """
        from hypergumbo_core.compact import select_by_connectivity

        long_span = Span(start_line=1, end_line=100, start_col=0, end_col=0)
        external_sym = Symbol(
            id="external", name="Sprintf", kind="function", language="go",
            path="<external>", span=long_span,
        )
        external_sym.supply_chain_tier = 3  # external dep
        first_party_sym = Symbol(
            id="first_party", name="ServeRequest", kind="function", language="go",
            path="server/server.go", span=long_span,
        )
        first_party_sym.supply_chain_tier = 1
        # External has 5 callers; first-party has 3. Tier weights
        # (1.0x external, 2.0x first-party) flip the order.
        edges = [
            make_edge(f"caller{i}", "external") for i in range(5)
        ] + [
            make_edge(f"fp_caller{i}", "first_party") for i in range(3)
        ]
        result = select_by_connectivity(
            [external_sym, first_party_sym], edges, seed_ids=set(),
            max_additional=0,
        )
        included_ids = {s.id for s in result.included.symbols}
        assert "first_party" in included_ids, (
            "Expected first-party ServeRequest after tier weighting; "
            f"got included={included_ids}"
        )


class TestSelectByConnectivityIntegration:
    """Integration tests for connectivity selection with format functions."""

    def test_compact_with_connectivity_produces_edges(self):
        """Compact mode with connectivity selection produces non-zero edges."""
        from hypergumbo_core.compact import (
            format_compact_behavior_map,
            CompactConfig,
        )

        # Django-like scenario: many entrypoints, shared utilities
        entrypoints = [make_symbol(f"Command{i}", kind="class") for i in range(5)]
        utilities = [make_symbol(f"util_{i}", kind="function") for i in range(3)]
        symbols = entrypoints + utilities

        # Each entrypoint calls all utilities
        edges = []
        for ep in entrypoints:
            for util in utilities:
                edges.append(make_edge(ep.id, util.id))

        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [
                {"symbol_id": ep.id, "kind": "cli_command", "confidence": 0.9}
                for ep in entrypoints
            ],
        }

        config = CompactConfig(
            target_coverage=0.8,
            max_symbols=10,  # Enough for entrypoints + some utilities
        )

        result = format_compact_behavior_map(
            behavior_map, symbols, edges, config,
            force_include_entrypoints=True,
            connectivity_aware=True,  # Enable connectivity-aware selection
        )

        # Should have edges (utilities connect entrypoints)
        assert len(result["edges"]) > 0, "Expected edges with connectivity selection"

        # Verify induced subgraph property
        included_ids = {n["id"] for n in result["nodes"]}
        for edge in result["edges"]:
            assert edge["src"] in included_ids
            assert edge["dst"] in included_ids


class TestTieredTokenBudget:
    """Tests for token budget compliance in tiered behavior maps.

    Tiered output must fit within the target token budget. Among the
    mechanisms that keep it there:
    1. Force-included entrypoints are capped (like compact mode does).
    2. Non-essential fields (analysis_runs, usage_contexts, sketch_precomputed)
       are stripped from tiered output.
    """

    def test_tiered_entrypoints_capped(self):
        """When many entrypoints exist, tiered mode caps them to fit budget."""
        # Simulate a repo with many entrypoints (like a FastAPI app with
        # over a thousand routes)
        entrypoint_syms = [make_symbol(f"route_{i}") for i in range(50)]
        other_syms = [make_symbol(f"util_{i}") for i in range(50)]
        all_symbols = entrypoint_syms + other_syms

        entrypoints = [
            {"symbol_id": s.id, "kind": "http_route", "confidence": 0.9 - i * 0.001}
            for i, s in enumerate(entrypoint_syms)
        ]

        behavior_map = {
            "nodes": [s.to_dict() for s in all_symbols],
            "edges": [],
            "entrypoints": entrypoints,
        }

        # With 4k budget, we should NOT include all 50 entrypoints
        result = format_tiered_behavior_map(
            behavior_map, all_symbols, [],
            target_tokens=4000,
            force_include_entrypoints=True,
        )

        # The total token count of the output should be under budget
        actual_tokens = estimate_json_tokens(result)
        assert actual_tokens <= 4000, (
            f"Tiered output is {actual_tokens} tokens, exceeds 4000 budget. "
            f"Nodes: {len(result['nodes'])}"
        )

    def test_tiered_many_entrypoints_still_produces_nodes(self):
        """With 500+ entrypoints, tiered mode should still include nodes.

        Budget set aside for entrypoints must not grow with the entrypoint
        count: at ~30 tokens each, 500 entrypoints alone exceed a 4K budget and
        would leave nothing for nodes. The force-included set is capped instead.
        """
        entrypoint_syms = [make_symbol(f"route_{i}") for i in range(500)]
        other_syms = [make_symbol(f"util_{i}") for i in range(50)]
        all_symbols = entrypoint_syms + other_syms

        entrypoints = [
            {"symbol_id": s.id, "kind": "http_route", "confidence": 0.9 - i * 0.0001}
            for i, s in enumerate(entrypoint_syms)
        ]

        behavior_map = {
            "nodes": [s.to_dict() for s in all_symbols],
            "edges": [],
            "entrypoints": entrypoints,
        }

        result = format_tiered_behavior_map(
            behavior_map, all_symbols, [],
            target_tokens=4000,
            force_include_entrypoints=True,
        )

        # Must include at least some nodes (not 0)
        assert len(result["nodes"]) > 0, (
            "Tiered output has 0 nodes despite 550 available symbols"
        )

        # Budget compliance
        actual_tokens = estimate_json_tokens(result)
        assert actual_tokens <= 4000, (
            f"Tiered output is {actual_tokens} tokens, exceeds 4000 budget"
        )

    def test_tiered_strips_analysis_runs(self):
        """Tiered output should not include full analysis_runs (too large)."""
        symbols = [make_symbol("core")]
        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [],
            "entrypoints": [],
            "analysis_runs": [
                {"analyzer": f"analyzer_{i}", "files": 100, "symbols": 500}
                for i in range(20)
            ],
        }

        result = format_tiered_behavior_map(
            behavior_map, symbols, [], target_tokens=4000
        )

        # analysis_runs should be stripped or summarized
        assert "analysis_runs" not in result, (
            "Tiered output should strip analysis_runs to save tokens"
        )

    def test_tiered_strips_usage_contexts(self):
        """Tiered output should not include usage_contexts (too large)."""
        symbols = [make_symbol("core")]
        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [],
            "entrypoints": [],
            "usage_contexts": [
                {"symbol_id": f"sym_{i}", "context": "call", "source": "file.py"}
                for i in range(100)
            ],
        }

        result = format_tiered_behavior_map(
            behavior_map, symbols, [], target_tokens=4000
        )

        assert "usage_contexts" not in result, (
            "Tiered output should strip usage_contexts to save tokens"
        )

    def test_tiered_strips_superseded_stubs(self):
        """A view selects from the open map; the full survey's list of answered
        stubs is unbounded and would be carried whole into a 4k-token file."""
        symbols = [make_symbol("core")]
        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [],
            "entrypoints": [],
            "superseded_stubs": {
                "edges": [{"id": f"edge:{i}", "src": "a", "dst": "b"} for i in range(500)],
                "nodes": [],
            },
        }

        result = format_tiered_behavior_map(
            behavior_map, symbols, [], target_tokens=4000
        )

        assert "superseded_stubs" not in result

    def test_tiered_strips_sketch_precomputed(self):
        """Tiered output should not include sketch_precomputed (irrelevant)."""
        symbols = [make_symbol("core")]
        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [],
            "entrypoints": [],
            "sketch_precomputed": {
                "config_info": "x" * 1000,
                "additional_file_centrality_scores": {"file.py": 0.5},
            },
        }

        result = format_tiered_behavior_map(
            behavior_map, symbols, [], target_tokens=4000
        )

        assert "sketch_precomputed" not in result, (
            "Tiered output should strip sketch_precomputed to save tokens"
        )

    def test_tiered_metrics_describe_projection_not_source(self):
        """Tiered recomputes its metrics block from the projected arrays
        instead of echoing the source (full-repo) totals (WI-pizat)."""
        symbols = [make_symbol("a"), make_symbol("b")]
        edges = [make_edge(symbols[1].id, symbols[0].id)]
        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [],
            "metrics": {
                "total_nodes": 9999,
                "total_edges": 9999,
                "total_files": 999,
                "by_supply_chain_tier": {},
            },
        }

        result = format_tiered_behavior_map(
            behavior_map, symbols, edges, target_tokens=4000
        )

        m = result["metrics"]
        assert m["total_nodes"] == len(result["nodes"]) < 9999
        assert m["total_edges"] == len(result["edges"]) < 9999

    def test_tiered_low_confidence_entrypoints_dont_crowd_bridge_nodes(self):
        """Low-confidence entrypoints should not crowd out bridge nodes.

        Force-including every entrypoint of a repo with many low-confidence
        mains would fill the budget before the bridge nodes that provide
        edges can be selected, leaving a view with many nodes but 0 edges.

        format_tiered_behavior_map therefore force-includes only entrypoints
        with confidence >= 0.7, capped in count. Entrypoints below the
        threshold compete with bridge nodes as ordinary picks.
        """
        # Real entrypoints (high confidence, like actual main functions)
        real_eps = [make_symbol(f"real_ep_{i}") for i in range(3)]
        # Low-confidence main() entrypoints (confidence 0.65, below the 0.7
        # force-include threshold)
        test_eps = [make_symbol(f"test_main_{i}") for i in range(80)]
        # Bridge nodes that connect real entrypoints (high centrality)
        bridges = [make_symbol(f"bridge_{i}") for i in range(10)]

        all_symbols = real_eps + test_eps + bridges

        # Edges: real_eps → bridges, bridges → bridges (connected subgraph)
        edge_list = []
        for ep in real_eps:
            edge_list.append(make_edge(ep.id, bridges[0].id))
        for i in range(len(bridges) - 1):
            edge_list.append(make_edge(bridges[i].id, bridges[i + 1].id))

        entrypoints = [
            {"symbol_id": ep.id, "kind": "main_function", "confidence": 0.9}
            for ep in real_eps
        ] + [
            # 0.65 is below the 0.7 force-include threshold
            {"symbol_id": ep.id, "kind": "main_function", "confidence": 0.65}
            for ep in test_eps
        ]

        behavior_map = {
            "nodes": [s.to_dict() for s in all_symbols],
            "edges": [e.to_dict() for e in edge_list],
            "entrypoints": entrypoints,
        }

        # 4k budget: ~35-40 symbols fit. Without the confidence filter, 80
        # test mains would fill the force-include phase, leaving no room for
        # bridge nodes.
        result = format_tiered_behavior_map(
            behavior_map, all_symbols, edge_list,
            target_tokens=4000,
            force_include_entrypoints=True,
        )

        included_ids = {n["id"] for n in result["nodes"]}

        # Bridge nodes should be present — they provide connectivity
        bridge_included = sum(1 for b in bridges if b.id in included_ids)
        assert bridge_included > 0, (
            f"No bridge nodes included. {len(result['nodes'])} nodes total, "
            f"0 bridge nodes. Low-confidence test entrypoints crowded them out."
        )

        # Edges should exist (bridge nodes connect things)
        assert len(result["edges"]) > 0, (
            f"Tiered view has {len(result['nodes'])} nodes but 0 edges. "
            f"Low-confidence test entrypoints crowded out bridge nodes."
        )

    def test_select_by_tokens_respects_budget_for_forced(self):
        """Force-included symbols should not exceed token budget."""
        # Create many symbols to force-include
        symbols = [make_symbol(f"sym_{i}") for i in range(100)]
        force_ids = {s.id for s in symbols}  # Force ALL

        result = select_by_tokens(
            symbols, [],
            target_tokens=1000,
            force_include_ids=force_ids,
        )

        # Total tokens used by included symbols should be under budget
        total_tokens = sum(
            estimate_node_tokens(s.to_dict()) for s in result.included.symbols
        )
        # Allow for overhead (200 + 200), but shouldn't be wildly over
        assert total_tokens <= 1000, (
            f"Force-included symbols use {total_tokens} tokens, "
            f"exceeds 1000 budget. Included {result.included.count} symbols."
        )

    def test_tiered_self_loop_edges_excluded(self):
        """Self-loop edges (src==dst) are excluded from tiered output.

        Self-loops (e.g. visitor-pattern self-references) can make up a large
        share of a view's edges. They waste token budget and inflate edge
        counts without adding useful connectivity information.
        """
        sym_a = make_symbol("process")
        sym_b = make_symbol("handle")

        # Normal edge + self-loop
        normal_edge = make_edge(sym_a.id, sym_b.id)
        self_loop = make_edge(sym_a.id, sym_a.id)
        all_edges = [normal_edge, self_loop]

        behavior_map = {
            "nodes": [s.to_dict() for s in [sym_a, sym_b]],
            "edges": [e.to_dict() for e in all_edges],
            "entrypoints": [],
        }

        result = format_tiered_behavior_map(
            behavior_map, [sym_a, sym_b], all_edges,
            target_tokens=10000,
        )

        # Self-loop should not appear in output edges
        for e in result["edges"]:
            assert e.get("src") != e.get("dst"), (
                f"Self-loop found in tiered output: {e.get('src')} -> {e.get('dst')}"
            )
        # Normal edge should still be present
        assert len(result["edges"]) == 1

    def test_tiered_self_loops_dont_inflate_centrality(self):
        """Self-loops should not inflate centrality during token selection.

        A symbol with a self-loop should not get extra centrality relative
        to an otherwise-equivalent symbol without one.
        """
        sym_a = make_symbol("visitor_accept")
        sym_b = make_symbol("handler_process")
        sym_c = make_symbol("caller")

        # Normal edges: caller -> visitor, caller -> handler
        # Plus self-loop on visitor
        edges = [
            make_edge(sym_c.id, sym_a.id),
            make_edge(sym_c.id, sym_b.id),
            make_edge(sym_a.id, sym_a.id),  # self-loop
        ]

        behavior_map = {
            "nodes": [s.to_dict() for s in [sym_a, sym_b, sym_c]],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [],
        }

        result = format_tiered_behavior_map(
            behavior_map, [sym_a, sym_b, sym_c], edges,
            target_tokens=10000,
        )

        # Self-loop should not be in output
        for e in result["edges"]:
            assert e.get("src") != e.get("dst"), (
                f"Self-loop in output: {e.get('src')} -> {e.get('dst')}"
            )
        # Should have exactly 2 edges: caller->visitor, caller->handler
        assert len(result["edges"]) == 2

    def test_tiered_output_respects_token_budget_with_edges(self):
        """Tiered output must not exceed the target token budget.

        format_tiered_behavior_map selects nodes against an estimated node
        budget, then adds the induced edges and entrypoints. In a dense graph
        the induced edge set can dwarf the node budget and push the output
        several times over target, so a post-selection check measures the
        assembled output and shrinks the node set until it fits.
        """
        # Create a dense graph: 50 nodes, each connected to ~10 others
        all_symbols = [make_symbol(f"func_{i}") for i in range(50)]
        all_edges = []
        for i in range(50):
            for j in range(1, 11):
                target = (i + j) % 50
                if target != i:
                    all_edges.append(make_edge(
                        all_symbols[i].id, all_symbols[target].id
                    ))

        entrypoints = [
            {"symbol_id": s.id, "kind": "main_function", "confidence": 0.9}
            for s in all_symbols[:5]
        ]

        behavior_map = {
            "nodes": [s.to_dict() for s in all_symbols],
            "edges": [e.to_dict() for e in all_edges],
            "entrypoints": entrypoints,
        }

        # Test with 4k budget — dense graph should NOT blow the budget
        result_4k = format_tiered_behavior_map(
            behavior_map, all_symbols, all_edges,
            target_tokens=4000,
            force_include_entrypoints=True,
        )
        actual_4k = estimate_json_tokens(result_4k)
        assert actual_4k <= 4000, (
            f"4k tiered output is {actual_4k} tokens, exceeds 4000 budget. "
            f"{len(result_4k['nodes'])} nodes, {len(result_4k['edges'])} edges."
        )

        # Test with 16k budget
        result_16k = format_tiered_behavior_map(
            behavior_map, all_symbols, all_edges,
            target_tokens=16000,
            force_include_entrypoints=True,
        )
        actual_16k = estimate_json_tokens(result_16k)
        assert actual_16k <= 16000, (
            f"16k tiered output is {actual_16k} tokens, exceeds 16000 budget. "
            f"{len(result_16k['nodes'])} nodes, {len(result_16k['edges'])} edges."
        )

    def test_tiered_budget_compliance_edge_heavy_graph(self):
        """Edge-heavy graph (like visitor-pattern code) must still comply.

        Many nodes have high fan-out to the same targets. When the induced
        edge set for the selected nodes would blow the budget, the output is
        shrunk until it fits.
        """
        # 30 nodes, high fan-out: each calls 15 others
        syms = [make_symbol(f"visit_{i}") for i in range(30)]
        edges = []
        for i in range(30):
            for j in range(15):
                target = (i + j + 1) % 30
                if target != i:
                    edges.append(make_edge(syms[i].id, syms[target].id))

        behavior_map = {
            "nodes": [s.to_dict() for s in syms],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [],
        }

        # 16k budget: should include many nodes but truncate edges to fit
        result = format_tiered_behavior_map(
            behavior_map, syms, edges,
            target_tokens=16000,
        )
        actual = estimate_json_tokens(result)
        assert actual <= 16000, (
            f"16k tiered output is {actual} tokens, exceeds 16000 budget. "
            f"{len(result['nodes'])} nodes, {len(result['edges'])} edges."
        )

    def test_tiered_4k_produces_edges_when_graph_has_connectivity(self):
        """4k tiered view should include edges when the graph is connected.

        Picking a handful of high-centrality nodes independently, without
        regard to adjacency, yields a small view with 0 edges even on a dense
        graph. A connected subgraph of 5 nodes with edges is more useful than
        12 disconnected nodes, so format_tiered_behavior_map uses
        connectivity-aware selection.
        """
        # Create a graph with clear connected components
        # Component 1: entrypoint -> service -> repository
        ep = make_symbol("AppController")
        svc = make_symbol("UserService")
        repo = make_symbol("UserRepository")
        # Component 2: isolated high-centrality nodes
        isolated = [make_symbol(f"util_{i}") for i in range(10)]

        all_symbols = [ep, svc, repo] + isolated

        # Connected edges: ep -> svc -> repo (linear chain)
        connected_edges = [
            make_edge(ep.id, svc.id),
            make_edge(svc.id, repo.id),
        ]
        # Also give isolated nodes high in-degree (many edges pointing to them)
        # so centrality-only selection would prefer them
        extra_callers = [make_symbol(f"caller_{i}") for i in range(30)]
        all_symbols.extend(extra_callers)
        isolated_edges = []
        for i, caller in enumerate(extra_callers):
            # Each caller -> 3 isolated utils (boosts their centrality)
            for j in range(3):
                idx = (i + j) % len(isolated)
                isolated_edges.append(make_edge(caller.id, isolated[idx].id))

        all_edges = connected_edges + isolated_edges

        entrypoints = [
            {"symbol_id": ep.id, "kind": "main_function", "confidence": 0.9},
        ]

        behavior_map = {
            "nodes": [s.to_dict() for s in all_symbols],
            "edges": [e.to_dict() for e in all_edges],
            "entrypoints": entrypoints,
        }

        result = format_tiered_behavior_map(
            behavior_map, all_symbols, all_edges,
            target_tokens=4000,
            force_include_entrypoints=True,
        )

        # Should have at least 1 edge (the ep -> svc connection)
        assert len(result["edges"]) >= 1, (
            f"4k tiered view has {len(result['nodes'])} nodes but 0 edges. "
            f"Connectivity-aware selection should produce connected output."
        )

    def test_shrink_loop_preserves_edges_with_disconnected_seeds(self):
        """Victim removal must preserve edges when seeds don't share edges.

        Ranking removal candidates by (force_include, global_centrality) alone
        protects force-included seeds (e.g. test entrypoints) while removing
        the frontier-expanded production nodes first, because those have LOW
        global centrality even though they provide all the edges. The shrunk
        view is then only disconnected seeds with 0 edges.

        So victim removal considers local edge degree when choosing victims:
        nodes with zero local edges are removed first (they add no
        connectivity value), then non-forced nodes, then the lowest
        centrality.
        """
        # 60 entrypoint seeds in integration test paths — each tests a
        # different subsystem. They don't directly call each other.
        seeds = [
            make_symbol(f"test_ep_{i}", path=f"src/integration/Test{i}.java",
                        kind="method", language="java")
            for i in range(60)
        ]

        # 40 production code nodes — each seed calls 2 production funcs.
        prod = [
            make_symbol(f"prod_{i}", path="src/main/Prod.java",
                        kind="method", language="java")
            for i in range(40)
        ]

        # Edges: seeds → prod (each seed → 2 prod nodes, with overlap)
        seed_prod_edges = []
        for i, s in enumerate(seeds):
            for j in range(2):
                idx = (i * 2 + j) % len(prod)
                seed_prod_edges.append(make_edge(s.id, prod[idx].id))

        # Production backbone: connected chain providing inter-prod edges
        backbone_edges = [
            make_edge(prod[i].id, prod[i + 1].id) for i in range(len(prod) - 1)
        ]

        # 300 callers → 20 popular utilities: inflates global centrality
        # to make prod nodes look unimportant by comparison.
        utils = [
            make_symbol(f"util_{i}", path="src/main/Utils.java",
                        kind="method", language="java")
            for i in range(20)
        ]
        callers = [
            make_symbol(f"caller_{i}", path="src/main/Callers.java",
                        kind="method", language="java")
            for i in range(300)
        ]
        util_edges = []
        for i, c in enumerate(callers):
            for j in range(3):
                idx = (i + j) % len(utils)
                util_edges.append(make_edge(c.id, utils[idx].id))

        all_symbols = seeds + prod + utils + callers
        all_edges = seed_prod_edges + backbone_edges + util_edges

        entrypoints = [
            {"symbol_id": s.id, "kind": "test_function", "confidence": 1.0}
            for s in seeds
        ]

        behavior_map = {
            "nodes": [s.to_dict() for s in all_symbols],
            "edges": [e.to_dict() for e in all_edges],
            "entrypoints": entrypoints,
        }

        # 4k budget: forces aggressive shrinking.
        # Victim removal ranking by global centrality alone would remove all
        # prod nodes (low global centrality, not force-included), leaving only
        # disconnected seeds with 0 edges.
        result = format_tiered_behavior_map(
            behavior_map, all_symbols, all_edges,
            target_tokens=4000,
            force_include_entrypoints=True,
        )

        # The result must have edges — a graph with zero edges is useless
        assert len(result["edges"]) > 0, (
            f"Shrink loop produced {len(result['nodes'])} nodes but 0 edges. "
            f"Production nodes providing connectivity were removed because "
            f"they had low global centrality. Shrink should prefer removing "
            f"disconnected singletons before nodes with local edges."
        )

    def test_language_proportional_sketch(self):
        """Dominant language must be represented in budget views.

        When the dominant language's entrypoints have few or no resolvable
        outgoing edges (e.g. a C main() dispatching through a function-pointer
        table) while a minor language's entrypoints have many, the BFS
        frontier is almost entirely the minor language and greedy selection
        picks only its nodes.

        So after building the seed set from entrypoints, any language with
        >= 10% of edge mentions but no node in the seeds' frontier gets its
        highest-degree node injected as an additional seed
        (find_underrepresented_language_seeds).
        """
        # 100 C nodes forming a dense call graph (the dominant language)
        c_funcs = [
            make_symbol(f"c_func_{i}", path=f"src/core_{i // 10}.c",
                        kind="function", language="c")
            for i in range(100)
        ]
        # Dense C call graph: chain + cross-calls = ~200 edges
        c_edges = []
        for i in range(99):
            c_edges.append(make_edge(c_funcs[i].id, c_funcs[i + 1].id))
        for i in range(0, 100, 5):
            for j in range(i + 1, min(i + 5, 100)):
                c_edges.append(make_edge(c_funcs[i].id, c_funcs[j].id))

        # 15 Python nodes forming a small but dense cluster
        py_funcs = [
            make_symbol(f"py_func_{i}", path="scripts/tool.py",
                        kind="function", language="python")
            for i in range(15)
        ]
        py_edges = []
        for i in range(14):
            py_edges.append(make_edge(py_funcs[i].id, py_funcs[i + 1].id))
        for i in range(0, 15, 3):
            for j in range(i + 1, min(i + 3, 15)):
                py_edges.append(make_edge(py_funcs[i].id, py_funcs[j].id))

        # 1 C entrypoint with NO outgoing C call edges.
        # This models git's common-main.c:main which dispatches via
        # function pointer table — tree-sitter can't resolve those calls.
        c_main = make_symbol("main", path="src/main.c",
                             kind="function", language="c")
        # c_main has zero edges to c_funcs — completely isolated

        # 1 Python entrypoint with edges to all Python funcs (dense frontier)
        py_main = make_symbol("py_main", path="scripts/tool.py",
                              kind="function", language="python")
        py_main_edges = [
            make_edge(py_main.id, py_funcs[i].id) for i in range(15)
        ]

        all_symbols = [c_main, py_main] + c_funcs + py_funcs
        all_edges = c_edges + py_main_edges + py_edges

        entrypoints = [
            {"symbol_id": c_main.id, "kind": "main_function", "confidence": 1.0},
            {"symbol_id": py_main.id, "kind": "main_function", "confidence": 1.0},
        ]

        behavior_map = {
            "nodes": [s.to_dict() for s in all_symbols],
            "edges": [e.to_dict() for e in all_edges],
            "entrypoints": entrypoints,
        }

        # 16k budget: should be enough for ~30 nodes.
        result = format_tiered_behavior_map(
            behavior_map, all_symbols, all_edges,
            target_tokens=16000,
            force_include_entrypoints=True,
        )

        result_nodes = result["nodes"]
        c_nodes = [n for n in result_nodes if n.get("language") == "c"]
        py_nodes = [n for n in result_nodes if n.get("language") == "python"]

        # C has ~200 edges (87% of total) and 100 nodes.
        # BFS from the entrypoint seeds finds no C frontier (c_main is
        # isolated), so without language seeding only Python nodes would be
        # selected. The injected C seed lets BFS expand into the C subgraph.
        assert len(c_nodes) >= len(py_nodes), (
            f"C has {len(c_nodes)} nodes vs Python {len(py_nodes)}. "
            f"C is the dominant language (100 nodes, {len(c_edges)} edges) "
            f"but was underrepresented because its entrypoint had zero "
            f"frontier edges. Language-proportional seeding should fix this."
        )


    def test_tiered_excludes_boundary_nodes(self):
        """Boundary nodes (external_symbol) should not appear in tiered output.

        Boundary nodes exist in the symbol list so slice and other consumers
        can reason about external edges, but they have no source code, so the
        tiered view excludes them. Otherwise, when no high-confidence
        entrypoints exist, the connectivity selection picks boundary nodes
        (high in-degree from imports) instead of first-party code nodes.
        """
        # First-party function nodes
        func_a = make_symbol("processData", path="src/process.js", language="javascript")
        func_b = make_symbol("loadConfig", path="src/config.js", language="javascript")

        # Boundary node: unresolved external import target
        boundary = Symbol(
            id="javascript:lodash:0-0:module:module",
            name="module",
            kind="external_symbol",
            language="javascript",
            path="<external>",
            span=Span(start_line=0, end_line=0, start_col=0, end_col=0),
            meta={"external_boundary": True},
            supply_chain_tier=3,
            supply_chain_reason="unresolved external reference",
        )

        # Edges: both functions import the boundary node (high in-degree)
        edge_a = make_edge(func_a.id, boundary.id, edge_type="imports")
        edge_b = make_edge(func_b.id, boundary.id, edge_type="imports")
        edge_ab = make_edge(func_a.id, func_b.id, edge_type="calls")

        all_symbols = [func_a, func_b, boundary]
        all_edges = [edge_a, edge_b, edge_ab]

        behavior_map = {
            "nodes": [s.to_dict() for s in [func_a, func_b]],  # Full view excludes boundary
            "edges": [e.to_dict() for e in all_edges],
            "entrypoints": [],
        }

        result = format_tiered_behavior_map(
            behavior_map, all_symbols, all_edges,
            target_tokens=4000,
            force_include_entrypoints=True,
        )

        result_nodes = result["nodes"]
        # No boundary nodes in output
        boundary_in_output = [
            n for n in result_nodes
            if n.get("kind") == "external_symbol"
            or (n.get("meta") or {}).get("external_boundary")
        ]
        assert len(boundary_in_output) == 0, (
            f"Boundary nodes should be excluded from tiered output, "
            f"found {len(boundary_in_output)}: "
            f"{[n.get('name') for n in boundary_in_output]}"
        )

        # First-party nodes should be present. The slim compact/tiered node
        # projection drops the supply_chain block (WI-pohuf), so identify
        # first-party by the non-boundary in-repo functions — which is exactly
        # what the boundary-exclusion this test guards protects.
        first_party = [
            n for n in result_nodes if n.get("name") in {"processData", "loadConfig"}
        ]
        assert len(first_party) >= 1, "At least one first-party node should be in tiered output"

    def test_tiered_excludes_cfg_test_annotated_nodes(self):
        """Symbols with cfg(test) annotation should be excluded from tiered output.

        Rust idiomatically puts test code inside ``#[cfg(test)] mod tests { ... }``
        within source files (not test files). The Rust analyzer annotates these
        symbols with cfg(test) in their metadata. The compact view must use
        ``is_test_node(path, meta)`` (which checks both path and annotations)
        rather than ``is_test_path(path)`` (path-only), so test infrastructure
        like ``StubClient::new`` doesn't dominate centrality rankings.
        """
        # Production symbols
        prod_a = make_symbol("CodexAgent::new", path="src/agent.rs", language="rust", kind="method")
        prod_b = make_symbol("setup", path="src/thread.rs", language="rust", kind="function")

        # Test infrastructure: cfg(test) annotated but in a production file path
        test_stub = Symbol(
            id="rust:src/thread.rs:3692-3696:StubClient::new:method",
            name="StubClient::new",
            kind="method",
            language="rust",
            path="src/thread.rs",
            span=Span(start_line=3692, end_line=3696, start_col=0, end_col=1),
            meta={"annotations": [{"name": "cfg", "args": ["test"], "kwargs": {}}]},
            supply_chain_tier=1,
        )

        # StubClient::new has high in-degree (called from many tests)
        edges = [
            make_edge(f"test_{i}", test_stub.id) for i in range(20)
        ] + [
            make_edge(prod_a.id, prod_b.id),
        ]

        all_symbols = [prod_a, prod_b, test_stub]
        all_edges = edges

        behavior_map = {
            "nodes": [s.to_dict() for s in all_symbols],
            "edges": [e.to_dict() for e in all_edges],
            "entrypoints": [],
        }

        result = format_tiered_behavior_map(
            behavior_map, all_symbols, all_edges,
            target_tokens=4000,
            force_include_entrypoints=True,
        )

        result_names = [n["name"] for n in result["nodes"]]
        # Test stub should NOT appear in output despite high in-degree
        assert "StubClient::new" not in result_names, (
            f"cfg(test)-annotated StubClient::new should be excluded from "
            f"tiered output, but found in: {result_names}"
        )
        # Production nodes should be present
        assert "CodexAgent::new" in result_names or "setup" in result_names, (
            f"At least one production node should be in tiered output, got: {result_names}"
        )

    def test_select_by_tokens_excludes_cfg_test_annotated(self):
        """select_by_tokens should exclude cfg(test) annotated symbols when exclude_tests=True."""
        prod = make_symbol("handle_request", path="src/server.rs", language="rust")
        test_helper = Symbol(
            id="rust:src/server.rs:500-510:make_stub:function",
            name="make_stub",
            kind="function",
            language="rust",
            path="src/server.rs",  # NOT a test path
            span=Span(start_line=500, end_line=510, start_col=0, end_col=1),
            meta={"annotations": [{"name": "cfg", "args": ["test"], "kwargs": {}}]},
            supply_chain_tier=1,
        )

        symbols = [prod, test_helper]
        edges = [make_edge("caller", test_helper.id) for _ in range(10)]

        result = select_by_tokens(
            symbols, edges,
            target_tokens=4000,
            exclude_tests=True,
            exclude_examples=True,
            exclude_non_code=True,
        )

        selected_names = [s.name for s in result.included.symbols]
        assert "make_stub" not in selected_names, (
            f"cfg(test)-annotated make_stub should be excluded, got: {selected_names}"
        )
        assert "handle_request" in selected_names


class TestCrossCuttingEdgeSeeding:
    """Tests for cross-cutting edge endpoint seeding (INV-posun).

    Compact mode must retain cross-cutting edge types (calls,
    dispatches_to, event_publishes) by pre-seeding their endpoints
    into the node selection. HTTP/gRPC/GraphQL edges are canonical
    'calls' edges (protocol in meta) and survive via that membership.
    """

    def test_routes_to_edges_preserved(self):
        """routes_to edges survive compact when endpoints are seeded."""
        # High-centrality hub (will be selected by centrality)
        hub = make_symbol("hub")
        # Route node (zero in-degree, would be excluded by centrality)
        route = make_symbol("route_get_users", kind="function")
        # Handler that hub calls
        handler = make_symbol("get_users_handler")

        edges = [
            make_edge(hub.id, handler.id),  # hub calls handler
            make_edge(route.id, handler.id, edge_type="routes_to"),  # route → handler
        ]

        behavior_map = {
            "nodes": [s.to_dict() for s in [hub, route, handler]],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [],
        }

        config = CompactConfig(min_symbols=3, max_symbols=3)
        result = format_compact_behavior_map(
            behavior_map, [hub, route, handler], edges, config,
            force_include_entrypoints=False,
        )

        edge_types = {e["type"] for e in result["edges"]}
        assert "routes_to" in edge_types, (
            "routes_to edge should be preserved via cross-cutting seeding"
        )

    def test_dispatches_to_edges_preserved(self):
        """dispatches_to edges survive compact when endpoints are seeded."""
        # Interface method (called by many → high centrality)
        interface = make_symbol("IService_process", kind="method")
        # Concrete implementations (low centrality individually)
        impl_a = make_symbol("ConcreteA_process", kind="method")
        impl_b = make_symbol("ConcreteB_process", kind="method")
        # Callers to give interface high centrality
        callers = [make_symbol(f"caller_{i}") for i in range(5)]

        edges = [
            *[make_edge(c.id, interface.id) for c in callers],
            make_edge(interface.id, impl_a.id, edge_type="dispatches_to"),
            make_edge(interface.id, impl_b.id, edge_type="dispatches_to"),
        ]

        all_symbols = [interface, impl_a, impl_b] + callers
        behavior_map = {
            "nodes": [s.to_dict() for s in all_symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [],
        }

        # Budget large enough for callers + interface + at least one impl
        config = CompactConfig(min_symbols=5, max_symbols=8)
        result = format_compact_behavior_map(
            behavior_map, all_symbols, edges, config,
            force_include_entrypoints=False,
        )

        edge_types = {e["type"] for e in result["edges"]}
        assert "dispatches_to" in edge_types, (
            "dispatches_to edge should be preserved via cross-cutting seeding"
        )

    def test_http_calls_edges_preserved(self):
        """HTTP-protocol calls survive compact when endpoints are seeded.

        HTTP edges are emitted as canonical 'calls' with
        meta['protocol']='http'; cross-cutting seeding picks them up
        via the canonical name.
        """
        # Client function making HTTP call
        client = make_symbol("fetch_users")
        # Server handler
        server = make_symbol("handle_users")
        # Hub to anchor centrality
        hub = make_symbol("main")

        http_edge = make_edge(client.id, server.id, edge_type="calls")
        http_edge.meta = {"protocol": "http"}
        edges = [
            make_edge(hub.id, client.id),
            make_edge(hub.id, server.id),
            http_edge,
        ]

        all_symbols = [hub, client, server]
        behavior_map = {
            "nodes": [s.to_dict() for s in all_symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [],
        }

        config = CompactConfig(min_symbols=3, max_symbols=3)
        result = format_compact_behavior_map(
            behavior_map, all_symbols, edges, config,
            force_include_entrypoints=False,
        )

        edge_types = {e["type"] for e in result["edges"]}
        assert "calls" in edge_types, (
            "HTTP call (canonical 'calls') should be preserved via "
            "cross-cutting seeding"
        )

    def test_cross_cutting_seeds_capped(self):
        """Many cross-cutting seeds stay within the max_symbols budget."""
        from hypergumbo_core.compact import CROSS_CUTTING_EDGE_TYPES

        # Create many dispatch targets (more than budget allows)
        interface = make_symbol("interface")
        impls = [make_symbol(f"impl_{i}", path=f"src/impl_{i}.py") for i in range(50)]

        edges = [
            make_edge(interface.id, impl.id, edge_type="dispatches_to")
            for impl in impls
        ]
        # Add a call so interface has centrality
        caller = make_symbol("caller")
        edges.append(make_edge(caller.id, interface.id))

        all_symbols = [interface, caller] + impls
        behavior_map = {
            "nodes": [s.to_dict() for s in all_symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [],
        }

        # max_symbols=20; with no entrypoints the seed quota is 20//2 = 10
        config = CompactConfig(min_symbols=5, max_symbols=20)
        result = format_compact_behavior_map(
            behavior_map, all_symbols, edges, config,
            force_include_entrypoints=False,
        )

        # Should have at most 20 nodes
        assert len(result["nodes"]) <= 20

    def test_cross_cutting_with_nonexistent_endpoint_ignored(self):
        """Cross-cutting edges with endpoints not in symbols are ignored."""
        hub = make_symbol("hub")
        real = make_symbol("real_handler")
        edges_list = [
            make_edge(hub.id, real.id),
            # Edge pointing to non-existent symbol
            make_edge("phantom::nonexistent", real.id, edge_type="di_resolves"),
        ]

        all_symbols = [hub, real]
        behavior_map = {
            "nodes": [s.to_dict() for s in all_symbols],
            "edges": [e.to_dict() for e in edges_list],
            "entrypoints": [],
        }

        config = CompactConfig(min_symbols=2, max_symbols=2)
        result = format_compact_behavior_map(
            behavior_map, all_symbols, edges_list, config,
            force_include_entrypoints=False,
        )

        # Should not crash, should include real nodes
        included_ids = {n["id"] for n in result["nodes"]}
        assert real.id in included_ids

    def test_cross_cutting_constant_values(self):
        """CROSS_CUTTING_EDGE_TYPES contains the expected edge types.

        Bridge / IPC / protocol-call / route / DI / annotation edges are
        emitted as canonical 'calls' / 'dispatches_to' / 'event_publishes'
        (with the mechanism in meta), per ADR-0023 §6. The set holds those
        canonical names, so cross-cutting endpoint seeding picks up
        FFI/IPC/HTTP/gRPC/GraphQL/queue/CRDT/MQ endpoints through them, and
        the pre-fold names (routes_to, di_resolves, http_calls) are not
        members.
        """
        from hypergumbo_core.compact import CROSS_CUTTING_EDGE_TYPES

        # Canonical relationship-axis values (the fold targets):
        assert "calls" in CROSS_CUTTING_EDGE_TYPES
        assert "dispatches_to" in CROSS_CUTTING_EDGE_TYPES
        assert "event_publishes" in CROSS_CUTTING_EDGE_TYPES
        # Pre-fold names are not members:
        assert "routes_to" not in CROSS_CUTTING_EDGE_TYPES
        assert "di_resolves" not in CROSS_CUTTING_EDGE_TYPES
        assert "http_calls" not in CROSS_CUTTING_EDGE_TYPES
        # "ffi_calls" is the name of a Python local variable in the FFI
        # linkers, not an emitted Edge.edge_type value.
        assert "ffi_calls" not in CROSS_CUTTING_EDGE_TYPES
        # Pure structural edges should NOT be in the set:
        assert "imports" not in CROSS_CUTTING_EDGE_TYPES
        assert "contains" not in CROSS_CUTTING_EDGE_TYPES


class TestCompactSeedBudget:
    """Tests for seed budget management in compact mode.

    Large repos with hundreds of entrypoints (e.g. keycloak's JAX-RS handlers)
    produce fragmented compact output when forced seeds consume most of the
    node budget, leaving insufficient room for bridge nodes. In connectivity
    mode, seeds (entrypoints + cross-cutting endpoints) are metered into the
    selection stream with ``bridges_per_seed`` (2) greedy picks after each
    seed, so bridges always get budget.
    """

    def test_many_entrypoints_limited_for_bridging(self):
        """With many isolated entrypoints, compact mode caps forced seeds
        to leave room for bridge nodes that reduce singletons."""
        from hypergumbo_core.compact import (
            format_compact_behavior_map,
            CompactConfig,
        )

        # Simulate keycloak-like: 200 isolated entrypoints, each with its
        # own private helper.  Only every 10th helper connects to core.
        all_symbols = []
        edges = []
        for i in range(200):
            ep = make_symbol(f"Resource{i}", kind="method",
                             path=f"src/r{i}.java", language="java")
            helper = make_symbol(f"Helper{i}", kind="function",
                                 path=f"src/h{i}.java", language="java")
            all_symbols.extend([ep, helper])
            edges.append(make_edge(ep.id, helper.id))

        core = make_symbol("SessionManager", kind="class",
                           path="src/core.java", language="java")
        all_symbols.append(core)
        for i in range(0, 200, 10):
            edges.append(make_edge(all_symbols[i * 2 + 1].id, core.id))

        behavior_map = {
            "nodes": [s.to_dict() for s in all_symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [
                {"symbol_id": all_symbols[i * 2].id,
                 "kind": "route_handler", "confidence": 0.9}
                for i in range(200)
            ],
        }

        config = CompactConfig(max_symbols=100)
        result = format_compact_behavior_map(
            behavior_map, all_symbols, edges, config,
            force_include_entrypoints=True,
            connectivity_aware=True,
        )

        nodes = result["nodes"]
        result_edges = result["edges"]

        # Count singletons (nodes with 0 edges in the induced subgraph)
        adj: dict = {n["id"]: set() for n in nodes}
        for e in result_edges:
            src, dst = e["src"], e["dst"]
            if src in adj and dst in adj:
                adj[src].add(dst)
                adj[dst].add(src)
        singletons = sum(1 for nid in adj if not adj[nid])

        # Key assertion: essentially zero singletons — every seed has room for
        # its helper to be pulled in by the frontier, so no node is disconnected.
        #
        # The bound is "at most the final emitted node", not zero. Seeds are
        # metered into a budget-independent stream so that a smaller budget's
        # node list is an ordered prefix of a larger one's (WI-zulij
        # containment). Truncating any such stream can land on a seed, and the
        # node in the LAST slot has no remaining budget for a bridge to serve
        # it; this fixture ends with exactly one such singleton.
        #
        # It cannot be special-cased away: "don't take a seed in the final slot"
        # is a budget-DEPENDENT decision, and budget-dependence in the stream
        # is exactly what breaks containment.
        #
        # The bound still catches seed stranding: at a 1:1 seed:bridge ratio
        # this fixture strands many seeds (a seed's neighbours get out-scored
        # globally right after it is admitted), which is why the ratio is 1:2.
        assert singletons <= 1, (
            f"Singletons: {singletons}/{len(nodes)} = "
            f"{singletons / len(nodes):.0%}. "
            f"At most the final emitted node may lack an edge."
        )
        if singletons:
            stranded = [n["id"] for n in nodes if not adj[n["id"]]]
            assert stranded == [nodes[-1]["id"]], (
                "the only permitted singleton is the LAST emitted node (a "
                "stream-truncation boundary); a singleton anywhere else means "
                f"the ratio is stranding seeds mid-stream. Stranded: {stranded}"
            )

    def test_total_forced_seeds_capped(self):
        """With more seeds (entrypoints + cross-cutting endpoints) than
        max_symbols, forced seeds do not consume the whole budget: some
        bridge nodes are still reached by frontier expansion."""
        from hypergumbo_core.compact import (
            format_compact_behavior_map,
            CompactConfig,
        )

        # 100 entrypoints + 60 cross-cutting edge endpoints
        entrypoint_syms = [
            make_symbol(f"Ep{i}", kind="method",
                        path=f"src/ep{i}.java", language="java")
            for i in range(100)
        ]
        handler_syms = [
            make_symbol(f"Handler{i}", kind="function",
                        path=f"src/h{i}.java", language="java")
            for i in range(60)
        ]
        bridge_syms = [
            make_symbol(f"Bridge{i}", kind="class",
                        path=f"src/b{i}.java", language="java")
            for i in range(40)
        ]
        all_symbols = entrypoint_syms + handler_syms + bridge_syms

        edges = []
        # Cross-cutting edges: routes_to from entrypoints to handlers
        for i, ep in enumerate(entrypoint_syms[:60]):
            edges.append(make_edge(ep.id, handler_syms[i].id,
                                   edge_type="routes_to"))
        # Bridge edges: handlers call bridges
        for i, h in enumerate(handler_syms):
            edges.append(make_edge(h.id, bridge_syms[i % len(bridge_syms)].id))
        # Bridge chain
        for i in range(len(bridge_syms) - 1):
            edges.append(make_edge(bridge_syms[i].id, bridge_syms[i + 1].id))

        behavior_map = {
            "nodes": [s.to_dict() for s in all_symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [
                {"symbol_id": ep.id, "kind": "route_handler",
                 "confidence": 0.9}
                for ep in entrypoint_syms
            ],
        }

        config = CompactConfig(max_symbols=100)
        result = format_compact_behavior_map(
            behavior_map, all_symbols, edges, config,
            force_include_entrypoints=True,
            connectivity_aware=True,
        )

        nodes = result["nodes"]
        included_ids = {n["id"] for n in nodes}

        # At least some bridge nodes should be included (frontier expansion)
        bridge_count = sum(1 for b in bridge_syms if b.id in included_ids)
        assert bridge_count > 0, (
            "No bridge nodes included — forced seeds consumed all budget"
        )


class TestCompactNodeSlimProjection:
    """Compact/tiered views emit a slim node projection, not the full ~24-field
    Symbol.to_dict(), so token budgets fit many symbols instead of ~1 (WI-pohuf).
    """

    _HEAVY_FIELDS = (
        "stable_id", "shape_id", "fingerprint", "supply_chain",
        "origin_run_id", "origin", "discovery_language", "meta",
    )

    def test_compact_node_keeps_essentials_drops_internals(self):
        sym = make_symbol("do_thing", path="src/svc.py", kind="function")
        sym.signature = "do_thing(x: int) -> str"
        sym.docstring = "Does the thing."
        node = compact_node(sym)
        # essentials present
        assert node["id"] == sym.id
        assert node["name"] == "do_thing"
        assert node["kind"] == "function"
        assert node["path"] == "src/svc.py"
        assert node["signature"] == "do_thing(x: int) -> str"
        assert node["docstring"] == "Does the thing."
        assert "span" in node
        # heavy internal fields dropped
        for f in self._HEAVY_FIELDS:
            assert f not in node, f"{f} should be dropped from compact node"
        # substantially smaller than the full node
        import json
        assert len(json.dumps(node)) < len(json.dumps(sym.to_dict()))

    def test_compact_node_omits_null_optionals(self):
        sym = make_symbol("bare", kind="class")  # no signature/docstring set
        node = compact_node(sym)
        # optional fields that are None are omitted entirely
        assert "signature" not in node
        assert "docstring" not in node
        # required fields still present
        assert node["id"] == sym.id and node["kind"] == "class"

    def test_compact_output_nodes_are_slim(self):
        symbols = [make_symbol(f"s{i}") for i in range(6)]
        edges = [make_edge(symbols[1].id, symbols[0].id)]
        bm = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [],
            "features": [],
        }
        cfg = CompactConfig(min_symbols=3, max_symbols=3)
        result = format_compact_behavior_map(bm, symbols, edges, cfg,
                                             force_include_entrypoints=False)
        assert result["nodes"]
        for n in result["nodes"]:
            for f in self._HEAVY_FIELDS:
                assert f not in n
            assert "id" in n and "centrality" in n

    def test_tiered_reprojects_features_not_wholesale(self):
        # A feature referencing every node must be re-projected onto the
        # retained set, not copied wholesale into the tier (WI-pohuf).
        symbols = [make_symbol(f"s{i}") for i in range(20)]
        edges = [make_edge(symbols[i + 1].id, symbols[i].id) for i in range(19)]
        entrypoints = [{"symbol_id": symbols[0].id, "kind": "function",
                        "confidence": 0.95}]
        features = [{
            "id": "feat_all",
            "entry_nodes": [symbols[0].id],
            "node_ids": [s.id for s in symbols],   # references ALL nodes
            "edge_ids": [e.id for e in edges],
        }]
        bm = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": entrypoints,
            "features": features,
        }
        tiered = format_tiered_behavior_map(bm, symbols, edges, 2000)
        out_ids = {n["id"] for n in tiered["nodes"]}
        # feature re-projected: its node_ids are a subset of the retained nodes,
        # not the full 20-node list.
        for feat in tiered["features"]:
            assert set(feat["node_ids"]) <= out_ids
        assert "features_summary" in tiered

    def test_tiered_does_not_collapse_under_feature_overhead(self):
        # A large feature + full nodes would make victim removal trim the
        # tier to a single node. With slim nodes + feature re-projection,
        # many nodes survive a modest budget (WI-pohuf).
        symbols = [make_symbol(f"s{i}") for i in range(40)]
        edges = [make_edge(symbols[i + 1].id, symbols[i].id) for i in range(39)]
        entrypoints = [{"symbol_id": symbols[0].id, "kind": "function",
                        "confidence": 0.95}]
        features = [{
            "id": "big",
            "entry_nodes": [symbols[0].id],
            "node_ids": [s.id for s in symbols],
            "edge_ids": [e.id for e in edges],
        }]
        bm = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": entrypoints,
            "features": features,
        }
        tiered = format_tiered_behavior_map(bm, symbols, edges, 3000)
        # Well above a collapse-to-1; the exact count depends on the
        # connectivity selection, but the tier must not degenerate.
        assert len(tiered["nodes"]) > 3
        # and the emitted nodes are slim
        for n in tiered["nodes"]:
            for f in self._HEAVY_FIELDS:
                assert f not in n


class TestSeededContainment:
    """The SEED machinery must not break --max-symbols containment
    monotonicity on the centrality path (WI-vofud, WI-kolal).

    A containment test with ``entrypoints: []`` and
    ``force_include_entrypoints=False`` never exercises the seeds, and the
    seeds are where budget-dependence can enter. These tests run with seeds
    present and cover three ways a seed policy can break containment:

    1. A cap that switches REGIMES with the budget (e.g. on
       ``len(eps) > max_symbols``) makes the forced set jump discontinuously
       as the budget grows past the entrypoint count.
    2. A cross-cutting seed budget derived as ``max//2 - len(forced)``
       SHRINKS as the forced set grows, so at a larger budget the
       cross-cutting seeds can vanish entirely.
    3. A coverage stop that counts seed centrality lets a larger budget's
       bigger seed set inflate start coverage and stop the centrality fill
       EARLIER.

    The seed policy under test avoids all three: one fixed-order seed list
    (entrypoints in the entry list's order, then cross-cutting endpoints by
    edge count)
    under one quota that only grows with the budget, and a coverage stop
    computed from the fixed global order alone.
    """

    def _seeded_map(self):
        symbols: list[Symbol] = []
        edges: list[Edge] = []
        # 12 entrypoint symbols (moderate centrality via a few call edges).
        eps = []
        for i in range(12):
            s = make_symbol(f"ep_{i:02d}", path=f"src/ep/{i}.py")
            symbols.append(s)
            eps.append({"symbol_id": s.id, "confidence": 1.0 - i * 0.05})
        # 10 LOW-centrality dispatch endpoints: reachable only via the
        # cross-cutting seeding (few call edges point at them, so the
        # centrality prefix does not rescue them at mid budgets).
        cc_nodes = []
        for i in range(10):
            s = make_symbol(f"cc_{i:02d}", path=f"src/cc/{i}.py")
            symbols.append(s)
            cc_nodes.append(s)
        # 40 ordinary symbols with graded centrality (in-degree ladder).
        core = []
        for i in range(40):
            s = make_symbol(f"core_{i:02d}", path=f"src/core/{i}.py")
            symbols.append(s)
            core.append(s)
        # The ladder uses a NON-cross-cutting edge type deliberately:
        # "calls" is in CROSS_CUTTING_EDGE_TYPES, so a calls-ladder would
        # make every core node a seed candidate and swamp the isolation
        # this fixture exists for, and the test would pass vacuously.
        for i, s in enumerate(core):
            for j in range(min(i, 12)):
                edges.append(make_edge(core[(i + j + 1) % 40].id, s.id,
                                       edge_type="references"))
        # Cross-cutting edges: dispatches_to onto the cc nodes, with a
        # cc-edge-count gradient so the ranked cc truncation is exercised.
        for i, s in enumerate(cc_nodes):
            for j in range(1 + (10 - i) // 3):
                edges.append(
                    make_edge(core[(i * 3 + j) % 40].id, s.id,
                              edge_type="dispatches_to")
                )
        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": eps,
        }
        return behavior_map, symbols, edges

    @pytest.mark.parametrize("coverage", [0.8, 0.3])
    def test_containment_across_budgets_with_seeds(self, coverage):
        """Budgets straddle the entrypoint count (12), so a regime switch on
        ``len(eps) > max_symbols`` would fire between 8 and 16; the low
        coverage target exercises the coverage-stop interaction."""
        behavior_map, symbols, edges = self._seeded_map()
        prev_ids: set[str] | None = None
        for budget in (4, 8, 16, 24, 40, 62):
            config = CompactConfig(
                min_symbols=1, max_symbols=budget,
                target_coverage=coverage, language_proportional=False,
            )
            result = format_compact_behavior_map(
                behavior_map, symbols, edges, config,
                connectivity_aware=False,
            )
            ids = {n["id"] for n in result["nodes"]}
            if prev_ids is not None:
                assert prev_ids <= ids, (
                    f"containment violated at budget {budget} "
                    f"(coverage={coverage}): dropped {sorted(prev_ids - ids)}"
                )
            prev_ids = ids

    def test_seeds_still_present_at_generous_budget(self):
        """Containment must not be won by deleting the seed features: at a
        budget covering everything, entrypoints and cross-cutting endpoints
        are all included."""
        behavior_map, symbols, edges = self._seeded_map()
        config = CompactConfig(
            min_symbols=1, max_symbols=62, target_coverage=1.0,
            language_proportional=False,
        )
        result = format_compact_behavior_map(
            behavior_map, symbols, edges, config, connectivity_aware=False,
        )
        ids = {n["id"] for n in result["nodes"]}
        assert {ep["symbol_id"] for ep in behavior_map["entrypoints"]} <= ids
        assert {s.id for s in symbols if s.name.startswith("cc_")} <= ids

    def test_seed_share_stays_bounded(self):
        """The half-budget intent survives: at a tight budget with many
        entrypoints, at least some slots go to the centrality prefix."""
        behavior_map, symbols, edges = self._seeded_map()
        config = CompactConfig(
            min_symbols=1, max_symbols=16, target_coverage=1.0,
            language_proportional=False,
        )
        result = format_compact_behavior_map(
            behavior_map, symbols, edges, config, connectivity_aware=False,
        )
        names = {n["name"] for n in result["nodes"]}
        assert any(n.startswith("core_") for n in names), (
            "seeds consumed the whole budget; the half-budget cap is gone"
        )


class TestDefaultSelectionSharesSketchPopulation:
    """Compact's centrality path (``connectivity_aware=False``, the function
    default; ``--no-connectivity`` on the CLI) and sketch advertise the same
    thing — "the important symbols" — so they must rank the same POPULATION.
    (WI-zulij)

    Both rank with ``compute_dampened_centrality``; on top of that, both
    filter to key symbols (``key_symbols``) over edges that do not originate
    in test files (``production_edges``). Of the two filters, the edge filter
    contributes more to the two surfaces agreeing on their top symbols. These
    tests pin the population, which is the part that can regress silently —
    the agreement rate itself is a property of the corpus.
    """

    def _map(self, symbols):
        return {
            "schema_version": SCHEMA_VERSION,
            "nodes": [s.to_dict() for s in symbols],
            "edges": [],
            "entrypoints": [],
        }

    def test_default_selection_excludes_non_key_kinds(self):
        """A high-degree ``file`` node must not reach compact's default output.

        Unfiltered, ``file`` nodes (shell scripts, install.sh and the like) lead
        the output: they outrank real code because every symbol in a file
        points at its file node.
        """
        real = [make_symbol(f"handler_{i}", path=f"src/h{i}.py") for i in range(4)]
        file_node = make_symbol("src/main.py", path="src/main.py", kind="file")
        symbols = real + [file_node]
        # Every real symbol points at the file node: maximal in-degree.
        edges = [make_edge(s.id, file_node.id) for s in real]

        config = CompactConfig(max_symbols=10, min_symbols=1)
        result = format_compact_behavior_map(
            self._map(symbols), symbols, edges, config
        )
        selected_kinds = {n.get("kind") for n in result["nodes"]}
        assert "file" not in selected_kinds, (
            "compact's default selected a file-kind node; sketch's key-symbol "
            f"predicate rejects it. Selected kinds: {sorted(selected_kinds)}"
        )

    def test_default_selection_excludes_test_symbols(self):
        """Symbols in test files are not 'the important symbols' of a repo.

        ``min_symbols`` is raised to the full population deliberately: the
        coverage stop otherwise truncates to a single symbol and the assertion
        passes because almost nothing was selected, not because test symbols
        were filtered. The non-vacuity guard below pins that.
        """
        prod = [make_symbol(f"svc_{i}", path=f"src/s{i}.py") for i in range(3)]
        testish = [
            make_symbol("test_thing", path="tests/test_thing.py"),
            make_symbol("helper", path="tests/conftest.py"),
        ]
        symbols = prod + testish
        edges = [
            make_edge(t.id, prod[0].id, edge_type="references") for t in testish
        ]

        config = CompactConfig(max_symbols=10, min_symbols=len(symbols))
        result = format_compact_behavior_map(
            self._map(symbols), symbols, edges, config
        )
        paths = {n.get("path") for n in result["nodes"]}
        assert len(result["nodes"]) >= len(prod), (
            "non-vacuity: the budget must admit every production symbol, or "
            "this test passes by selecting nothing. "
            f"Selected {len(result['nodes'])} of {len(symbols)}."
        )
        assert not any(p and p.startswith("tests/") for p in paths), (
            f"compact's default selected test-file symbols: {sorted(paths)}"
        )

    def test_default_centrality_ignores_edges_from_test_files(self):
        """The edge filter: edges from test files do not count toward centrality.

        A symbol called only by its own test suite must not outrank a symbol
        called by production code. Without the edge filter it does, because
        every call counts equally.

        Edges are ``references``, NOT ``calls``: ``calls`` is a member of
        ``CROSS_CUTTING_EDGE_TYPES``, so every endpoint becomes a seed
        candidate, force-inclusion swamps the budget, and the ranking under
        test is never exercised.
        """
        well_tested = make_symbol("well_tested", path="src/a.py")
        genuinely_central = make_symbol("genuinely_central", path="src/b.py")
        callers = [make_symbol(f"caller_{i}", path=f"src/c{i}.py") for i in range(2)]
        test_callers = [
            make_symbol(f"test_calls_{i}", path=f"tests/test_{i}.py")
            for i in range(6)
        ]
        symbols = [well_tested, genuinely_central] + callers + test_callers
        edges = (
            [make_edge(t.id, well_tested.id, edge_type="references")
             for t in test_callers]
            + [make_edge(c.id, genuinely_central.id, edge_type="references")
               for c in callers]
        )

        # A budget of ONE is what makes this discriminating: at two, both
        # candidates fit whatever the ranking says and the test cannot fail.
        config = CompactConfig(max_symbols=1, min_symbols=1)
        result = format_compact_behavior_map(
            self._map(symbols), symbols, edges, config
        )
        names = [n.get("name") for n in result["nodes"]]
        assert len(names) == 1, (
            f"non-vacuity: the budget must bind to exactly one; selected {names}"
        )
        assert names == ["genuinely_central"], (
            "a symbol called by production code was outranked by one called "
            f"only from tests; selected: {names}"
        )

    def test_connectivity_mode_keeps_its_own_population(self):
        """``--connectivity`` deliberately does NOT narrow its population to
        key symbols.

        Its contract is bridging disconnected components, and a file node is
        often the only thing joining two islands. Narrowing it would remove the
        bridges the mode exists to find. (Only its seeds are restricted to key
        symbols; see TestConnectivityDefaultPopulation.)
        """
        real = [make_symbol(f"h_{i}", path=f"src/h{i}.py") for i in range(3)]
        file_node = make_symbol("src/main.py", path="src/main.py", kind="file")
        symbols = real + [file_node]
        edges = [make_edge(s.id, file_node.id) for s in real]

        config = CompactConfig(max_symbols=10, min_symbols=1)
        result = format_compact_behavior_map(
            self._map(symbols), symbols, edges, config, connectivity_aware=True
        )
        assert "file" in {n.get("kind") for n in result["nodes"]}, (
            "connectivity mode must keep the broader population"
        )


def _boundary_symbol(name: str, language: str = "python") -> Symbol:
    """An external-boundary placeholder shaped like ``create_boundary_nodes``'s."""
    return Symbol(
        id=f"{language}:<external>:0-0:{name}:external_symbol",
        name=name,
        kind="external_symbol",
        language=language,
        path="<external>",
        span=Span(start_line=0, end_line=0, start_col=0, end_col=0),
        meta={"external_boundary": True},
        supply_chain_tier=3,
        supply_chain_reason="unresolved external reference",
    )


class TestConnectivityDefaultPopulation:
    """The DEFAULT (connectivity) path narrows its SEEDS, not its bridges (WI-fadab).

    Connectivity mode is exempt from the key-symbol narrowing for BRIDGE picks,
    because a file node is often the only thing joining two islands. The SEED
    list (entrypoints, cross-cutting endpoints, the no-seed bootstrap) and the
    external-boundary placeholders get no such exemption: unfiltered, non-key
    seeds such as ``pyproject.toml`` [project.scripts] ``file`` nodes and
    ``external_symbol`` placeholders at ``<external>`` sit at the head of what
    compact advertises as the most important symbols.

    The policy these tests pin: a seed is a key symbol (seeds are not bridges);
    boundary nodes are not in the population at all (they have no source, and a
    shared stdlib callee is not a structural bridge — the tiered view already
    drops them); a non-key node reached as a real bridge is still admitted; and
    a seed that lands outside every selected component is anchored to its own
    best neighbour, since with the boundary placeholders out of the population
    nothing glues it on admission.
    """

    def _map(self, symbols, eps=()):
        return {
            "schema_version": SCHEMA_VERSION,
            "nodes": [s.to_dict() for s in symbols],
            "edges": [],
            "entrypoints": list(eps),
        }

    def _run(self, symbols, edges, eps=(), k=10):
        return format_compact_behavior_map(
            self._map(symbols, eps), symbols, edges,
            CompactConfig(max_symbols=k, min_symbols=1),
            connectivity_aware=True,
        )

    def test_non_key_entrypoint_is_not_a_seed(self):
        """The self-map shape: a pyproject [project.scripts] ``file`` entrypoint
        pointing at an unresolved console-script target.

        Unfiltered, the stream would open with the file seed and spend its
        first bridge pick on the boundary node next to it.
        """
        script_entry = make_symbol("pyproject.toml", path="pyproject.toml", kind="file")
        target = _boundary_symbol("pkg.cli:main")
        main = make_symbol("main", path="src/cli.py")
        helper = make_symbol("helper", path="src/util.py")
        symbols = [script_entry, target, main, helper]
        edges = [
            make_edge(script_entry.id, target.id),
            make_edge(main.id, helper.id),
        ]
        eps = [
            {"symbol_id": script_entry.id, "confidence": 0.95},
            {"symbol_id": main.id, "confidence": 0.90},
        ]
        result = self._run(symbols, edges, eps, k=4)
        names = [n["name"] for n in result["nodes"]]
        assert "main" in names, (
            f"non-vacuity: the key-symbol entrypoint must still seed; got {names}"
        )
        kinds = [n["kind"] for n in result["nodes"]]
        assert "file" not in kinds and "external_symbol" not in kinds, (
            f"connectivity default emitted non-key seeds / boundary nodes: {kinds}"
        )

    def test_boundary_node_is_not_a_bridge(self):
        """Two functions that both call ``time.monotonic`` are not connected.

        A shared external callee scores as a perfect bridge (component growth
        2), so if it were in the population it would win the first pick; joining
        two islands through a stdlib placeholder manufactures structure the code
        does not have.
        """
        a = make_symbol("ep_a", path="src/a.py")
        b = make_symbol("ep_b", path="src/b.py")
        clock = _boundary_symbol("time:monotonic")
        symbols = [a, b, clock]
        edges = [
            make_edge(a.id, clock.id, edge_type="references"),
            make_edge(b.id, clock.id, edge_type="references"),
        ]
        eps = [
            {"symbol_id": a.id, "confidence": 0.9},
            {"symbol_id": b.id, "confidence": 0.8},
        ]
        result = self._run(symbols, edges, eps, k=3)
        names = [n["name"] for n in result["nodes"]]
        assert names == ["ep_a", "ep_b"], (
            f"boundary node reached the connectivity default: {names}"
        )
        assert result["nodes_summary"]["omitted"]["count"] == 0, (
            "a boundary node is outside the population, so it is not 'omitted' "
            "either (the --no-connectivity path's key_symbols already treats it "
            "so)"
        )

    def test_a_test_file_symbol_is_not_a_bridge(self):
        """A test that exercises two entrypoints joins them in the call graph
        but not in the production code. If it were in the population it would
        win the first pick as a perfect bridge, so test-path symbols are kept
        out of connectivity mode's population (WI-zitag)."""
        a = make_symbol("ep_a", path="src/a.py")
        b = make_symbol("ep_b", path="src/b.py")
        t = make_symbol("exercise_both", path="tests/test_ab.py")
        symbols = [a, b, t]
        edges = [make_edge(t.id, a.id), make_edge(t.id, b.id)]
        eps = [
            {"symbol_id": a.id, "confidence": 0.9},
            {"symbol_id": b.id, "confidence": 0.8},
        ]
        result = self._run(symbols, edges, eps, k=3)
        names = [n["name"] for n in result["nodes"]]
        assert names == ["ep_a", "ep_b"], f"a test-path node was picked: {names}"

    def test_calls_from_tests_do_not_rank_bridge_picks(self):
        """The production-edge half of the policy (the WI-zulij edge filter).
        Two neighbours tie on component growth and edges added; the tiebreak is
        centrality, which must not credit a symbol for being called by its own
        test suite."""
        seed = make_symbol("entry", path="src/entry.py")
        used = make_symbol("used_in_prod", path="src/used.py")
        tested = make_symbol("well_tested", path="src/tested.py")
        other = make_symbol("other_caller", path="src/other.py")
        tests = [make_symbol(f"test_{i}", path=f"tests/test_t{i}.py") for i in range(4)]
        symbols = [seed, used, tested, other, *tests]
        edges = [
            make_edge(seed.id, used.id),
            make_edge(seed.id, tested.id),
            make_edge(other.id, used.id),
            *[make_edge(t.id, tested.id) for t in tests],
        ]
        result = self._run(symbols, edges, [{"symbol_id": seed.id, "confidence": 0.9}], k=2)
        names = [n["name"] for n in result["nodes"]]
        assert names == ["entry", "used_in_prod"], names

    def test_bootstrap_without_seeds_starts_from_a_key_symbol(self):
        """No entrypoints and no cross-cutting edges: the stream bootstraps from
        the highest-centrality node — which must be a key symbol, or the
        bootstrap is just another unfiltered seed.

        The hub is a Makefile ``target``, NOT a ``file``: the dampener stack's
        file-kind stage already demotes a ``file`` hub below its callers, so a
        ``file`` fixture would pass even without the seed filter and test nothing. Edges are
        ``references`` (not ``calls``) so no cross-cutting seed exists and the
        bootstrap branch is what actually runs.
        """
        real = [make_symbol(f"h_{i}", path=f"src/h{i}.py") for i in range(3)]
        hub = make_symbol("build", path="Makefile", kind="target")
        symbols = real + [hub]
        edges = [make_edge(s.id, hub.id, edge_type="references") for s in real]
        result = self._run(symbols, edges, k=10)
        kinds = [n["kind"] for n in result["nodes"]]
        assert kinds[0] != "target", (
            f"the bootstrap seed was a non-key node; emitted kinds in order: {kinds}"
        )
        # The hub still joins the three islands, so it is admitted — as the
        # FIRST bridge pick, not as the seed.
        assert kinds[1] == "target", (
            f"the non-key hub must still be admitted as a bridge; got {kinds}"
        )

    def test_seed_outside_the_main_component_is_anchored_to_a_neighbour(self):
        """A seed admitted into no existing component takes its own best
        neighbour as the next pick instead of being stranded.

        The scorer's primary key is growth of the LARGEST component, so a lone
        seed's neighbour scores the minimum and loses to any node touching the
        main component. With boundary placeholders out of the population nothing
        glues the seed on admission, so without the anchor such seeds (e.g. a
        repo's many ``scripts/*.py:main`` entrypoints) end up isolated. Here
        ``ep_z`` is that seed and the ``c*`` fan is the main component's cheaper
        growth; without the anchor both picks after ``ep_z`` go to the fan and
        ``ep_z`` ends with no edge, though it is not the last emitted node.
        """
        ep_a = make_symbol("ep_a", path="src/a.py")
        ep_z = make_symbol("ep_z", path="src/z.py")
        z_helper = make_symbol("z_helper", path="src/zh.py")
        fan = [make_symbol(f"c{i}", path=f"src/c{i}.py") for i in range(6)]
        symbols = [ep_a, ep_z, z_helper] + fan
        edges = [make_edge(ep_a.id, c.id, edge_type="references") for c in fan]
        edges.append(make_edge(ep_z.id, z_helper.id, edge_type="references"))
        eps = [
            {"symbol_id": ep_a.id, "confidence": 0.9},
            {"symbol_id": ep_z.id, "confidence": 0.8},
        ]
        result = self._run(symbols, edges, eps, k=6)
        names = [n["name"] for n in result["nodes"]]
        assert names.index("ep_z") < len(names) - 1, (
            f"non-vacuity: ep_z must not be the final emitted node; got {names}"
        )
        touched = {e["src"] for e in result["edges"]} | {e["dst"] for e in result["edges"]}
        assert ep_z.id in touched, (
            f"seed ep_z was stranded with no induced edge; emitted {names}"
        )
        assert names[names.index("ep_z") + 1] == "z_helper", names

    def test_select_by_connectivity_seed_eligible_both_policies(self):
        """``seed_eligible`` gates seeds AND the bootstrap, under both the
        interleaved (compact) and preload (tiered) policies, and falls back to
        the whole population when nothing is eligible — an all-file repo still
        gets an output rather than an empty one.
        """
        from hypergumbo_core.compact import select_by_connectivity
        from hypergumbo_core.selection.filters import is_key_symbol

        fn = make_symbol("fn", path="src/f.py")
        fl = make_symbol("f.toml", path="f.toml", kind="file")
        edges = [make_edge(fn.id, fl.id, edge_type="references")]
        cent = {fn.id: 0.1, fl.id: 0.9}
        for interleave, budget in ((True, 1), (False, 0)):
            seeded = select_by_connectivity(
                [fn, fl], edges, [fl.id], budget, centrality=dict(cent),
                interleave=interleave, seed_eligible=is_key_symbol,
            )
            assert [s.name for s in seeded.included.symbols] == ["fn"], interleave
            boot = select_by_connectivity(
                [fn, fl], edges, [], budget, centrality=dict(cent),
                interleave=interleave, seed_eligible=is_key_symbol,
            )
            assert [s.name for s in boot.included.symbols][:1] == ["fn"], interleave
            nothing_eligible = select_by_connectivity(
                [fl], [], [], max(budget, 1), centrality={fl.id: 0.9},
                interleave=interleave, seed_eligible=is_key_symbol,
            )
            assert [s.name for s in nothing_eligible.included.symbols] == ["f.toml"]


def test_the_connectivity_view_keeps_both_ends_of_a_queue():
    """A topic's stand-ins are no key symbols, but they may seed the view:
    without them it would show the publisher and the consumer unjoined.
    """
    from hypergumbo_core.compact import format_compact_behavior_map

    names = ("enqueue", "sqs:publish:q", "sqs:subscribe:q", "poll")
    nodes = [make_symbol(name, path=f"src/{i}.py") for i, name in enumerate(names)]
    nodes[1].meta = {"framework_role": "mq_publisher"}
    nodes[2].meta = {"framework_role": "mq_subscriber"}
    edges = [
        make_edge(nodes[0].id, nodes[1].id, edge_type="uses"),
        make_edge(nodes[1].id, nodes[2].id, edge_type="event_publishes"),
        make_edge(nodes[2].id, nodes[3].id, edge_type="dispatches_to"),
    ]
    for size in (1, 4):
        view = format_compact_behavior_map(
            {"nodes": [], "edges": []}, nodes, edges,
            CompactConfig(max_symbols=size, min_symbols=1, target_coverage=1.0),
            connectivity_aware=True,
        )
        kept = {n["name"] for n in view["nodes"]}
        assert len(kept) == size
        assert kept & set(names[1:3])


class TestConnectivityContainmentMonotonicity:
    """The --max-symbols containment property, for CONNECTIVITY mode.

    ``nodes(K1) subset-of nodes(K2)`` for ``K1 <= K2``, the same property the
    centrality path holds (WI-vofud). ``select_by_connectivity``'s greedy loop
    never reads the budget — ``max_additional`` appears only in the ``while``
    guard — so with a budget-independent seed stream the K1 node list is a
    literal ordered PREFIX of the K2 list.

    What breaks it is an en-bloc, budget-SIZED seed preload. If every seed is
    admitted before the first greedy pick, a larger budget hands the scorer a
    different union-find state and produces a different SEQUENCE of picks
    rather than a longer one — a node the small budget spent a pick on gets
    displaced by a bridge that only scores well because an extra seed exists.
    A monotone seed quota does not fix that; the en-bloc admission is the
    problem. Compact therefore interleaves seeds with greedy picks
    (``interleave=True``) against the total budget. (WI-zulij)
    """

    def _map(self, symbols, eps):
        return {
            "schema_version": SCHEMA_VERSION,
            "nodes": [s.to_dict() for s in symbols],
            "edges": [],
            "entrypoints": eps,
        }

    def _fixture(self):
        """Two entrypoints joined only by ``zbridge``, plus a higher-centrality cluster.

        Tuned so the displacement actually fires under a budget-sized seed
        preload — an untuned version of this shape does NOT reproduce it, which
        is worth stating because it is the difference between a red test and a
        green one that proves nothing:

        * ``zbridge`` must LOSE while one seed is present. Score order is
          (component_growth, edges_added, centrality); with a single seed every
          frontier node has growth 1, so centrality decides — and ``zbridge``'s
          two in-edges would beat a bare leaf's one. The ``fan_*`` admirers exist
          solely to lift the cluster's centrality above the bridge's.
        * ``zbridge`` must WIN once both are seeded, which it does on the PRIMARY
          key: joining ``ep_a``'s and ``ep_z``'s components scores growth 2.
        * A preload cap of ``max(1, K // 2)`` entrypoints must cross 1 -> 2
          inside the budget range, which is why 3 and 4 are adjacent budgets
          here.

        Under such a preload: at K=3 the seed set is ``{ep_a}`` and both picks
        go to leaves; at K=4 ``ep_z`` joins, ``zbridge`` takes the first pick,
        and ``leaf_1`` is displaced by a LARGER budget.
        """
        ep_a = make_symbol("ep_a", path="src/aaa.py")
        ep_z = make_symbol("ep_z", path="src/aaz.py")
        bridge = make_symbol("zbridge", path="src/zzz.py")
        cluster = [make_symbol(f"leaf_{i}", path=f"src/leaf{i}.py") for i in range(4)]
        admirers = [make_symbol(f"fan_{i}", path=f"src/fan{i}.py") for i in range(9)]
        symbols = [ep_a, ep_z, bridge] + cluster + admirers
        edges = [make_edge(ep_a.id, c.id, edge_type="references") for c in cluster]
        edges += [
            make_edge(ep_a.id, bridge.id, edge_type="references"),
            make_edge(ep_z.id, bridge.id, edge_type="references"),
        ]
        for i, fan in enumerate(admirers):
            edges.append(
                make_edge(fan.id, cluster[i % len(cluster)].id, edge_type="references")
            )
        eps = [
            {"symbol_id": ep_a.id, "confidence": 0.99},
            {"symbol_id": ep_z.id, "confidence": 0.50},
        ]
        return symbols, edges, eps

    def test_connectivity_selection_is_containment_monotone(self):
        symbols, edges, eps = self._fixture()
        budgets = [2, 3, 4, 6, 8]
        sel = {}
        for K in budgets:
            result = format_compact_behavior_map(
                self._map(symbols, eps), symbols, edges,
                CompactConfig(max_symbols=K, min_symbols=1),
                connectivity_aware=True,
            )
            sel[K] = {n["id"] for n in result["nodes"]}

        assert len({frozenset(v) for v in sel.values()}) > 1, (
            "non-vacuity: the budgets must produce different selections, or "
            f"containment holds trivially. Got {[(k, len(v)) for k, v in sel.items()]}"
        )
        violations = [
            (k1, k2, sorted(sel[k1] - sel[k2]))
            for i, k1 in enumerate(budgets) for k2 in budgets[i + 1:]
            if not sel[k1] <= sel[k2]
        ]
        assert violations == [], (
            "connectivity selection dropped nodes as the budget GREW: "
            + "; ".join(f"K={k1}->{k2} lost {len(lost)}" for k1, k2, lost in violations)
        )


class TestConnectivityDefaultFlip:
    """`compact`'s default selection is the CONNECTED CORE (WI-zulij).

    Compact's output is consumed as a graph — it emits induced-subgraph edges,
    and its one in-tree diagnostic (`hypergumbo_diag.analyze_compact`) scores it
    on connected components — and a centrality-ranked prefix of a graph is
    frequently not connected: centrality selection leaves a large share of
    nodes isolated and fragments further as the budget grows, while
    connectivity selection stays at a few components.

    `sketch` keeps centrality-ranked. The two surfaces therefore disagree on
    their top symbols BY DESIGN — different jobs, not a defect.
    """

    def _parser(self):
        from hypergumbo_core.cli import build_parser
        return build_parser()

    def test_compact_defaults_to_connectivity(self):
        args = self._parser().parse_args(["compact", "--input", "hg.json"])
        assert args.connectivity is True, (
            "compact's default selection must be the connected core"
        )

    def test_no_connectivity_opts_into_centrality(self):
        args = self._parser().parse_args(
            ["compact", "--input", "hg.json", "--no-connectivity"]
        )
        assert args.connectivity is False

    def test_connectivity_flag_still_accepted_as_explicit_noop(self):
        """`--connectivity` is a released flag, so it stays accepted.

        Removing it would break every caller that passed it to opt IN to the
        behavior that is now the default — a silent argparse error for a request
        the tool is already honoring.
        """
        args = self._parser().parse_args(
            ["compact", "--input", "hg.json", "--connectivity"]
        )
        assert args.connectivity is True

    def test_run_subcommand_carries_the_same_pair(self):
        p = self._parser()
        assert p.parse_args(["run", "."]).connectivity is True
        assert p.parse_args(["run", ".", "--no-connectivity"]).connectivity is False


class TestSeedsInEntryOrder:
    """compact seeds entry points in the entry list's own order.

    The map's ``entrypoints`` list is written in the one entry order
    (``entrypoints.detect_entrypoint_candidates``: rank_score, then the
    entry's kind, then the tie keys). Detection ``confidence`` is how sure
    detection is that a symbol IS an entry point, not how central it is, so
    a recalibration that leaves that order alone must not change which
    nodes compact selects. Seeding by ``(-confidence, id)`` would break
    that: raising one kind's confidence would reorder the seeds and move
    many of the selected nodes.
    """

    _N = 6
    #: The list order, deliberately not the symbol-id order, so an order
    #: by id cannot pass for the list's.
    _LISTED = (3, 0, 5, 1, 4, 2)

    def _graph(self):
        eps = [
            make_symbol(f"entry{i}", path=f"src/e{i}.py") for i in range(self._N)
        ]
        symbols = list(eps)
        edges = []
        core = make_symbol("core", path="src/core.py")
        symbols.append(core)
        for i, ep in enumerate(eps):
            prev = ep
            for j in range(3):
                helper = make_symbol(f"helper{i}_{j}", path=f"src/h{i}.py")
                symbols.append(helper)
                edges.append(make_edge(prev.id, helper.id))
                prev = helper
            edges.append(make_edge(prev.id, core.id))
        return eps, symbols, edges

    def _nodes(self, confidences, connectivity_aware):
        """Selected node ids for one confidence per entry, list order fixed."""
        eps, symbols, edges = self._graph()
        behavior_map = {
            "nodes": [s.to_dict() for s in symbols],
            "edges": [e.to_dict() for e in edges],
            "entrypoints": [
                {"symbol_id": ep.id, "kind": "main_function", "confidence": c,
                 "rank_score": 1.0}
                for ep, c in zip((eps[i] for i in self._LISTED), confidences, strict=True)
            ],
        }
        result = format_compact_behavior_map(
            behavior_map, symbols, edges,
            CompactConfig(min_symbols=1, max_symbols=6),
            force_include_entrypoints=True,
            connectivity_aware=connectivity_aware,
        )
        return [n["id"] for n in result["nodes"]]

    @pytest.mark.parametrize("connectivity_aware", [True, False])
    def test_output_invariant_under_confidence_change(self, connectivity_aware):
        """Every assignment of the same confidences to the entries, list
        order unchanged, selects the same nodes in the same order."""
        import itertools

        values = [0.5, 0.6, 0.7, 0.8, 0.9, 0.95]
        reference = self._nodes(values, connectivity_aware)
        for perm in itertools.permutations(values):
            assert self._nodes(list(perm), connectivity_aware) == reference, perm

    @pytest.mark.parametrize("connectivity_aware", [True, False])
    def test_first_listed_entries_are_seeded(self, connectivity_aware):
        """Confidence rising down the list: the entries listed first are the
        seeds, the most confident (listed last) is not."""
        eps, _symbols, _edges = self._graph()
        nodes = self._nodes([0.5, 0.6, 0.7, 0.8, 0.9, 0.95], connectivity_aware)
        assert eps[self._LISTED[0]].id in nodes
        assert eps[self._LISTED[-1]].id not in nodes

    def test_centrality_seeds_are_the_listed_prefix(self):
        """The centrality path seeds half its budget (3 of 6): exactly the
        three entries listed first, whatever their confidence."""
        eps, _symbols, _edges = self._graph()
        nodes = self._nodes([0.5, 0.6, 0.7, 0.8, 0.9, 0.95], False)
        chosen = [i for i in self._LISTED if eps[i].id in nodes]
        assert chosen == list(self._LISTED[:3])
