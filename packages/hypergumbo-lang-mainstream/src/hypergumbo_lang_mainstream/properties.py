# SPDX-License-Identifier: AGPL-3.0-or-later
"""Java properties file analyzer using tree-sitter.

Java .properties files are key-value configuration files used extensively
in Java applications, Android development, and i18n/l10n bundles.

How It Works
------------
Uses the TreeSitterAnalyzer base class's two-pass orchestration; this
module implements only Pass 1:
1. Pass 1: Extract property key-value pairs with namespace categorization
2. Pass 2 runs the base default ``extract_edges_from_file`` and yields
   no edges (properties files have no cross-references)

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the properties-specific
extraction logic.

Symbols Extracted
-----------------
- **Properties**: Key-value configuration entries

Edges Extracted
---------------
- None (properties files are typically self-contained)

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate orchestration code
- .properties files are ubiquitous in Java ecosystem
- Configuration values reveal application behavior; a sensitive key's value
  is withheld by the shared ``hypergumbo_core.analyze.config_secrets`` rules
- Namespace prefixes indicate logical groupings
- i18n bundles contain user-facing strings
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from hypergumbo_core.ir import Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    iter_tree,
    make_doc_symbol_ids,
)
from hypergumbo_core.analyze.config_secrets import MASK, is_sensitive_key
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.base import node_own_text as _get_node_text

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun


PASS_ID = make_pass_id("properties")


def find_properties_files(repo_root: Path) -> list[Path]:
    """Find all properties files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    return sorted(_analyzer._find_source_files(repo_root))





# Common property prefixes and their meanings
KNOWN_PREFIXES = {
    "database": "database",
    "db": "database",
    "spring": "framework",
    "server": "server",
    "logging": "logging",
    "log": "logging",
    "app": "application",
    "application": "application",
    "mail": "mail",
    "smtp": "mail",
    "security": "security",
    "auth": "security",
    "cache": "cache",
    "redis": "cache",
    "jpa": "persistence",
    "hibernate": "persistence",
    "kafka": "messaging",
    "rabbitmq": "messaging",
    "aws": "cloud",
    "azure": "cloud",
    "gcp": "cloud",
}


def _extract_property_symbols(
    tree: "tree_sitter.Tree",
    rel_path: str,
) -> list[Symbol]:
    """Extract property symbols from a parsed properties file.

    Args:
        tree: Parsed tree-sitter tree
        rel_path: Path relative to repo root

    Returns:
        List of property Symbol objects.
    """
    symbols: list[Symbol] = []

    for node in iter_tree(tree.root_node):
        if node.type != "property":
            continue

        key = ""
        value = ""

        for child in node.children:
            if child.type == "key":
                key = _get_node_text(child)
            elif child.type == "value":
                value = _get_node_text(child)

        if not key:
            continue  # pragma: no cover

        span = Span(
            start_line=node.start_point[0] + 1,
            start_col=node.start_point[1],
            end_line=node.end_point[0] + 1,
            end_col=node.end_point[1],
        )

        # INV-dulah: both ids minted together by the shared factory, so node.id
        # carries the canonical ADR-0036 grammar instead of the local
        # "properties:{path}:{kind}:{name}" composite (four segments, kind in the
        # span slot — it did not parse). stable_id is byte-identical: the factory
        # calls make_doc_stable_id with exactly these arguments.
        symbol_id, stable_id = make_doc_symbol_ids(
            "properties", str(rel_path), "property", key,
            span.start_line, span.end_line,
        )

        # Extract prefix/namespace from key
        prefix = key.split(".")[0].lower() if "." in key else ""
        category = KNOWN_PREFIXES.get(prefix, "")

        # The key/mask rules are shared with the other config analyzers (INV-puvoh).
        is_sensitive = is_sensitive_key(key)

        # Truncate long values in signature
        sig_value = value[:30] + "..." if len(value) > 30 else value
        if is_sensitive and value:
            sig_value = MASK

        symbol = Symbol(
            id=symbol_id,
            stable_id=stable_id,
            name=key,
            kind="property",
            language="properties",
            path=str(rel_path),
            span=span,
            origin=PASS_ID,
            signature=f"{key}={sig_value}" if value else key,
            meta={
                "value": value if not is_sensitive else MASK,
                "prefix": prefix,
                "category": category,
                "is_sensitive": is_sensitive,
            },
        )
        symbols.append(symbol)

    return symbols


class PropertiesAnalyzer(TreeSitterAnalyzer):
    """Analyzer for Java properties files using tree-sitter-language-pack."""

    lang = "properties"
    file_patterns: ClassVar[list[str]] = ["*.properties"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    language_pack_name = "properties"

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract property key-value pairs from a properties file."""
        analysis = FileAnalysis()
        analysis.symbols.extend(_extract_property_symbols(tree, rel_path))
        return analysis


_analyzer = PropertiesAnalyzer()


def is_properties_tree_sitter_available() -> bool:
    """Check if tree-sitter-properties is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("properties", language_state="no_taxonomy_spec")  # WI-futin
def analyze_properties(repo_root: Path) -> AnalysisResult:
    """Analyze Java properties files in a repository.

    Args:
        repo_root: Path to the repository root

    Returns:
        AnalysisResult containing extracted symbols and edges
    """
    return _analyzer.analyze(repo_root)
