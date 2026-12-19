# SPDX-License-Identifier: AGPL-3.0-or-later
"""CUDA analysis pass using tree-sitter-cuda.

This analyzer uses tree-sitter to parse CUDA files and extract:
- Kernel functions (__global__)
- Device functions (__device__)
- Host/device functions (__host__ __device__)
- Regular host functions
- Kernel launches (<<<grid, block>>>)
- CUDA API calls: a callee no file of the run defines (``cudaMalloc``,
  ``sqrtf``) is the ``make_unresolved_edge`` stand-in
  ``cuda:external:0-0:<name>:unresolved``
- Which function a called name means (``hypergumbo_core.own_file_first``,
  ADR-0064): the calling file's own definition; else the one other file that
  defines the name (marked ``name``); a name several files define and the
  caller's does not is the unresolved stand-in too. A call through a
  receiver (``pool.alloc(n)``) names a member of the receiver's type, which
  is not read: the file it is written in gives no preference, so the one
  holder of the name in the run is bound (``name``) and several are not.
  Names are looked up as written. NOT READ: ``#include``, internal linkage
  (``static``, an unnamed namespace), the receiver's type, the number of
  arguments, and the qualifier of a member's name.

If tree-sitter-cuda is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Parse all files, extract all function symbols
2. Pass 2: Detect kernel launches and create edges

A definition's name is read at any declarator depth by the C-family walk
shared with c.py / cpp.py (``hypergumbo_core.analyze.c_family``): a function
returning a pointer (``float **f()``), a member, qualified (``A::run``),
operator or destructor leaf, and an explicit specialisation (named by its
template) each get a symbol. Reading only a ``function_declarator`` directly
under the definition would give all of them none and drop every call in them
(history: WI-fohuh). A call's caller is the enclosing definition found
by POSITION (INV-midag), not by name. A call inside a definition with no
honest name (``PFX(f)(args)``, a macro tree-sitter cannot expand; a macro
CALL read as a definition, whose "parameter list" holds a literal:
``SMALL_INDEX(.., 2, 2, -2);``, WI-nokuh) is drawn
from the nearest enclosing definition that has a symbol, else the file
anchor, and carries ``meta["src_stands_in_for"] = "unnamed_definition"``
(WI-tikop). A call in no definition at all is not emitted.

Each definition records its parameters, types included, in
``meta["parameters"]`` (``c_family_parameters``) and mints the ADR-0035
producer stable_id over them with ``overload_arity.declared_arity_stable_id``,
its qualified name carrying the enclosing namespaces and classes and, since
scheme v19, the preprocessor branches open at the definition
(``c_family_scope_chain(guards=True)``, WI-sifar: ``__global__ void k()``
under ``#ifdef FAST`` and under its ``#else`` tied until then; a whole-file
include guard is not a branch), and its decorators slot carrying a member's
cv- and ref-qualifiers (``c_family_function_qualifiers``; since v20,
WI-pohom-turot: ``g() const`` and ``g()`` tied until then). Without that
stable_id only the backstop floor key (kind, path, name) would remain,
which the overloads ``f(int)`` / ``f(float)`` share, so both would go null
(history: WI-tusad).

Each definition's ``shape_id`` (spec §6, for ``repeat-finder``) is the
skeleton of its whole ``function_definition``: return type, declarator and
body together, handed to the base loop's shape step through
``FileAnalysis.add_symbol(shape_from=...)``. A definition with no body
(``S() = default;``, ``void f() = delete;``) has no shape: its tree holds
only the signature, and a shape of that would put every such member of one
signature in one cluster (WI-gifak, "no body, no shape").

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the CUDA-specific
extraction logic.

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate orchestration code
- Optional dependency keeps base install lightweight
- Uses tree-sitter-cuda package for grammar
- Two-pass allows cross-file kernel launch resolution
- CUDA-specific: kernels, device functions, launches are first-class

Symbol Kind Fold (WI-vibaz / ADR-0027)
---------------------------------------
Per the canonical fold, every CUDA function is emitted as
``Symbol(kind="function")`` regardless of its CUDA attributes. The
GPU/CPU execution space is carried instead on
``meta["cuda_execution_space"]`` (one of ``global`` / ``device`` /
``host_device`` / ``host``, or absent for a plain host function).
``__global__`` kernels additionally carry ``meta["is_kernel"] = True``,
a legacy flag kept for external consumers; nothing under packages/*/src
reads it. Kernel launches are ``calls`` edges marked with
``meta["mechanism"] = "kernel_launch"``, decided from the ``<<<...>>>``
launch syntax at the call site rather than from this flag.

No ``runs_with_type`` fact. The C++ analyzer marks a ``method`` C++ runs by
itself (a destructor, an operator, a conversion function) with
``meta["runs_with_type"]`` for the dead-code hop from a constructed type to
the members it ``contains``. This analyzer emits every definition as a
``function``, a member's name unqualified in its class body (``~V``,
``operator+``) and as written out of it (``V::~V``), and emits no class or
struct symbol, so there is no method to hold the fact and no owner type for
the hop to start from: a CUDA destructor or operator member stays a dead-code
candidate when nothing calls it by name. A conversion function
(``operator bool() const``) has no ``function_declarator`` and gets no
symbol.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core import resolved_by
from hypergumbo_core.axis_meta_keys import write_meta_key
from hypergumbo_core.ir import Edge, Span, Symbol, make_pass_id
from hypergumbo_core.own_file_first import declaration_meant, record_declaration
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY, declared_arity, declared_arity_stable_id,
)
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    file_anchor_symbol,
    find_child_by_type,
    iter_tree,
    make_symbol_id,
    make_unresolved_edge,
    node_text,
    symbols_at,
)
from hypergumbo_core.analyze.c_family import (
    c_family_declarator, c_family_function_qualifiers, c_family_has_c_linkage,
    c_family_is_macro_argument_list,
    c_family_parameter_list, c_family_parameters, c_family_scope_chain,
)
from hypergumbo_core.analyze.edge_source import anchor_in_definitions, mark_stand_in
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("cuda")


def find_cuda_files(repo_root: Path) -> Iterator[Path]:
    """Yield all CUDA files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)


