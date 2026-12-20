# SPDX-License-Identifier: AGPL-3.0-or-later
"""SPARQL query analyzer using tree-sitter.

SPARQL is a query language for RDF (Resource Description Framework) databases,
commonly used in semantic web and knowledge graph applications.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Extract PREFIX and BASE declarations and query definitions
2. Pass 2: Create vocabulary usage edges linking queries to prefixes

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the SPARQL-specific extraction
logic.

Symbols Extracted
-----------------
- **Prefixes**: Namespace prefix declarations (PREFIX foaf: <...>)
- **Base**: BASE IRI declarations (BASE <...>), one ``base`` symbol named
  ``BASE`` per declaration, carrying the IRI in ``meta["iri"]``; no edges
  point at it
- **Queries**: Query definitions, named by their form (SELECT, CONSTRUCT, ASK,
  DESCRIBE); a query has no name of its own

Edges Extracted
---------------
- **references**: Links from queries to the prefix declarations they use
  (meta ref_construct ``rdf_vocabulary``)

Why This Design
---------------
- SPARQL queries reference RDF vocabularies via prefixes
- Understanding which vocabularies are used helps map data models
- Query types indicate the intent (read, transform, check)
- Prefix IRIs point to external ontologies/schemas
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from hypergumbo_core.ir import Edge, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    iter_tree,
    make_doc_symbol_ids,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.base import node_own_text as _get_node_text

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver


PASS_ID = make_pass_id("sparql")


def find_sparql_files(repo_root: Path) -> list[Path]:
    """Find all SPARQL files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    return sorted(_analyzer._find_source_files(repo_root))


def is_sparql_tree_sitter_available() -> bool:
    """Check if tree-sitter-sparql is available."""
    return _analyzer._check_grammar_available()



# Well-known SPARQL vocabulary prefixes
KNOWN_VOCABULARIES = frozenset({
    "rdf", "rdfs", "owl", "xsd", "skos", "dc", "dcterms", "foaf",
    "schema", "void", "dcat", "prov", "geo", "time", "org",
    "sh", "shacl",  # SHACL
    "fhir",  # Healthcare
    "wd", "wdt", "wikibase",  # Wikidata
})


def _extract_prefix(
    node: "tree_sitter.Node", rel_path: str,
) -> tuple[Symbol | None, str, str]:
    """Extract a PREFIX declaration.

    Returns (symbol_or_none, prefix_name, iri).
    """
    prefix_name = ""
    iri = ""

    for child in node.children:
        if child.type == "namespace":
            for ns_child in child.children:
                if ns_child.type == "pn_prefix":
                    prefix_name = _get_node_text(ns_child)
                    break
        elif child.type == "iri_reference":
            iri = _get_node_text(child).strip("<>")

    if not prefix_name:
        return None, "", ""  # pragma: no cover

    span = Span(
        start_line=node.start_point[0] + 1,
        start_col=node.start_point[1],
        end_line=node.end_point[0] + 1,
        end_col=node.end_point[1],
    )

    # INV-dulah: node.id and canonical stable_id minted together from one arg
    # set (make_doc_symbol_ids) so they can never drift. node.id GAINS the
    # start_line here (was line-less), disambiguating same-name siblings.
    symbol_id, stable_id = make_doc_symbol_ids(
        "sparql", rel_path, "prefix", prefix_name, span.start_line, span.end_line,
    )

    is_standard = prefix_name.lower() in KNOWN_VOCABULARIES

    symbol = Symbol(
        id=symbol_id,
        stable_id=stable_id,
        name=prefix_name,
        kind="prefix",
        language="sparql",
        path=str(rel_path),
        span=span,
        origin=PASS_ID,
        signature=f"PREFIX {prefix_name}: <{iri[:50]}{'...' if len(iri) > 50 else ''}>",
        meta={"iri": iri, "is_standard_vocabulary": is_standard},
    )
    return symbol, prefix_name, iri


