# SPDX-License-Identifier: AGPL-3.0-or-later
"""Prisma schema analyzer using tree-sitter.

This module provides static analysis for Prisma schema files (.prisma), extracting
models, enums, datasource/generator blocks and relationships for database schema
visualization. A model's fields are counted (``field_count``), not emitted as
symbols.

Prisma is an ORM for Node.js and TypeScript that uses a declarative schema file
to define database models and their relationships.

Implementation approach:
- Uses TreeSitterAnalyzer base class for two-pass orchestration
- Uses tree-sitter-language-pack for Prisma grammar
- Extracts models, enums, datasources, and generators
- Detects field relationships (@relation) for inter-model edges
- Reads a field's type only to find a ``@relation`` target

Key constructs extracted:
- model_block: Database models (tables)
- enum_block: Enumerations
- key_value_block: Datasource and generator configs
- model_field with @relation: Foreign key relationships

Symbol kinds: a model is ``kind="class"`` with ``meta["is_model"]``, an enum is
``kind="enum"``, and a datasource or generator is ``kind="block"`` with the
construct kept in ``meta["block_type"]``. Every stable id hashes the
Symbol's kind; until stable-id scheme v19 a model hashed the role word
``model`` and a block its ``datasource`` / ``generator`` keyword (WI-lilab).
Since v21 a block also hashes its block type, as the namespace of its name
(``datasource.client`` in the qualified-name slot of the hash; the Symbol's
``qualified_name`` is not set): a ``datasource client`` and a ``generator
client`` in one schema hashed alike in v19 and v20 and were numbered only by
the occurrence split, in source order (WI-lorit).
Each ``@relation`` field yields a
``references`` edge from its model to the target model. The source model is
the ``model_block`` containing the field, found by POSITION
(``symbol_declared_by``; WI-jusah, the WI-kosar family); the target is looked
up by name in THIS schema first, then the repo-wide registry: a hit is
confidence 1.0, a miss goes to an ``edge_target.external_target`` stand-in at
0.6 (it was ``prisma:unresolved:<Target>``, no id, WI-tatop). Before,
both were repo-wide name lookups, which keep one symbol per name, so two
apps' schemas each declaring ``model User`` crossed their relations.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.ir import Edge, NodeId, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    SymbolsAt,
    TreeSitterAnalyzer,
    make_symbol_id,
    symbol_declared_by,
    symbols_at,
)
from hypergumbo_core.analyze.edge_target import external_target
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.base import node_own_text as _get_node_text

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("prisma")


def find_prisma_files(root: Path) -> Iterator[Path]:
    """Find all Prisma schema files in the given directory.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(root)



def _get_identifier(node: "tree_sitter.Node") -> Optional[str]:
    """Get the identifier name from a node's children."""
    for child in node.children:
        if child.type == "identifier":
            return _get_node_text(child)
    return None  # pragma: no cover


def _get_relation_target(node: "tree_sitter.Node") -> Optional[str]:
    """Extract relation target model from @relation attribute.

    Looks for patterns like:
    - @relation(fields: [authorId], references: [id])
    - The target model is inferred from the field type
    """
    for child in node.children:
        if child.type == "field_type":
            type_text = _get_node_text(child).strip()
            type_text = type_text.rstrip("[]?")
            if type_text and type_text[0].isupper() and type_text not in {
                "String", "Int", "Float", "Boolean", "DateTime", "Json",
                "Bytes", "BigInt", "Decimal"
            }:
                return type_text
    return None  # pragma: no cover