def _make_edge_id(src: str, dst: str, edge_type: str) -> str:
    """Generate deterministic edge ID."""
    content = f"{edge_type}:{src}:{dst}"
    return f"edge:sha256:{hashlib.sha256(content.encode()).hexdigest()[:16]}"


#: The name leaves a CUDA (C++) definition's declarator chain can end in, other
#: than ``template_function`` (read up to its ``<``).
_NAME_LEAVES = frozenset({
    "identifier", "field_identifier", "qualified_identifier",
    "operator_name", "destructor_name",
})


def _cuda_after_return_type(leaf: "tree_sitter.Node") -> "tree_sitter.Node":
    """The name a qualified leaf holds after a return type parse recovery
    glued on, else ``leaf`` (WI-saliz, decision C7).

    Before an unexpandable macro (pytorch's ``C10_HOST_DEVICE inline
    std::tuple<const T*, size_t> coef_B()``) the macro is read as the type,
    and the return type joins the declarator as a qualifier closed by a
    MISSING ``::``: the function was named ``std::tuple<const T*, size_t>
    coef_B``. A real qualifier (``K::run``) has no missing ``::``. The name is
    what follows the last one; the return type is no part of it."""
    if leaf.type != "qualified_identifier":
        return leaf
    missing = [n for n in iter_tree(leaf) if n.type == "::" and n.is_missing]
    holder = missing[-1].parent if missing else None
    name = holder.child_by_field_name("name") if holder is not None else None
    return name if name is not None else leaf


