# SPDX-License-Identifier: AGPL-3.0-or-later
"""GLSL shader analysis pass using tree-sitter-glsl.

This analyzer uses tree-sitter to parse OpenGL Shading Language files and extract:
- Shader functions (main and custom functions)
- Struct definitions
- Uniform variable declarations
- Input/output variable declarations (in/out)
- Function calls (an unresolved callee such as vec4 or texture is the
  ``make_unresolved_edge`` stand-in ``glsl:external:0-0:<name>:unresolved``
  at the ast_call_direct unresolved base, 0.50; a callee bound to the
  function its name means is the band's top, 0.85, ADR-0039). Which function
  that is: the calling file's own definition, a shader file being a program
  of its own; else the one other file that defines the name (marked
  ``name``); a name several files define and the caller's does not is
  unresolved (``hypergumbo_core.own_file_first``, ADR-0064). Names are
  looked up as written. NOT READ: ``#include``, so a function of an included
  file that another file also defines is unresolved, and a function the
  INCLUDING file defines for an included chunk to call is never found.

If tree-sitter-glsl is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Extract functions, structs, uniforms, in/out variables
2. Pass 2: Extract call edges; ``own_file_first`` says which function a name means

Identity (WI-tusad). GLSL overloads a function by parameter types
(``float f(float)`` / ``vec2 f(vec2)``), so a function records its parameters,
types and ``in``/``out`` qualifiers included, in ``meta["parameters"]``
(``hypergumbo_core.analyze.c_family.c_family_parameters``: tree-sitter-glsl
extends tree-sitter-c) and mints the ADR-0035 producer stable_id over them with
``overload_arity.declared_arity_stable_id`` (typed tier). Uniforms, inputs,
outputs, varyings and attributes take the same formula with no arity. Before,
none of them computed a stable_id and two overloads nulled each other on the
backstop floor key. Structs keep the table formula (stamped here). Since scheme v19 the
qualified name a function or a shader variable hashes, and a struct's name, is led by the
preprocessor branches open at it (``_glsl_hashed_name``, WI-sifar), so ``f``
under ``#ifdef FAST`` and under its ``#else`` no longer tie; an unguarded
declaration hashes its bare name as before, and a whole-file include guard is
not a branch.

A function's ``shape_id`` (spec §6, for ``repeat-finder``) is the skeleton
of its whole ``function_definition`` (return type, declarator, body), handed
to the base loop's shape step as ``FileAnalysis.add_symbol``'s
``shape_from``. A prototype (``float f(float x);``) is a ``declaration`` node, not a
definition, and is not emitted as a function, so no function symbol is
without a body to shape (WI-gifak, "no body, no shape").

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the GLSL-specific extraction
logic.

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate orchestration code
- Optional dependency keeps base install lightweight
- Uses tree-sitter-glsl package for grammar (grammar_module)
- GLSL-specific: shaders, uniforms, in/out are first-class
- Useful for graphics programming analysis
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    SymbolsAt,
    TreeSitterAnalyzer,
    find_child_by_type,
    iter_tree,
    make_declaration_stable_id,
    make_symbol_id,
    make_unresolved_edge,
    node_text,
    symbol_declared_by,
    symbols_at,
)
from hypergumbo_core.analyze.c_family import (
    c_family_parameter_list, c_family_parameters, c_family_scope_chain,
)
from hypergumbo_core import resolved_by
from hypergumbo_core.ir import Edge, Span, Symbol, make_pass_id
from hypergumbo_core.own_file_first import declaration_meant, record_declaration
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY, declared_arity, declared_arity_stable_id,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("glsl")

def _glsl_hashed_name(node: "tree_sitter.Node", source: bytes, name: str) -> str:
    """The qualified name a GLSL stable id hashes: ``name``, led by the
    preprocessor branches open at ``node`` (``#ifdef FAST/f``; GLSL has no
    other scope a declaration could tie in), joined by ``/`` as
    ``overload_arity.nested_qualified_name`` joins a chain."""
    return "/".join([*c_family_scope_chain(node, source, types=False, guards=True), name])


# GLSL file extensions
GLSL_EXTENSIONS = ["*.vert", "*.frag", "*.glsl", "*.geom", "*.tesc", "*.tese", "*.comp"]


def find_glsl_files(repo_root: Path) -> Iterator[Path]:
    """Yield all GLSL files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)


def _make_edge_id(src: str, dst: str, edge_type: str) -> str:
    """Generate deterministic edge ID."""
    content = f"{edge_type}:{src}:{dst}"
    return f"edge:sha256:{hashlib.sha256(content.encode()).hexdigest()[:16]}"