def _extract_base(
    node: "tree_sitter.Node", rel_path: str,
) -> Symbol | None:
    """Extract a BASE declaration."""
    iri = ""

    for child in node.children:
        if child.type == "iri_reference":
            iri = _get_node_text(child).strip("<>")
            break

    if not iri:
        return None  # pragma: no cover

    span = Span(
        start_line=node.start_point[0] + 1,
        start_col=node.start_point[1],
        end_line=node.end_point[0] + 1,
        end_col=node.end_point[1],
    )

    # INV-dulah: node.id and canonical stable_id minted together from one arg
    # set (make_doc_symbol_ids) so they can never drift. node.id GAINS the
    # start_line here (was line-less), disambiguating same-name siblings.
    symbol_id, stable_id = make_doc_symbol_ids(
        "sparql", rel_path, "base", "BASE", span.start_line, span.end_line,
    )

    return Symbol(
        id=symbol_id,
        stable_id=stable_id,
        name="BASE",
        kind="base",
        language="sparql",
        path=str(rel_path),
        span=span,
        origin=PASS_ID,
        signature=f"BASE <{iri[:50]}{'...' if len(iri) > 50 else ''}>",
        meta={"iri": iri},
    )


def _extract_select_variables(node: "tree_sitter.Node") -> list[str]:
    """Extract variable names from a SELECT clause."""
    variables: list[str] = []

    def find_vars(n: "tree_sitter.Node") -> None:
        if n.type == "select_clause":
            for child in n.children:
                if child.type == "var":
                    var_text = _get_node_text(child)
                    if var_text.startswith("?") or var_text.startswith("$"):
                        variables.append(var_text)
                elif child.type == "*":
                    variables.append("*")
        else:
            for child in n.children:
                find_vars(child)

    find_vars(node)
    return variables


def _count_triple_patterns(node: "tree_sitter.Node") -> int:
    """Count the number of triple patterns in a query."""
    count = 0

    def count_triples(n: "tree_sitter.Node") -> None:
        nonlocal count
        if n.type == "triples_same_subject":
            count += 1
        for child in n.children:
            count_triples(child)

    count_triples(node)
    return count


def _find_used_prefixes(node: "tree_sitter.Node") -> set[str]:
    """Find all prefixes used in a query."""
    prefixes: set[str] = set()

    def find_prefixes(n: "tree_sitter.Node") -> None:
        if n.type == "prefixed_name":
            for child in n.children:
                if child.type == "namespace":
                    for ns_child in child.children:
                        if ns_child.type == "pn_prefix":
                            prefixes.add(_get_node_text(ns_child))
                            break
        for child in n.children:
            find_prefixes(child)

    find_prefixes(node)
    return prefixes


def _extract_query(node: "tree_sitter.Node", rel_path: str) -> Symbol:
    """Extract a query definition, named by its form (``SELECT``, ``CONSTRUCT``,
    ``ASK``, ``DESCRIBE``).

    A SPARQL query has no name. It was named by its ordinal in the file
    (``query_2``), which put a position into its name and stable_id: deleting
    an earlier query renamed the later ones and moved their ids (INV-punig's
    sweep; scheme v9 hashes no ordinal). Two queries of one form in a file are
    now a same-scope tie, which the per-file split pass orders (ADR-0035 §1).
    """
    query_type = node.type.replace("_query", "").upper()
    query_name = query_type

    # Extract variables from SELECT clause
    variables: list[str] = []
    if query_type == "SELECT":
        variables = _extract_select_variables(node)

    span = Span(
        start_line=node.start_point[0] + 1,
        start_col=node.start_point[1],
        end_line=node.end_point[0] + 1,
        end_col=node.end_point[1],
    )

    # INV-dulah: node.id and canonical stable_id minted together from one arg
    # set (make_doc_symbol_ids) so they can never drift. node.id carries the
    # start_line, so two queries of one form keep distinct node ids.
    symbol_id, stable_id = make_doc_symbol_ids(
        "sparql", rel_path, "query", query_name, span.start_line, span.end_line,
    )

    # Build signature
    if variables:
        sig = f"{query_type} {', '.join(variables[:5])}"
        if len(variables) > 5:
            sig += f" (+{len(variables) - 5} more)"
    else:
        sig = query_type

    # Count triple patterns
    pattern_count = _count_triple_patterns(node)

    symbol = Symbol(
        id=symbol_id,
        stable_id=stable_id,
        name=query_name,
        kind="query",
        language="sparql",
        path=str(rel_path),
        span=span,
        origin=PASS_ID,
        signature=sig,
        meta={
            "query_type": query_type,
            "variables": variables,
            "pattern_count": pattern_count,
        },
    )
    return symbol