def _get_function_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The name a ``function_definition`` defines, at any declarator depth.

    The shared C-family walk (``c_family_declarator``, WI-fohuh): ``float *f()``
    and ``float **f()`` put the ``function_declarator`` under one or two
    ``pointer_declarator`` s, so a reader that looks for it only as a DIRECT
    child gives every pointer-returning function no symbol. The leaf decides the name:
    a plain, member (``field_identifier``) or qualified (``A::run``) identifier,
    an operator or destructor as written, and an explicit specialisation by its
    template's name. A macro-call-shaped declarator (``PFX(x)(args)``) and a
    definition with no function declarator name nothing; nor does a macro
    CALL that parse recovery reads as a definition, whose "parameter list"
    holds a literal (``SMALL_INDEX(scalar_t, index_t, unsigned int, 2, 2,
    -2);`` in a function body, ``C10_LAUNCH_BOUNDS_2(nt, 4)`` before a
    kernel; ``c_family_is_macro_argument_list``, WI-nokuh).
    """
    shape = c_family_declarator(node)
    leaf = shape.name
    if shape.function_declarator is None or leaf is None:
        return None
    if c_family_is_macro_argument_list(c_family_parameter_list(node)):
        return None
    leaf = _cuda_after_return_type(leaf)
    if leaf.type in _NAME_LEAVES:
        return node_text(leaf, source)
    if leaf.type == "template_function":
        return node_text(leaf, source).split("<", 1)[0].strip()
    return None  # pragma: no cover - no other name leaf in tree-sitter-cuda


def _extract_cuda_signature(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract function signature from a CUDA function definition.

    CUDA uses C/C++ syntax: return_type function_name(type1 param1, type2 param2)
    Returns signature like "(int x, float* data) int"; a pointer return carries
    one ``*`` per level (``float **f()`` -> ``float**``), and a function returning
    a function pointer renders no return type rather than a false one.
    """
    params: list[str] = []
    return_type: Optional[str] = None
    shape = c_family_declarator(node)

    # The function's own declarator, at any depth, holds its parameters.
    declarator = shape.function_declarator
    if declarator:
        for child in declarator.children:
            if child.type == "parameter_list":
                for param_child in child.children:
                    if param_child.type == "parameter_declaration":
                        param_text = node_text(param_child, source).strip()
                        if param_text:
                            params.append(param_text)

    sig = "(" + ", ".join(params) + ")"
    if shape.returns_function:
        return sig

    # Find return type (primitive_type, type_identifier, etc.)
    for child in node.children:
        if child.type in ("primitive_type", "type_identifier", "sized_type_specifier"):
            return_type = node_text(child, source).strip() + "*" * shape.pointer_depth
            break

    if return_type and return_type != "void":
        sig += f" {return_type}"
    return sig


def _get_cuda_attributes(node: "tree_sitter.Node") -> tuple[bool, bool, bool]:
    """Check for __global__, __device__, __host__ attributes.

    Returns:
        Tuple of (is_global, is_device, is_host)
    """
    is_global = False
    is_device = False
    is_host = False

    for child in node.children:
        if child.type == "__global__":
            is_global = True
        elif child.type == "__device__":
            is_device = True
        elif child.type == "__host__":
            is_host = True

    return is_global, is_device, is_host


def _determine_function_kind(
    is_global: bool, is_device: bool, is_host: bool,
) -> tuple[str, str | None]:
    """Determine the function kind based on CUDA attributes.

    Returns a (canonical_kind, cuda_execution_space) pair per the ADR-0027
    fold: every CUDA function is canonically a Python-style ``function``
    symbol; the GPU/CPU execution space lives on
    ``Symbol.meta["cuda_execution_space"]``. Bare kinds such as ``kernel`` /
    ``device_function`` / ``host_device_function`` are not in the canonical
    ``SYMBOL_KINDS`` registry. The CUDA rules in ``language-conventions.yaml``
    match ``^function$`` plus ``meta_match: {cuda_execution_space: ...}``, so
    they depend on this pair (history: WI-vibaz).
    """
    if is_global:
        return "function", "global"
    elif is_device and is_host:
        return "function", "host_device"
    elif is_device:
        return "function", "device"
    elif is_host:
        return "function", "host"  # pragma: no cover - __host__ alone is rare
    else:
        return "function", None  # No CUDA attributes = regular function


