# SPDX-License-Identifier: AGPL-3.0-or-later
"""WGSL (WebGPU Shading Language) analysis pass using tree-sitter.

This analyzer uses tree-sitter to parse WebGPU Shading Language files and extract:
- Shader functions (entry points marked with @vertex, @fragment, @compute)
- Struct definitions
- Uniform/storage buffer bindings (kind ``uniform``/``storage``); any other
  global carrying @group/@binding is kind ``variable`` with group/binding in meta
- Function calls (a callee no file of the run defines, such as ``sqrt``, is
  the ``make_unresolved_edge`` stand-in ``wgsl:external:0-0:<name>:unresolved``)

If the wgsl grammar is not available, the analyzer warns and returns a
skipped result.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Extract functions, structs, uniforms, storage bindings
2. Pass 2: Extract call edges using NameResolver

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the WGSL-specific extraction
logic.

Identity (WI-tusad)
-------------------
An entry point keeps ``make_entry_stable_id`` (stage, name, file). Every other
function mints ``compute_stable_id`` (its ``parameter_list`` is a direct
child, so the parameter count is read from it), and a ``uniform`` / ``storage``
binding, any other binding (kind ``variable``) and a struct
``overload_arity.declared_arity_stable_id`` with no arity.
WGSL has no overloading, but generated shader sources are templates: whisper.cpp
defines ``store_scale`` under ``#ifdef INPLACE`` and again under ``#else``, and
``rotate`` in two ``#decl(...)`` blocks. tree-sitter recovers past the
directive lines and emits both. So the scope chain is the template branches
open at the declaration (``_template_scopes``): each definition holds its own
id, and deleting one branch moves no id in another.

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate orchestration code
- Optional dependency keeps base install lightweight
- Uses the ``wgsl`` grammar from tree-sitter-language-pack (via language_pack_name)
- WGSL-specific: shader entry points, bindings are first-class
- Useful for WebGPU graphics and compute analysis
- Complements GLSL analyzer for shader coverage
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    find_child_by_type,
    iter_tree,
    make_entry_stable_id,
    make_symbol_id,
    make_unresolved_edge,
    node_text,
)
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.ir import Edge, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import declared_arity_stable_id

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("wgsl")

# WGSL file extensions
WGSL_EXTENSIONS = ["*.wgsl"]


def find_wgsl_files(repo_root: Path) -> Iterator[Path]:
    """Yield all WGSL files in the repository.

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
        if child.type == "identifier" or child.type == "ident":
            return node_text(child, source)
    return None  # pragma: no cover