def _get_identifier(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract identifier from a node's children."""
    for child in node.children:
        if child.type == "identifier":
            return node_text(child, source)
    return None  # pragma: no cover


def _get_type_identifier(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Get type identifier from struct_specifier."""
    for child in node.children:
        if child.type == "type_identifier":
            return node_text(child, source)
    return None  # pragma: no cover


def _extract_glsl_signature(func_def: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract function signature from a GLSL function_definition node.

    Returns signature in format: (type param1, type param2) return_type
    GLSL is C-like with typed parameters.
    """
    # Find function declarator (contains name and params)
    func_decl = find_child_by_type(func_def, "function_declarator")
    if func_decl is None:  # pragma: no cover - always has declarator
        return None

    # Find parameter list
    params: list[str] = []
    param_list = find_child_by_type(func_decl, "parameter_list")
    if param_list:
        for child in param_list.children:
            if child.type == "parameter_declaration":
                param_text = node_text(child, source).strip()
                params.append(param_text)

    # Get return type (primitive_type or type_identifier before function_declarator)
    return_type: Optional[str] = None
    for child in func_def.children:
        if child.type in ("primitive_type", "type_identifier"):
            return_type = node_text(child, source)
            break

    params_str = ", ".join(params) if params else ""
    signature = f"({params_str})"
    if return_type and return_type != "void":
        signature += f" {return_type}"

    return signature


def _find_enclosing_function_glsl(
    node: "tree_sitter.Node",
    decl_index: SymbolsAt,
) -> Optional[Symbol]:
    """The function whose definition contains ``node``.

    Keyed by the definition's POSITION, not its name (INV-midag, WI-mapor).
    GLSL lets a file overload a function by parameter types, and the name
    lookup credited every overload's calls to the last one.
    """
    current = node.parent
    while current is not None:
        if current.type == "function_definition":
            sym = symbol_declared_by(current, decl_index)
            if sym is not None:
                return sym
        current = current.parent
    return None  # pragma: no cover - no enclosing function found


def _extract_glsl_symbols(
    tree: "tree_sitter.Tree",
    source: bytes,
    rel_path: str,
    run_id: str,
    analysis: FileAnalysis,
) -> None:
    """Extract symbols from GLSL AST tree (pass 1).

    Args:
        tree: Tree-sitter tree to process
        source: Source file bytes
        rel_path: Relative path to file
        run_id: The execution ID for provenance
        analysis: The file's analysis. Each symbol joins it through
            ``add_symbol`` (a same-line twin gets its ``@<column>``, ADR-0036
            Ruling 1; a function its shape), and a function is registered
            in its ``symbol_by_name`` for caller lookup.
    """
    for node in iter_tree(tree.root_node):
        if node.type == "function_definition":
            # Find function declarator to get the name
            func_name = None
            for child in node.children:
                if child.type == "function_declarator":
                    func_name = _get_identifier(child, source)
                    break

            if func_name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("glsl", rel_path, start_line, end_line, func_name, "function")
                param_list = c_family_parameter_list(node)
                meta = (
                    {PARAMETERS_KEY: c_family_parameters(param_list, source)}
                    if param_list is not None else None
                )

                sym = Symbol(
                    id=symbol_id,
                    stable_id=declared_arity_stable_id(
                        kind="function", lang="glsl", path=rel_path,
                        name=func_name, qualified_name=_glsl_hashed_name(node, source, func_name),
                        arity=declared_arity(meta),
                    ),
                    shape_id=None,
                    fingerprint=None,  # WI-vudul: central stamp_symbol_fingerprints owns this (was dead bare-hex)
                    kind="function",
                    name=func_name,
                    path=rel_path,
                    language="glsl",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    signature=_extract_glsl_signature(node, source),
                    meta=meta,
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "glsl"),
                    line_span=end_line - start_line + 1,
                )
                # tree-sitter-glsl's function_definition always holds its
                # compound_statement body: the shape covers it.
                analysis.add_symbol(sym, shape_from=node)
                analysis.symbol_by_name[func_name.lower()] = sym

        # Struct definitions
        elif node.type == "struct_specifier":
            struct_name = _get_type_identifier(node, source)
            if struct_name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("glsl", rel_path, start_line, end_line, struct_name, "struct")

                sym = Symbol(
                    id=symbol_id,
                    # The backstop's table formula, its name led by the
                    # preprocessor branches (WI-sifar): an unguarded struct
                    # gets the value the backstop would give it.
                    stable_id=make_declaration_stable_id(
                        "struct", "glsl", rel_path, _glsl_hashed_name(node, source, struct_name),
                    ),
                    shape_id=None,
                    fingerprint=None,  # WI-vudul: central stamp_symbol_fingerprints owns this (was dead bare-hex)
                    kind="struct",
                    name=struct_name,
                    path=rel_path,
                    language="glsl",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                )
                analysis.add_symbol(sym)

        # Variable declarations (uniform, in, out)
        elif node.type == "declaration":
            text = node_text(node, source).strip()
            var_name = _get_identifier(node, source)

            if var_name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                # Determine kind based on storage qualifier
                kind = "variable"
                if text.startswith("uniform"):
                    kind = "uniform"
                elif text.startswith("in "):
                    kind = "input"
                elif text.startswith("out "):
                    kind = "output"
                elif text.startswith("varying"):  # pragma: no cover - old GLSL syntax
                    kind = "varying"  # pragma: no cover - old GLSL syntax
                elif text.startswith("attribute"):  # pragma: no cover - old GLSL syntax
                    kind = "attribute"  # pragma: no cover - old GLSL syntax

                # Only create symbols for shader-specific declarations
                if kind in ("uniform", "input", "output", "varying", "attribute"):
                    symbol_id = make_symbol_id("glsl", rel_path, start_line, end_line, var_name, kind)

                    sym = Symbol(
                        id=symbol_id,
                        stable_id=declared_arity_stable_id(
                            kind=kind, lang="glsl", path=rel_path, name=var_name,
                            qualified_name=_glsl_hashed_name(node, source, var_name), arity=None,
                        ),
                        shape_id=None,
                        fingerprint=None,  # WI-vudul: central stamp_symbol_fingerprints owns this (was dead bare-hex)
                        kind=kind,
                        name=var_name,
                        path=rel_path,
                        language="glsl",
                        span=Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run_id,
                    )
                    analysis.add_symbol(sym)


def _extract_glsl_edges(
    tree: "tree_sitter.Tree",
    source: bytes,
    decl_index: SymbolsAt,
    edges: list[Edge],
    global_symbols: dict[str, Symbol],
    *,
    rel_path: str,
    run_id: str,
) -> None:
    """Extract call edges from GLSL AST tree (pass 2).

    The callee is the function the name means from this file
    (``own_file_first``, ADR-0064): a shader file is a program of its own, so
    its own definition is the one; a name several files define and this one
    does not is unresolved; a name one other file defines is bound and marked
    ``name``. No ``#include`` is read.

    Args:
        tree: Tree-sitter tree to process
        source: Source file bytes
        decl_index: The file's declarations by position, for caller lookup
        edges: List to append edges to
        global_symbols: The run's functions and structs, as ``register_symbol`` records them
        rel_path: This file's path, as its symbols carry it
    """
    for node in iter_tree(tree.root_node):
        if node.type == "call_expression":
            func_name = _get_identifier(node, source)
            caller = _find_enclosing_function_glsl(node, decl_index)
            if func_name and caller:
                start_line = node.start_point[0] + 1

                callee, _declared = declaration_meant(global_symbols, func_name, rel_path)
                # ADR-0039 ruling 6: a bound callee is an exact match, the top
                # of the ast_call_direct band; a builtin is an unresolved
                # target (ADR-0037) and derives the unresolved base.
                if callee is not None:
                    edge = Edge.create(
                        src=caller.id,
                        dst=callee.id,
                        edge_type="calls",
                        line=start_line,
                        resolution_score=1.0,
                        origin=PASS_ID,
                        evidence_type="ast_call_direct",
                        origin_run_id=run_id,
                        resolved_by=(
                            resolved_by.SAME_FILE if callee.path == rel_path
                            else resolved_by.NAME
                        ),
                    )
                else:
                    edge = make_unresolved_edge(
                        "glsl", caller.id, func_name, start_line, PASS_ID, run_id,
                    )
                edges.append(edge)


class GlslAnalyzer(TreeSitterAnalyzer):
    """GLSL language analyzer using tree-sitter-glsl."""

    lang = "glsl"
    file_patterns: ClassVar[list[str]] = GLSL_EXTENSIONS
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    grammar_module = "tree_sitter_glsl"
    create_file_symbols = False

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract functions, structs, uniforms, in/out from a GLSL file."""
        analysis = FileAnalysis()

        _extract_glsl_symbols(tree, source, rel_path, run.execution_id, analysis)

        return analysis

    def register_symbol(
        self, symbol: Symbol, global_symbols: dict[str, Symbol],
    ) -> None:
        """Record a function or struct under its name as written (GLSL is
        case-sensitive, and the two share one namespace), for
        ``own_file_first``'s question."""
        record_declaration(global_symbols, symbol.name, symbol)

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract call edges from a GLSL file."""
        edges: list[Edge] = []
        _extract_glsl_edges(
            tree, source, symbols_at(self.file_symbols(local_symbols)), edges,
            global_symbols, rel_path=rel_path, run_id=run.execution_id)
        return edges


_analyzer = GlslAnalyzer()


def is_glsl_tree_sitter_available() -> bool:
    """Check if tree-sitter with GLSL grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("glsl")
def analyze_glsl_files(repo_root: Path) -> AnalysisResult:
    """Analyze GLSL files in the repository."""
    return _analyzer.analyze(repo_root)