def _extract_cuda_symbols(
    root_node: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    analysis: FileAnalysis,
    symbol_registry: dict[str, Symbol],
) -> None:
    """Extract symbols from CUDA AST tree (pass 1).

    Uses iterative traversal to avoid RecursionError on deeply nested code.

    Args:
        root_node: Root tree-sitter node to process
        source: Source file bytes
        rel_path: Relative path to file
        analysis: The file's analysis; each symbol joins it through
            ``add_symbol`` (its same-line twin gets its column, its body
            its shape)
        symbol_registry: Registry mapping function names to Symbol objects
    """
    for node in iter_tree(root_node):
        if node.type == "function_definition":
            func_name = _get_function_name(node, source)
            if func_name:
                is_global, is_device, is_host = _get_cuda_attributes(node)
                # Canonical fold — every CUDA function is kind="function";
                # GPU/CPU execution space lives on meta["cuda_execution_space"]
                # (history: WI-vibaz). The id's kind slot is that kind too: a
                # space there (`:global`, ...) fails id-format:F3's round-trip
                # check, and path, span and name already make one
                # definition's id unique (history: WI-lusoh).
                kind, exec_space = _determine_function_kind(is_global, is_device, is_host)
                symbol_id = make_symbol_id(
                    "cuda",
                    rel_path,
                    node.start_point[0] + 1,
                    node.end_point[0] + 1,
                    func_name,
                    kind,
                )

                # Extract signature
                signature = _extract_cuda_signature(node, source)

                meta: dict[str, Any] = {}
                if exec_space is not None:
                    meta["cuda_execution_space"] = exec_space
                    if is_global:
                        # Preserve the legacy `is_kernel` flag for external
                        # consumers; no in-tree code reads it (launch edges
                        # are detected from the call-site syntax instead).
                        meta["is_kernel"] = True
                # The parameters (with their types) are the arity fact's
                # home and the identity input that tells overloads apart:
                # without them f(int) / f(float) would share the floor key
                # and null each other (history: WI-tusad).
                param_list = c_family_parameter_list(node)
                if param_list is not None:
                    meta[PARAMETERS_KEY] = c_family_parameters(param_list, source)
                qualified = "::".join([*c_family_scope_chain(node, source, guards=True), func_name])

                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                sym = Symbol(
                    id=symbol_id,
                    stable_id=declared_arity_stable_id(
                        kind=kind, lang="cuda", path=rel_path, name=func_name,
                        qualified_name=qualified, arity=declared_arity(meta),
                        # A member's ``const`` / ``&&`` make it another
                        # function (WI-pohom-turot).
                        decorators=",".join(c_family_function_qualifiers(node, source)),
                    ),
                    shape_id=None,
                    fingerprint=None,  # WI-vudul: central stamp_symbol_fingerprints owns this (was dead bare-hex)
                    kind=kind,
                    name=func_name,
                    path=rel_path,
                    language="cuda",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    signature=signature,
                    meta=meta or None,
                    # ``extern "C"``: callable from outside the program, so
                    # public API; any other definition is left unobserved.
                    is_exported=True if c_family_has_c_linkage(node, source) else None,
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "cuda"),
                    line_span=end_line - start_line + 1,
                )
                # The shape covers the body; a defaulted or deleted member
                # has none, so it gets no shape (WI-gifak).
                has_body = node.child_by_field_name("body") is not None
                analysis.add_symbol(sym, shape_from=node if has_body else None)
                symbol_registry[func_name.lower()] = sym


#: The declaration a CUDA call is drawn from.
_DEFINITIONS = frozenset({"function_definition"})