def _detect_entry_point(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Detect WGSL entry point attributes (@vertex, @fragment, @compute).

    Returns the entry point type (vertex, fragment, compute) or None if not an entry point.

    In the WGSL tree-sitter grammar, attributes are children of the function_declaration.
    """
    # Look for attribute children of the function
    for child in node.children:
        if child.type == "attribute":
            attr_text = node_text(child, source).strip()
            if "@vertex" in attr_text:
                return "vertex"
            if "@fragment" in attr_text:
                return "fragment"
            if "@compute" in attr_text:
                return "compute"
    return None


def _extract_wgsl_signature(func_decl: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract function signature from a WGSL function_declaration node.

    Returns signature in format: (x: type, y: type) -> ReturnType
    WGSL is Rust-like with typed parameters.
    """
    # Find parameter list
    params: list[str] = []
    param_list = find_child_by_type(func_decl, "parameter_list")

    if param_list:
        for child in param_list.children:
            if child.type == "parameter":
                # Extract param text (name: type)
                param_text = node_text(child, source).strip()
                # Remove attributes like @builtin(vertex_index)
                if "@" not in param_text:
                    params.append(param_text)
                else:  # pragma: no cover - attribute parameters
                    # Extract just name: type part after attributes
                    parts = param_text.split(")")
                    if len(parts) > 1:
                        params.append(parts[-1].strip())

    # Find return type from function_return_type_declaration
    return_type: Optional[str] = None
    return_decl = find_child_by_type(func_decl, "function_return_type_declaration")
    if return_decl:
        type_decl = find_child_by_type(return_decl, "type_declaration")
        if type_decl:
            return_type = node_text(type_decl, source)

    params_str = ", ".join(params) if params else ""
    signature = f"({params_str})"
    if return_type:
        signature += f" -> {return_type}"

    return signature


def _detect_binding(node: "tree_sitter.Node", source: bytes) -> Optional[dict]:
    """Detect WGSL binding attributes (@group/@binding).

    Returns a dict with group and binding numbers, or None if not a binding.

    In the WGSL tree-sitter grammar, attributes are children of the variable declaration.
    """
    import re

    binding_info: dict = {}

    # Check children for @group and @binding attributes
    for child in node.children:
        if child.type == "attribute":
            attr_text = node_text(child, source).strip()
            if "@group" in attr_text:
                # Extract number from @group(N)
                match = re.search(r"@group\s*\(\s*(\d+)\s*\)", attr_text)
                if match:
                    binding_info["group"] = int(match.group(1))
            if "@binding" in attr_text:
                match = re.search(r"@binding\s*\(\s*(\d+)\s*\)", attr_text)
                if match:
                    binding_info["binding"] = int(match.group(1))

    if binding_info:
        return binding_info
    return None  # pragma: no cover - no bindings found


#: Template directives (not WGSL: shader generators such as whisper.cpp's
#: ``ggml-webgpu`` preprocess them away) that open, switch and close a branch.
_TEMPLATE_OPEN = frozenset({"if", "ifdef", "ifndef", "decl"})
_TEMPLATE_ALTERNATIVE = frozenset({"else", "elif", "elifdef", "elifndef"})
_TEMPLATE_CLOSE = frozenset({"endif", "enddecl", "end"})


def _template_scopes(source: bytes) -> list[tuple[str, ...]]:
    """The template branches open at each line (0-based), outermost first.

    A branch is labelled by its opening directive (``#ifdef INPLACE``,
    ``#decl(ROTATE)``, ``#define(SHADER)``), an alternative by the opening
    directive plus its own (``#ifdef INPLACE #else``), so the label of one
    branch does not depend on any other. ``#define NAME value`` (a macro, no
    block) opens nothing; an unbalanced close or alternative is ignored.
    """
    scopes: list[tuple[str, ...]] = []
    stack: list[tuple[str, str]] = []
    for line in source.decode("utf-8", errors="replace").split("\n"):
        text = " ".join(line.split())
        if text.startswith("#"):
            body = text[1:].lstrip()
            word = body.split("(", 1)[0].split(" ", 1)[0]
            if word in _TEMPLATE_OPEN or (word == "define" and body.startswith("define(")):
                stack.append((text, ""))
            elif word in _TEMPLATE_ALTERNATIVE and stack:
                stack[-1] = (stack[-1][0], text)
            elif word in _TEMPLATE_CLOSE and stack:
                stack.pop()
        scopes.append(tuple(f"{opened} {alt}" if alt else opened for opened, alt in stack))
    return scopes


def _scoped_name(scopes: list[tuple[str, ...]], node: "tree_sitter.Node", name: str) -> str:
    """``name`` under the template branches open where ``node`` starts."""
    return "/".join([*scopes[node.start_point[0]], name])


def _find_enclosing_function_wgsl(
    node: "tree_sitter.Node",
    source: bytes,
    local_symbols: dict[str, Symbol],
) -> Optional[Symbol]:
    """Find the enclosing function Symbol by walking up parent nodes.

    Walks up the tree to find a function_declaration, extracts its name,
    and looks it up in the local_symbols dict (keyed by lowercase name).
    """
    current = node.parent
    while current is not None:
        if current.type == "function_declaration":
            for child in current.children:
                if child.type in ("identifier", "ident"):
                    func_name = node_text(child, source)
                    if func_name:
                        return local_symbols.get(func_name.lower())
        current = current.parent
    return None  # pragma: no cover - defensive


def _extract_wgsl_symbols(
    analyzer: TreeSitterAnalyzer,
    root: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    analysis: FileAnalysis,
) -> None:
    """Extract symbols from WGSL AST tree (pass 1).

    Args:
        analyzer: The analyzer, for ``compute_stable_id`` and the file anchor
        root: Root tree-sitter node to process
        source: Source file bytes
        rel_path: Relative path to file
        analysis: The file's ``FileAnalysis``. Every symbol goes through
            ``analysis.add_symbol`` (two same-name declarations on one line get
            two ids, ADR-0036 Ruling 1); ``symbol_by_name`` is keyed by lowercase
            name for caller lookup; body-bearing symbols (function, struct)
            register their node in ``node_for_symbol`` so the
            base-class auto-stamp loop (``TreeSitterAnalyzer.analyze``) computes
            ``shape_id`` (and any doc comment) for them — WGSL is a plain
            ``TreeSitterAnalyzer`` subclass and does not override ``analyze``, so
            populating this is all that is needed to stamp shape_id (WI-lutob).
    """
    scopes = _template_scopes(source)
    for node in iter_tree(root):
        # Function definitions (fn name(...) { ... })
        if node.type == "function_declaration":
            func_name = None
            # WGSL function structure: fn identifier ...
            for child in node.children:
                if child.type in ("identifier", "ident"):
                    func_name = node_text(child, source)
                    break

            if func_name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("wgsl", rel_path, start_line, end_line, func_name, "function")

                # Check for entry point attributes
                entry_type = _detect_entry_point(node, source)
                meta: Optional[dict[str, Any]] = None
                if entry_type:
                    meta = {"entry_point": entry_type}

                sym = Symbol(
                    id=symbol_id,
                    stable_id=(
                        make_entry_stable_id(entry_type, func_name, rel_path)
                        if entry_type else analyzer.compute_stable_id(
                            node, "function", name=func_name,
                            qualified_name=_scoped_name(scopes, node, func_name),
                            file_stable_id=analyzer._file_anchor(rel_path),
                        )
                    ),
                    shape_id=None,
                    fingerprint=None,  # stamped by the central post-pass (WI-lisog facet c)
                    kind="function",
                    name=func_name,
                    path=rel_path,
                    language="wgsl",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    meta=meta,
                    signature=_extract_wgsl_signature(node, source),
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "wgsl"),
                    line_span=end_line - start_line + 1,
                )
                analysis.add_symbol(sym)
                analysis.symbol_by_name[func_name.lower()] = sym
                # Register the defining node so the base auto-stamp loop
                # computes shape_id/docstring for this function (WI-lutob).
                analysis.node_for_symbol[sym.id] = node

        # Struct definitions (struct Name { ... })
        elif node.type == "struct_declaration":
            struct_name = _get_identifier(node, source)
            if struct_name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("wgsl", rel_path, start_line, end_line, struct_name, "struct")

                sym = Symbol(
                    id=symbol_id,
                    stable_id=declared_arity_stable_id(
                        kind="struct", lang="wgsl", path=rel_path, name=struct_name,
                        qualified_name=_scoped_name(scopes, node, struct_name),
                        arity=None,
                    ),
                    shape_id=None,
                    fingerprint=None,  # stamped by the central post-pass (WI-lisog facet c)
                    kind="struct",
                    name=struct_name,
                    path=rel_path,
                    language="wgsl",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                )
                analysis.add_symbol(sym)
                # Register the defining node so the base auto-stamp loop
                # computes shape_id for this struct (WI-lutob).
                analysis.node_for_symbol[sym.id] = node

        # Global variable declarations (var<...> name: Type)
        elif node.type == "global_variable_declaration":
            # Variable name is nested: global_variable_declaration > variable_declaration
            #   > variable_identifier_declaration > identifier
            var_name = None
            for child in node.children:
                if child.type == "variable_declaration":
                    for grandchild in child.children:
                        if grandchild.type == "variable_identifier_declaration":
                            var_name = _get_identifier(grandchild, source)
                            break
            if var_name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                # Check for binding attributes
                binding_info = _detect_binding(node, source)

                # Determine kind based on variable storage
                # Note: storage buffers may have access mode like var<storage, read_write>
                # so we check for patterns without the closing >
                text = node_text(node, source).strip()
                kind = "variable"
                if "var<uniform" in text:
                    kind = "uniform"
                elif "var<storage" in text:
                    kind = "storage"
                elif "var<private" in text:  # pragma: no cover - not extracted
                    kind = "private"  # pragma: no cover - not extracted
                elif "var<workgroup" in text:  # pragma: no cover - not extracted
                    kind = "workgroup"  # pragma: no cover - not extracted

                # Only create symbols for shader-specific declarations
                if kind in ("uniform", "storage") or binding_info:
                    symbol_id = make_symbol_id("wgsl", rel_path, start_line, end_line, var_name, kind)

                    meta_dict: Optional[dict] = None
                    if binding_info:
                        meta_dict = binding_info

                    sym = Symbol(
                        id=symbol_id,
                        stable_id=declared_arity_stable_id(
                            kind=kind, lang="wgsl", path=rel_path, name=var_name,
                            qualified_name=_scoped_name(scopes, node, var_name),
                            arity=None,
                        ),
                        shape_id=None,
                        fingerprint=None,  # stamped by the central post-pass (WI-lisog facet c)
                        kind=kind,
                        name=var_name,
                        path=rel_path,
                        language="wgsl",
                        span=Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        meta=meta_dict,
                    )
                    analysis.add_symbol(sym)