class SPARQLAnalyzer(TreeSitterAnalyzer):
    """Analyzer for SPARQL files using TreeSitterAnalyzer base class."""

    lang = "sparql"
    file_patterns: ClassVar[list[str]] = ["*.sparql", "*.rq"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    language_pack_name = "sparql"

    def get_import_aliases(
        self, tree: "tree_sitter.Tree", source: bytes,
    ) -> dict[str, str]:
        """Extract PREFIX declarations as import aliases.

        The base class calls this separately from extract_symbols_from_file
        to pass aliases to Pass 2. We extract prefix name -> IRI mappings
        so edge extraction can match used prefixes.
        """
        aliases: dict[str, str] = {}
        for node in iter_tree(tree.root_node):
            if node.type == "prefix_declaration":
                prefix_name = ""
                iri = ""
                for child in node.children:
                    if child.type == "namespace":
                        for ns_child in child.children:
                            if ns_child.type == "pn_prefix":
                                prefix_name = _get_node_text(ns_child)
                                break
                    elif child.type == "iri_reference":
                        iri = _get_node_text(child).strip("<>")
                if prefix_name:
                    aliases[prefix_name] = iri
        return aliases

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract prefix and query symbols from a SPARQL file."""
        analysis = FileAnalysis()

        for node in iter_tree(tree.root_node):
            if node.type == "prefix_declaration":
                sym, prefix_name, iri = _extract_prefix(node, rel_path)
                if sym:
                    analysis.add_symbol(sym)
                    # Index the prefix Symbol by name so Pass-2 edge extraction
                    # can point vocabulary ``references`` edges at its actual node id.
                    # (INV-dulah: node.id now carries a start_line, so the edge
                    # dst must be the prefix node's own id — re-minting a
                    # line-less stand-in would no longer resolve to it.)
                    analysis.symbol_by_name[prefix_name] = sym
                    # Store prefix info for edge extraction in Pass 2
                    if prefix_name:
                        analysis.import_aliases[prefix_name] = iri
            elif node.type == "base_declaration":
                sym = _extract_base(node, rel_path)
                if sym:
                    analysis.add_symbol(sym)
            elif node.type in ("select_query", "construct_query", "ask_query", "describe_query"):
                sym = _extract_query(node, rel_path)
                analysis.add_symbol(sym)
                # Keyed by node id: queries of one form share a name, and Pass 2
                # finds each by its form and line among these values.
                analysis.symbol_by_name[sym.id] = sym

        return analysis

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract vocabulary usage edges from a SPARQL file."""
        edges: list[Edge] = []

        # Map prefix label -> its declared prefix Symbol, so a vocabulary
        # ``references`` edge can point at the prefix NODE's own id. (INV-dulah: node.id now
        # carries a start_line; using prefix_sym.id directly keeps the edge dst
        # equal to the node id by construction, with no re-derivation.)
        prefix_syms = {
            sym.name: sym
            for sym in local_symbols.values()
            if sym.kind == "prefix"
        }

        for node in iter_tree(tree.root_node):
            if node.type in ("select_query", "construct_query", "ask_query", "describe_query"):
                query_type = node.type.replace("_query", "").upper()
                # Find the matching query symbol by scanning local_symbols
                query_sym = None
                for sym in local_symbols.values():
                    if sym.kind == "query" and sym.meta.get("query_type") == query_type:
                        if sym.span is not None and sym.span.start_line == node.start_point[0] + 1:
                            query_sym = sym
                            break

                if not query_sym:
                    continue  # pragma: no cover

                # Create edges for vocabulary usage
                used_prefixes = _find_used_prefixes(node)
                for prefix in used_prefixes:
                    if prefix in import_aliases:
                        prefix_sym = prefix_syms.get(prefix)
                        if prefix_sym is None:
                            continue  # pragma: no cover
                        edge = Edge.create(
                            src=query_sym.id,
                            dst=prefix_sym.id,
                            edge_type="references",
                            line=node.start_point[0] + 1,
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            evidence_type="static",
                            evidence_lang="sparql",
                            meta={"ref_construct": "rdf_vocabulary"},
                        )
                        edges.append(edge)

        return edges


_analyzer = SPARQLAnalyzer()


@register_analyzer("sparql", language_state="no_taxonomy_spec")  # WI-futin
def analyze_sparql(repo_root: Path) -> AnalysisResult:
    """Analyze SPARQL files in a repository.

    Args:
        repo_root: Path to the repository root

    Returns:
        AnalysisResult containing extracted symbols and edges
    """
    return _analyzer.analyze(repo_root)