def _extract_cuda_edges(
    root_node: "tree_sitter.Node",
    source: bytes,
    edges: list[Edge],
    file_symbols: list[Symbol],
    global_symbols: dict[str, Symbol],
    *,
    rel_path: str,
    run_id: str,
    file_anchor: Symbol,
) -> None:
    """Extract edges from CUDA AST tree (pass 2).

    The callee is the function the name means from this file
    (``own_file_first``, ADR-0064): the file's own definition; a name several
    files define and this one does not is the unresolved stand-in; a name one
    other file defines is bound and marked ``name``. No ``#include`` is read.
    The caller is the enclosing ``function_definition``'s symbol, found by its
    POSITION in ``file_symbols`` (INV-midag): a name-keyed lookup would draw
    every call in one of two same-named definitions (an ``#ifdef`` pair, a
    method name in two structs) from the other. A call inside a definition with
    no symbol -- one named by a macro tree-sitter cannot expand -- is drawn from
    the nearest enclosing definition that has one, else the file anchor, and
    says so (``anchor_in_definitions`` / ``mark_stand_in``, WI-tikop). A call in
    no definition at all is not emitted.

    Args:
        root_node: Root tree-sitter node to process
        source: Source file bytes
        edges: List to append edges to
        file_symbols: Every symbol of this file (``file_symbols()``)
        global_symbols: The run's functions, as ``register_symbol`` records them
        rel_path: This file's path, as its symbols carry it
        run_id: The run's execution id
        file_anchor: The file's anchor symbol (``file_anchor_symbol``)
    """
    index = symbols_at(file_symbols)
    for node in iter_tree(root_node):
        if node.type == "call_expression":
            # Check for kernel launch syntax <<<...>>> (parsed as kernel_call_syntax)
            is_kernel_launch = any(child.type == "kernel_call_syntax" for child in node.children)

            # The name being called: a bare name, or the member a receiver
            # is asked for (``pool.alloc(n)``).
            func_node = find_child_by_type(node, "identifier")
            through_receiver = False
            if not func_node:
                field_expr = find_child_by_type(node, "field_expression")
                if field_expr:
                    func_node = find_child_by_type(field_expr, "field_identifier")
                    through_receiver = func_node is not None

            caller, stands_in = anchor_in_definitions(
                node, index, _DEFINITIONS, top_level=None, fallback=file_anchor,
            )
            edges_before = len(edges)
            if func_node and caller:
                called_name = node_text(func_node, source)
                # ADR-0023 fold: a CUDA kernel launch IS a call; the launch
                # mechanism lives in meta['mechanism']='kernel_launch' (set on
                # the is_kernel_launch branch below) rather than the edge_type.
                # Spelled as a literal so the call-anchor gate enumerates this
                # module (test_call_anchor_gate_common::_CALLS).
                start_line = node.start_point[0] + 1

                # A member is its receiver's type's, not the file's: the
                # file gives no preference, and the one holder of the name
                # is found among every function of the run.
                callee, _declared = declaration_meant(
                    global_symbols, called_name, None if through_receiver else rel_path,
                )
                # ADR-0039 ruling 6: a bound callee is an exact match, the top
                # of the pathway band; an external target derives the
                # unresolved base (ADR-0037).
                launch_meta = {
                    "framework_dispatch": "cuda_kernel_launch",
                    "mechanism": "kernel_launch",
                } if is_kernel_launch else None
                if callee is not None:
                    edge = Edge.create(
                        src=caller.id,
                        dst=callee.id,
                        edge_type="calls",
                        line=start_line,
                        resolution_score=1.0,
                        origin=PASS_ID,
                        evidence_type="ast_call_direct",
                        meta=launch_meta,
                        origin_run_id=run_id,
                        resolved_by=(
                            resolved_by.SAME_FILE
                            if callee.path == rel_path and not through_receiver
                            else resolved_by.NAME
                        ),
                    )
                else:
                    # A function no file here defines (the CUDA API, libc), or
                    # one several files define and this one does not:
                    # the fleet's stand-in, not a hand-built four-slot string.
                    edge = make_unresolved_edge(
                        "cuda", caller.id, called_name, start_line, PASS_ID, run_id,
                    )
                    if launch_meta is not None:
                        if edge.meta is None:  # pragma: no cover - make_unresolved_edge always sets callee_name
                            edge.meta = {}
                        for key, value in launch_meta.items():
                            write_meta_key(edge.meta, key, value)
                edges.append(edge)
                if stands_in:
                    mark_stand_in(edges, edges_before, caller.id)


class CudaAnalyzer(TreeSitterAnalyzer):
    """CUDA language analyzer using tree-sitter-cuda."""

    lang = "cuda"
    file_patterns: ClassVar[list[str]] = ["*.cu", "*.cuh"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    grammar_module = "tree_sitter_cuda"
    create_file_symbols = False

    def register_symbol(
        self,
        symbol: Symbol,
        global_symbols: dict[str, Symbol],
    ) -> None:
        """Record a function under its name as written (CUDA C++ is
        case-sensitive), for ``own_file_first``'s question."""
        record_declaration(global_symbols, symbol.name, symbol)

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract symbols from a CUDA file."""
        analysis = FileAnalysis()
        symbol_registry: dict[str, Symbol] = {}
        # ``add_symbol`` gives a second same-name declaration on one line its
        # ``@<column>`` (ADR-0036 Ruling 1) before the edge pass reads an id.
        _extract_cuda_symbols(tree.root_node, source, rel_path, analysis, symbol_registry)
        # Store symbols by lowercase name for local lookups in pass 2
        for sym in analysis.symbols:
            analysis.symbol_by_name[sym.name.lower()] = sym
        return analysis

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract call and kernel launch edges from a CUDA file."""
        edges: list[Edge] = []
        _extract_cuda_edges(
            tree.root_node, source, edges, self.file_symbols(local_symbols),
            global_symbols, rel_path=rel_path, run_id=run.execution_id,
            file_anchor=file_anchor_symbol("cuda", rel_path, PASS_ID, run.execution_id),
        )
        return edges


_analyzer = CudaAnalyzer()


def is_cuda_tree_sitter_available() -> bool:
    """Check if tree-sitter with CUDA grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("cuda")
def analyze_cuda_files(repo_root: Path) -> AnalysisResult:
    """Analyze CUDA files in the repository.

    Returns an AnalysisResult with symbols, edges, and provenance.
    If tree-sitter-cuda is not available, returns a skipped result.
    """
    return _analyzer.analyze(repo_root)