def _extract_wgsl_edges(
    tree: "tree_sitter.Tree",
    source: bytes,
    local_symbols: dict[str, Symbol],
    edges: list[Edge],
    resolver: "NameResolver",
    *,
    run_id: str,
) -> None:
    """Extract call edges from WGSL AST tree (pass 2).

    Args:
        tree: Tree-sitter tree to process
        source: Source file bytes
        local_symbols: Dict of local function symbols for caller lookup (keyed by lowercase name)
        edges: List to append edges to
        resolver: NameResolver for callee lookup
    """
    for node in iter_tree(tree.root_node):
        # Function calls (WGSL uses type_constructor_or_function_call_expression)
        if node.type == "type_constructor_or_function_call_expression":
            # Find containing function by walking up parents
            caller = _find_enclosing_function_wgsl(node, source, local_symbols)
            # Extract function name from type_declaration child
            func_name = None
            for child in node.children:
                if child.type == "type_declaration":
                    func_name = _get_identifier(child, source)
                    break
            if func_name and caller:
                start_line = node.start_point[0] + 1

                # Try to resolve the callee
                result = resolver.lookup(func_name.lower())
                # ADR-0039 ruling 6: a resolved callee's confidence is the
                # resolver's match quality interpolated in the ast_call_direct
                # band; a builtin is an unresolved target (ADR-0037) and
                # derives the unresolved base.
                if result.symbol is not None:
                    edge = Edge.create(
                        src=caller.id,
                        dst=result.symbol.id,
                        edge_type="calls",
                        line=start_line,
                        resolution_score=result.confidence,
                        origin=PASS_ID,
                        evidence_type="ast_call_direct",
                        origin_run_id=run_id,
                        resolved_by=result.resolved_by,
                    )
                else:
                    edge = make_unresolved_edge(
                        "wgsl", caller.id, func_name, start_line, PASS_ID, run_id,
                    )
                edges.append(edge)