class PrismaAnalyzer(TreeSitterAnalyzer):
    """Analyzer for Prisma schema files using TreeSitterAnalyzer base class."""

    lang = "prisma"
    file_patterns: ClassVar[list[str]] = ["*.prisma"]
    language_pack_name = "prisma"

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract model, enum, and config symbols from a Prisma file."""
        analysis = FileAnalysis()
        rel_parts = Path(rel_path).parts
        repo_root = file_path
        for _ in rel_parts:
            repo_root = repo_root.parent

        # WI-bokab (v7): file-identity anchor for this file's symbols. ``rel_path``
        # is the repo-relative path threaded into ``extract_symbols_from_file``.
        # Folded into compute_stable_id's containing slot so same-(kind, name)
        # models/enums/configs in different files hash distinctly. Reuses the base
        # helper, which returns make_file_stable_id(self.lang, normalize_path(rel_path)).
        file_stable_id = self._file_anchor(rel_path)

        self._extract_symbols_recursive(
            tree.root_node, file_path, repo_root, rel_path, run, analysis,
            file_stable_id,
        )
        return analysis

    def _extract_symbols_recursive(
        self, node: "tree_sitter.Node", path: Path, repo_root: Path,
        rel_path: str, run: "AnalysisRun", analysis: FileAnalysis,
        file_stable_id: str,
    ) -> None:
        """Extract symbols from a syntax tree node recursively."""
        if node.type == "model_block":
            name = _get_identifier(node)
            if name:
                field_count = sum(1 for c in node.children if c.type == "model_field")
                sym = Symbol(
                    id=make_symbol_id("prisma", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, name, "class"),
                    stable_id=self.compute_stable_id(
                        node, kind="class", name=name,
                        file_stable_id=file_stable_id,
                    ),
                    name=name,
                    kind="class",
                    language="prisma",
                    path=rel_path,
                    span=Span(
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta={"field_count": field_count, "is_model": True},
                )
                analysis.symbols.append(sym)
                analysis.node_for_symbol[sym.id] = node
                analysis.symbol_by_name[name] = sym

        elif node.type == "enum_block":
            name = _get_identifier(node)
            if name:
                identifiers = [c for c in node.children if c.type == "identifier"]
                variant_count = len(identifiers) - 1  # Subtract 1 for the enum name
                sym = Symbol(
                    id=make_symbol_id("prisma", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, name, "enum"),
                    stable_id=self.compute_stable_id(
                        node, kind="enum", name=name,
                        file_stable_id=file_stable_id,
                    ),
                    name=name,
                    kind="enum",
                    language="prisma",
                    path=rel_path,
                    span=Span(
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta={"variant_count": variant_count},
                )
                analysis.symbols.append(sym)
                analysis.node_for_symbol[sym.id] = node
                analysis.symbol_by_name[name] = sym

        elif node.type == "key_value_block":
            block_type = None
            for child in node.children:
                if child.type in ("datasource", "generator"):
                    block_type = child.type
                    break

            if block_type:
                name = _get_identifier(node)
                if name:
                    # Wave 6 PR 4 DEPRECATE-NO-FOLD per audit-findings 0006:
                    # the kind="config" specialisation is redundant — the real
                    # construct (``datasource`` / ``generator``) lives in
                    # ``meta["block_type"]``. Emit ``kind="block"`` (canonical
                    # AXIS_LANGUAGE_CONSTRUCT) instead. The node id's kind slot
                    # (ADR-0036 Ruling 2) and the stable id (WI-lilab) both
                    # carry the Symbol's kind. The block type is the
                    # namespace the name is declared in (a ``datasource
                    # client`` and a ``generator client`` coexist), so it
                    # leads the hashed qualified name (WI-lorit);
                    # Symbol.qualified_name stays unset.
                    sym = Symbol(
                        id=make_symbol_id("prisma", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, name, "block"),
                        stable_id=self.compute_stable_id(
                            node, kind="block", name=name,
                            qualified_name=f"{block_type}.{name}",
                            file_stable_id=file_stable_id,
                        ),
                        name=name,
                        kind="block",
                        language="prisma",
                        path=rel_path,
                        span=Span(
                            start_line=node.start_point[0] + 1,
                            end_line=node.end_point[0] + 1,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        meta={"block_type": block_type},
                    )
                    analysis.symbols.append(sym)
                    analysis.node_for_symbol[sym.id] = node

        # Recursively process children
        for child in node.children:
            self._extract_symbols_recursive(
                child, path, repo_root, rel_path, run, analysis,
                file_stable_id,
            )

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract relationship edges from a Prisma file."""
        edges: list[Edge] = []
        rel_parts = Path(rel_path).parts
        repo_root = file_path
        for _ in rel_parts:
            repo_root = repo_root.parent

        # Target lookup: this schema's models over the repo-wide registry's.
        targets = {**global_symbols, **local_symbols}
        self._extract_edges_recursive(
            tree.root_node, file_path, repo_root, targets, run, edges,
            symbols_at(self.file_symbols(local_symbols)),
        )
        return edges

    def _extract_edges_recursive(
        self, node: "tree_sitter.Node", path: Path, repo_root: Path,
        targets: dict[str, Symbol], run: "AnalysisRun", edges: list[Edge],
        decl_index: SymbolsAt,
    ) -> None:
        """Extract relationship edges from a syntax tree node recursively.

        A model block's own symbol comes from ``decl_index`` by POSITION, never
        by its name (WI-jusah).
        """
        if node.type == "model_block":
            model_sym = symbol_declared_by(node, decl_index)
            if model_sym is not None:
                for child in node.children:
                    if child.type == "model_field":
                        self._process_field_relation(
                            child, model_sym.id, path, repo_root,
                            targets, run, edges,
                        )

        # Recursively process children
        for child in node.children:
            self._extract_edges_recursive(
                child, path, repo_root, targets, run, edges, decl_index,
            )

    def _process_field_relation(
        self, field_node: "tree_sitter.Node", source_model_id: NodeId,
        path: Path, repo_root: Path,
        targets: dict[str, Symbol], run: "AnalysisRun", edges: list[Edge],
    ) -> None:
        """Process a model field for potential relations.

        ``targets`` is this schema's models overlaid on the repo-wide table.
        """
        has_relation = False
        for child in field_node.children:
            if child.type == "model_single_attribute":
                attr_text = _get_node_text(child)
                if "@relation" in attr_text:
                    has_relation = True
                    break

        if has_relation:
            target_model = _get_relation_target(field_node)
            if target_model:
                target_sym = targets.get(target_model)
                target_id: Optional[str] = target_sym.id if target_sym else None
                confidence = 1.0 if target_id else 0.6
                if target_id is None:
                    target_id = external_target("prisma", target_model)[0]

                line = field_node.start_point[0] + 1
                edge = Edge.create(
                    src=source_model_id,
                    dst=target_id,
                    edge_type="references",
                    line=line,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="schema_relation",
                    confidence=confidence,
                    evidence_lang="prisma",
                )
                edges.append(edge)


_analyzer = PrismaAnalyzer()


def is_prisma_tree_sitter_available() -> bool:
    """Check if tree-sitter-language-pack with Prisma support is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("prisma", language_state="no_taxonomy_spec")  # WI-futin
def analyze_prisma(repo_root: Path) -> AnalysisResult:
    """Analyze Prisma schema files in a repository.

    Args:
        repo_root: Root directory of the repository to analyze

    Returns:
        AnalysisResult containing symbols, edges, and analysis metadata
    """
    return _analyzer.analyze(repo_root)