class WgslAnalyzer(TreeSitterAnalyzer):
    """WGSL language analyzer using tree-sitter-wgsl via language pack."""

    lang = "wgsl"
    file_patterns: ClassVar[list[str]] = WGSL_EXTENSIONS
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    language_pack_name = "wgsl"
    create_file_symbols = False

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract functions, structs, uniforms, bindings from a WGSL file."""
        analysis = FileAnalysis()

        _extract_wgsl_symbols(
            self, tree.root_node, source, rel_path, analysis,
        )

        return analysis

    def register_symbol(
        self, symbol: Symbol, global_symbols: dict[str, Symbol],
    ) -> None:
        """Register symbol globally; functions indexed by lowercase name."""
        if symbol.kind == "function":
            global_symbols[symbol.name.lower()] = symbol
        else:
            global_symbols[symbol.name] = symbol

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract call edges from a WGSL file."""
        edges: list[Edge] = []
        _extract_wgsl_edges(tree, source, local_symbols, edges, resolver, run_id=run.execution_id)
        return edges


_analyzer = WgslAnalyzer()


def is_wgsl_tree_sitter_available() -> bool:
    """Check if tree-sitter with WGSL grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("wgsl")
def analyze_wgsl_files(repo_root: Path) -> AnalysisResult:
    """Analyze WGSL files in the repository.

    Uses two-pass analysis for cross-file call resolution.

    Args:
        repo_root: Path to the repository root

    Returns:
        AnalysisResult with symbols and edges
    """
    return _analyzer.analyze(repo_root)


# Convenience alias
analyze_wgsl = analyze_wgsl_files
