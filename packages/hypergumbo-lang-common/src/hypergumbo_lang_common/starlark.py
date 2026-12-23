# SPDX-License-Identifier: AGPL-3.0-or-later
"""Starlark (Bazel/Buck) analysis pass using tree-sitter.

Detects:
- Function definitions (def)
- Build targets (py_binary, cc_library, etc.)
- Load statements as imports
- Variable assignments (only names starting with an uppercase letter, e.g. constants)
- Dependency edges between targets
- Function call edges (resolved via NameResolver, with the ``load``-named file as the path hint)

A symbol inside a function (a nested ``def``, a target a macro declares)
hashes the enclosing functions' names (INV-fabih); top-level ones keep their
stable_ids.

Starlark is a Python-like language used for Bazel, Buck, and other build systems.
The tree-sitter-starlark parser handles BUILD, BUILD.bazel, BUCK, and .bzl files.

How It Works
------------
Uses TreeSitterAnalyzer base class for grammar checking and parser creation.
1. Parse all BUILD, BUILD.bazel, BUCK, and .bzl files
2. Extract function definitions and signatures
3. Extract build targets with rule types
4. Track load statements as import edges, one per loaded name, from the
   loading file's node (``make_file_id``). A ``load`` label is resolved after
   every file is read, like a ``deps`` label below: when it names a file of
   the run, the edge ends at the top-level function or variable of that name
   in it, or at that file's node when the name has no symbol (a rule bound
   with ``name = rule(...)``: lowercase assignments are not extracted). A
   label that names no file of the run (``@repo//...``) is an unresolved edge
   to ``starlark:<@repo//pkg:file.bzl | //pkg:file.bzl>:0-0:<name>:unresolved``
5. Track target dependencies as depends_on edges. A ``deps`` label is
   resolved after every file's targets are known (WI-pusan): ``:name``, a
   bare ``name`` and ``//pkg:name`` (``//pkg`` meaning ``//pkg:pkg``) reach
   the target declared in that package's file, and any other label (a
   ``@repo`` label, or a target no file here declares, such as one a macro
   makes) is an unresolved edge to
   ``starlark:<@repo//pkg | //pkg>:0-0:<name>:unresolved``.
   The label as written stays in ``meta["build_label"]``. It used to be pasted
   into the dst raw, which is no id; on grpc that gave 479 edges to one
   nameless ``<unknown>`` node.
6. Build a NameResolver over a ``HolderRegistry`` of every function by name
   and run a second pass that resolves calls into ``calls`` edges with the
   shared rule (ADR-0064). A name the file loads (``load(":f.bzl", "x")``,
   or ``y = "x"`` for an alias) is looked up under the loaded name with the
   file the label names as the path hint, which picks that file's
   definition (``resolved_by`` import) and is never overruled by the
   caller's own file; a label naming no file of the run hints at none. Any
   other name binds to its one definition (``name``), else to the one in
   the caller's own file (``same_file``). A name several files define with
   no such evidence is a tie the lookup refuses, and the call is the
   stand-in ``starlark:external:0-0:<name>:unresolved``
   (``edge_target.external_target``), at the ``ast_call`` unresolved base,
   as a callee no file here defines (a builtin such as ``print``, a native
   rule) is.

A function's ``shape_id`` (spec §6, for ``repeat-finder``; WI-gifak) is the
skeleton of its whole ``function_definition``: name, parameters and body. Pass
1 records the node per function id in the file's context
(``_FileContext.shape_from``) and runs the shared shape step
(``stamp_shape_ids``) over the file's symbols, since this ``analyze()``
replaces the base loop. The map is keyed by id without ``add_symbol``'s
same-line twin handling, which no ``def`` needs: a ``def`` is a compound
statement, so two never share a line. Targets and variables carry no shape:
``repeat-finder`` does not compare them.

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate orchestration code
- Uses tree-sitter-language-pack for Starlark grammar
- Starlark is essential for Bazel/Buck build systems
- Enables analysis of build configurations for understanding dependencies
"""
from __future__ import annotations

import posixpath
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.analyze.base import (
    skipping_failed_file,
    AnalysisResult,
    FileAnalysis,
    ShapeSource,
    TreeSitterAnalyzer,
    ancestor_labels,
    file_outcome,
    files_in_workers,
    find_child_by_type,
    iter_tree,
    make_file_id,
    make_symbol_id,
    node_text,
    populate_docstrings_from_tree,
    stamp_shape_ids,
)
from hypergumbo_core.analyze.edge_target import external_target
from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import new_execution_id
from hypergumbo_core.ir import (
    AnalysisRun, Edge, ExternalRef, NodeId, PASS_VERSION, Span, Symbol, format_legacy_dst,
    make_pass_id,
)
from hypergumbo_core.symbol_resolution import HolderRegistry, NameResolver
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import nested_qualified_name
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("starlark")

# Starlark file patterns
STARLARK_PATTERNS = ["BUILD", "BUILD.bazel", "BUCK", "*.bzl"]


def find_starlark_files(repo_root: Path) -> Iterator[Path]:
    """Find all Starlark files in the repository."""
    for pattern in STARLARK_PATTERNS:
        yield from find_files(repo_root, [pattern])


def _extract_string_content(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract string content from a string node."""
    content = find_child_by_type(node, "string_content")
    if content:
        return node_text(content, source)
    return None  # pragma: no cover - defensive


def _extract_function_signature(
    params_node: "tree_sitter.Node", source: bytes
) -> str:
    """Extract function signature from parameters node."""
    params = []
    for child in params_node.children:
        if child.type == "identifier":
            params.append(node_text(child, source))
        elif child.type == "default_parameter":
            name_node = find_child_by_type(child, "identifier")
            if name_node:
                params.append(f"{node_text(name_node, source)} = ...")
        elif child.type == "typed_default_parameter":  # pragma: no cover - defensive
            name_node = find_child_by_type(child, "identifier")
            if name_node:
                params.append(f"{node_text(name_node, source)} = ...")
        elif child.type == "list_splat_pattern":  # pragma: no cover - defensive
            params.append("*args")
        elif child.type == "dictionary_splat_pattern":  # pragma: no cover - defensive
            params.append("**kwargs")
    return f"({', '.join(params)})"


class _FileContext:
    """Context for processing a single file."""

    def __init__(
        self,
        source: bytes,
        rel_path: str,
        run_id: str,
        symbols: list[Symbol],
        edges: list[Edge],
        target_ids: dict[str, str],
        load_aliases: Optional[dict[str, tuple[str, str]]] = None,
        file_anchor: str = "",
        package_targets: Optional[dict[tuple[str, str], str]] = None,
        pending_deps: Optional[list[tuple[NodeId, str, int, str]]] = None,
        pending_loads: Optional[list[tuple[str, str, int, str]]] = None,
    ) -> None:
        self.source = source
        self.rel_path = rel_path
        self.run_id = run_id
        self.symbols = symbols
        # Function id -> its ``function_definition``: what its shape is
        # computed from (``stamp_shape_ids``).
        self.shape_from: dict[str, ShapeSource] = {}
        self.edges = edges
        self.target_ids = target_ids
        # Each name a ``load`` binds in this file -> (label, the name it
        # loads): the evidence a call to it is resolved with in pass 2.
        self.load_aliases: dict[str, tuple[str, str]] = (
            load_aliases if load_aliases is not None else {}
        )
        # WI-bokab (v7): file-identity anchor for this file's symbols. Folded into
        # compute_stable_id's containing slot (when the symbol carries no enclosing
        # scope) so same-(kind, name) symbols in different files hash distinctly.
        # ``rel_path`` is repo-relative (built via file_path.relative_to(repo_root)).
        self.file_anchor = file_anchor
        # WI-pusan: (package, target name) -> id across the run, and each
        # ``deps`` label as (src id, label, line, declaring file), resolved
        # once every file's targets are known.
        self.package_targets: dict[tuple[str, str], str] = (
            package_targets if package_targets is not None else {}
        )
        self.pending_deps: list[tuple[NodeId, str, int, str]] = (
            pending_deps if pending_deps is not None else []
        )
        # Each loaded name as (label, name, line, loading file), resolved once
        # every file's symbols are known.
        self.pending_loads: list[tuple[str, str, int, str]] = (
            pending_loads if pending_loads is not None else []
        )


def _make_symbol(analyzer: "TreeSitterAnalyzer", ctx: _FileContext,
                 node: "tree_sitter.Node", name: str, kind: str,
                 signature: Optional[str] = None, meta: Optional[dict[str, Any]] = None) -> Symbol:
    """Create a Symbol with consistent formatting."""
    start_line = node.start_point[0] + 1
    end_line = node.end_point[0] + 1
    sym_id = make_symbol_id("starlark", ctx.rel_path, start_line, end_line, name, kind)
    span = Span(
        start_line=start_line,
        start_col=node.start_point[1],
        end_line=end_line,
        end_col=node.end_point[1],
    )
    return Symbol(
        id=sym_id,
        name=name,
        kind=kind,
        language="starlark",
        path=ctx.rel_path,
        span=span,
        origin=PASS_ID,
        origin_run_id=ctx.run_id,
        stable_id=analyzer.compute_stable_id(
            node, kind=kind, name=name,
            # INV-fabih: the functions (macros) enclosing the symbol, "" at
            # top level: ``def inner`` (or a target) in two macros tied.
            qualified_name=nested_qualified_name(ancestor_labels(node, lambda n: (
                node_text(nm, ctx.source)
                if n.type == "function_definition"
                and (nm := find_child_by_type(n, "identifier")) is not None
                else None
            )), name),
            file_stable_id=ctx.file_anchor,  # WI-bokab (v7): cross-file disambiguation
        ),
        signature=signature,
        meta=meta,
    )


def _process_function(analyzer: "TreeSitterAnalyzer", ctx: _FileContext,
                      node: "tree_sitter.Node") -> None:
    """Process a function definition."""
    name_node = find_child_by_type(node, "identifier")
    if not name_node:
        return  # pragma: no cover

    name = node_text(name_node, ctx.source)
    params_node = find_child_by_type(node, "parameters")
    signature = (
        _extract_function_signature(params_node, ctx.source) if params_node else "()"
    )

    sym = _make_symbol(analyzer, ctx, node, name, "function", signature=signature)
    ctx.symbols.append(sym)
    ctx.shape_from[sym.id] = node


def _process_assignment(analyzer: "TreeSitterAnalyzer", ctx: _FileContext,
                        node: "tree_sitter.Node") -> None:
    """Process a variable assignment."""
    name_node = find_child_by_type(node, "identifier")
    if not name_node:
        return  # pragma: no cover

    name = node_text(name_node, ctx.source)

    # Skip lowercase names (likely local variables in functions)
    # Only capture uppercase constants at top level
    if not name.isupper() and not name[0].isupper():
        return  # pragma: no cover - filtering lowercase

    ctx.symbols.append(_make_symbol(analyzer, ctx, node, name, "variable"))


def _process_load(ctx: _FileContext, node: "tree_sitter.Node") -> None:
    """Process a load statement.

    Starlark load statements can have two forms:
    - Direct: load("file.bzl", "symbol")        -> imports symbol as-is
    - Aliased: load("file.bzl", alias = "symbol") -> imports symbol as alias

    Both forms record one pending import per loaded name, which
    ``_resolve_load_edges`` turns into an edge once every file is read, and
    bind the local name in ``ctx.load_aliases`` to (label, loaded name), the
    evidence pass 2 resolves a call to it with.
    """
    arg_list = find_child_by_type(node, "argument_list")
    if not arg_list:
        return  # pragma: no cover

    # First argument is the source file
    source_file = None
    loaded_symbols = []
    aliased_symbols: list[tuple[str, str]] = []  # (alias, original_name)

    for child in arg_list.children:
        if child.type == "string":
            content = _extract_string_content(child, ctx.source)
            if content:
                if source_file is None:
                    source_file = content
                else:
                    loaded_symbols.append(content)
        elif child.type == "keyword_argument":
            # Aliased import: alias = "original_name"
            alias_node = find_child_by_type(child, "identifier")
            value_node = find_child_by_type(child, "string")
            if alias_node and value_node:
                alias = node_text(alias_node, ctx.source)
                original_name = _extract_string_content(value_node, ctx.source)
                if alias and original_name:
                    aliased_symbols.append((alias, original_name))

    if source_file:
        line = node.start_point[0] + 1
        for alias, original_name in [(n, n) for n in loaded_symbols] + aliased_symbols:
            ctx.pending_loads.append((source_file, original_name, line, ctx.rel_path))
            ctx.load_aliases[alias] = (source_file, original_name)


def _process_target(analyzer: "TreeSitterAnalyzer", ctx: _FileContext,
                    node: "tree_sitter.Node", rule_type: str) -> None:
    """Process a build target invocation."""
    arg_list = find_child_by_type(node, "argument_list")
    if not arg_list:
        return  # pragma: no cover

    # Find 'name' keyword argument
    target_name = None
    deps_list: list[str] = []

    for child in arg_list.children:
        if child.type == "keyword_argument":
            key_node = find_child_by_type(child, "identifier")
            if not key_node:
                continue  # pragma: no cover - defensive

            key = node_text(key_node, ctx.source)

            if key == "name":
                # Get the value
                for value in child.children:
                    if value.type == "string":
                        target_name = _extract_string_content(value, ctx.source)
                        break
            elif key == "deps":
                # Get dependencies list
                for value in child.children:
                    if value.type == "list":
                        for item in value.children:
                            if item.type == "string":
                                dep = _extract_string_content(item, ctx.source)
                                if dep:
                                    deps_list.append(dep)

    if target_name:
        sym = _make_symbol(analyzer, ctx, node, target_name, "target",
                           meta={"rule_type": rule_type})
        ctx.target_ids[target_name] = sym.id
        ctx.package_targets[(posixpath.dirname(ctx.rel_path), target_name)] = sym.id
        ctx.symbols.append(sym)

        # Resolved after pass 1, when every package's targets are known.
        for dep in deps_list:
            ctx.pending_deps.append((sym.id, dep, node.start_point[0] + 1, ctx.rel_path))


def _parse_label(label: str, package: str) -> tuple[Optional[str], str, str]:
    """``(repo or None, package, target)`` for a Bazel label read in *package*.

    ``:name`` and a bare ``name`` are the current package; ``//pkg:name`` and
    ``//pkg`` (``//pkg:pkg``) name another; ``@repo//pkg:name``, ``@repo//pkg``
    and ``@repo`` (``@repo//:repo``) name an external repository.
    """
    repo: Optional[str] = None
    if label.startswith("@"):
        repo, sep, label = label[1:].partition("//")
        if not sep:
            return repo, "", repo
        label = "//" + label
    if label.startswith("//"):
        pkg, sep, name = label[2:].partition(":")
        return repo, pkg, name if sep else posixpath.basename(pkg)
    return repo, package, label[1:] if label.startswith(":") else label


def _load_target(
    label: str, rel_path: str, run_files: set[str],
) -> tuple[Optional[str], Optional[str], str, str]:
    """The run file a ``load`` label in ``rel_path`` names (None when it names
    none of the run's files), with the label's ``(repo, package, file name)``."""
    repo, pkg, file_name = _parse_label(label, posixpath.dirname(rel_path))
    # ``//dir/file.bzl``, the spelling without a colon, parses as a package.
    target = None if repo is not None else next(
        (p for p in (posixpath.join(pkg, file_name), pkg) if p in run_files),
        None,
    )
    return target, repo, pkg, file_name


def _resolve_load_edges(
    pending: list[tuple[str, str, int, str]],
    symbols: list[Symbol],
    run_files: set[str],
    run_id: str,
) -> list[Edge]:
    """One ``imports`` edge per loaded name, to what the ``load`` names.

    The label's file, when the run read it, gives the dst: its top-level
    function or variable of that name, else the file's own node. Any other
    label is an unresolved edge to the name in that label.
    """
    top_level: dict[tuple[str, str], str] = {}
    for sym in symbols:
        span = sym.span
        if sym.kind in ("function", "variable") and span is not None and span.start_col == 0:
            top_level.setdefault((sym.path, sym.name), sym.id)
    edges: list[Edge] = []
    for label, name, line, rel_path in pending:
        target, repo, pkg, file_name = _load_target(label, rel_path, run_files)
        ref: Optional[ExternalRef] = None
        if target is not None:
            dst = top_level.get((target, name)) or make_file_id("starlark", target)
        else:
            module = ("" if repo is None else f"@{repo}") + f"//{pkg}:{file_name}"
            dst, ref = external_target("starlark", name, module)
        edges.append(Edge.create(
            src=make_file_id("starlark", rel_path),
            dst=dst,
            edge_type="imports",
            evidence_type="ast_import",
            line=line,
            confidence=0.9,
            origin=PASS_ID,
            origin_run_id=run_id,
            is_resolved=target is not None,
            dst_ref=ref,
        ))
    return edges


def _resolve_dependency_edges(
    pending: list[tuple[NodeId, str, int, str]],
    package_targets: dict[tuple[str, str], str],
    run_id: str,
) -> list[Edge]:
    """One ``depends_on`` edge per ``deps`` label, to the target it names."""
    edges: list[Edge] = []
    for src_id, label, line, rel_path in pending:
        repo, pkg, name = _parse_label(label, posixpath.dirname(rel_path))
        if not name:
            continue  # `//pkg:` names no target
        target = None if repo is not None else package_targets.get((pkg, name))
        ref: Optional[ExternalRef] = None
        if target is not None:
            dst = target
        else:
            module = f"@{repo}//{pkg}" if repo is not None else f"//{pkg}"
            ref = ExternalRef(lang="starlark", module_path=module, name=name)
            dst = format_legacy_dst(ref)
        edges.append(Edge.create(
            src=src_id,
            dst=dst,
            edge_type="depends_on",
            evidence_type="build_dependency",
            line=line,
            confidence=0.9,
            origin=PASS_ID,
            origin_run_id=run_id,
            is_resolved=target is not None,
            dst_ref=ref,
            meta={"build_label": label},
        ))
    return edges


def _find_enclosing_function_starlark(
    node: "tree_sitter.Node",
    source: bytes,
    local_symbols: dict[str, Symbol],
) -> Optional[Symbol]:
    """Find the enclosing function Symbol by walking up parents."""
    current = node.parent
    while current is not None:
        if current.type == "function_definition":
            name_node = find_child_by_type(current, "identifier")
            if name_node:
                name = node_text(name_node, source)
                sym = local_symbols.get(name)
                if sym:
                    return sym
        current = current.parent
    return None  # pragma: no cover - defensive


def _get_call_target_name_starlark(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract the target name from a call expression."""
    func_node = find_child_by_type(node, "identifier")
    if func_node:
        return node_text(func_node, source)
    # Handle attribute access like module.function
    attr_node = find_child_by_type(node, "attribute")
    if attr_node:
        # Get the last identifier (the function name)
        last_ident = None
        for child in attr_node.children:
            if child.type == "identifier":
                last_ident = node_text(child, source)
        return last_ident
    return None  # pragma: no cover - defensive


def _extract_starlark_symbols(analyzer: "TreeSitterAnalyzer", ctx: _FileContext,
                               root_node: "tree_sitter.Node",
                               symbol_registry: dict[str, Symbol]) -> None:
    """Extract symbols from Starlark AST (pass 1)."""
    for node in iter_tree(root_node):
        if node.type == "function_definition":
            _process_function(analyzer, ctx, node)
            # Register function in symbol registry
            name_node = find_child_by_type(node, "identifier")
            if name_node:
                name = node_text(name_node, ctx.source)
                # Find the symbol we just added
                for sym in reversed(ctx.symbols):
                    if sym.name == name and sym.kind == "function":
                        symbol_registry[name] = sym
                        break
        elif node.type == "expression_statement":
            # Check for assignment or call (targets)
            for child in node.children:
                if child.type == "assignment":
                    _process_assignment(analyzer, ctx, child)
                elif child.type == "call":
                    # Only process load and target definitions in pass 1
                    func_node = find_child_by_type(child, "identifier")
                    if func_node:
                        func_name = node_text(func_node, ctx.source)
                        if func_name == "load":
                            _process_load(ctx, child)
                        else:
                            _process_target(analyzer, ctx, child, func_name)


def _extract_starlark_edges(ctx: _FileContext, root_node: "tree_sitter.Node",
                            local_symbols: dict[str, Symbol],
                            resolver: NameResolver,
                            run_files: set[str]) -> None:
    """Extract call edges from Starlark AST (pass 2).

    A call to a name the file loads is looked up under the loaded name, with
    the file the label names as the path hint: after
    ``load(":rules.bzl", cr = "custom_rule")``, ``cr()`` is ``custom_rule``
    of ``rules.bzl``. A label naming no file of the run (``@repo//...``) is
    passed as written, a hint no definition here matches. Every other call
    is looked up with the caller's own file (ADR-0064).
    """
    for node in iter_tree(root_node):
        if node.type == "call":
            # Check if this is a function call inside a function
            target_name = _get_call_target_name_starlark(node, ctx.source)
            if target_name and target_name != "load":
                caller = _find_enclosing_function_starlark(node, ctx.source, local_symbols)
                if caller:
                    path_hint: Optional[str] = None
                    original_name = target_name
                    if target_name in ctx.load_aliases:
                        label, original_name = ctx.load_aliases[target_name]
                        path_hint = _load_target(label, ctx.rel_path, run_files)[0] or label

                    lookup_result = resolver.lookup(
                        original_name, allow_suffix=False,
                        path_hint=path_hint, caller_path=ctx.rel_path,
                    )
                    # ADR-0039 ruling 6: resolver match quality interpolates in the
                    # pathway band; an external target derives the unresolved base
                    # (ADR-0037).
                    resolution_score: float | None = None
                    if lookup_result.found and lookup_result.symbol:
                        dst_id: str = lookup_result.symbol.id
                        resolution_score = lookup_result.confidence
                    else:
                        # External/builtin function or rule: a stand-in in
                        # the id grammar (it was the four-slot string
                        # ``starlark:external:<name>:function``, no id).
                        dst_id = external_target("starlark", target_name)[0]

                    ctx.edges.append(Edge.create(
                        src=caller.id,
                        dst=dst_id,
                        edge_type="calls",
                        evidence_type="ast_call",
                        line=node.start_point[0] + 1,
                        resolution_score=resolution_score,
                        is_resolved=resolution_score is not None,
                        origin=PASS_ID,
                        origin_run_id=ctx.run_id,
                        resolved_by=(
                            lookup_result.resolved_by
                            if resolution_score is not None else None
                        ),
                    ))


@dataclass
class _StarlarkFile:
    """A file Pass 1 read: what Pass 2 reads of it. The tree is dropped when
    the file leaves a forked worker (a tree-sitter ``Tree`` cannot be
    pickled); Pass 2 then parses the source again."""

    rel_path: str
    source: bytes
    load_aliases: dict[str, tuple[str, str]]
    tree: Optional["tree_sitter.Tree"] = None

    def __getstate__(self) -> dict[str, Any]:
        return {**self.__dict__, "tree": None}


class _RegistryWrites(dict[str, Symbol]):
    """The run's function registry as one file's Pass 1 sees it: it keeps
    each write, in order, so that the run's registry (a ``HolderRegistry``,
    whose holders follow the order of the writes) is written the same way
    where the file's symbols are added."""

    def __init__(self) -> None:
        super().__init__()
        self.writes: list[tuple[str, Symbol]] = []

    def __setitem__(self, name: str, symbol: Symbol) -> None:
        super().__setitem__(name, symbol)
        self.writes.append((name, symbol))


@dataclass
class _StarlarkRead:
    """What Pass 1 gives for one file: what it adds to the run's tables
    (those made before an error included), its registry writes in order,
    the file for Pass 2 (``None`` when it raised) and whether it raised."""

    symbols: list[Symbol] = field(default_factory=list)
    target_ids: dict[str, str] = field(default_factory=dict)
    package_targets: dict[tuple[str, str], str] = field(default_factory=dict)
    pending_deps: list[tuple[NodeId, str, int, str]] = field(default_factory=list)
    pending_loads: list[tuple[str, str, int, str]] = field(default_factory=list)
    registered: list[tuple[str, Symbol]] = field(default_factory=list)
    file: Optional[_StarlarkFile] = None
    failed: bool = False


class StarlarkAnalyzer(TreeSitterAnalyzer):
    """Analyzer for Starlark files using TreeSitterAnalyzer base class."""

    lang = "starlark"
    file_patterns: ClassVar[list[str]] = STARLARK_PATTERNS
    language_pack_name = "starlark"
    # Both passes of analyze() run per file in forked workers (files_in_workers).
    own_loop_in_workers: ClassVar[bool] = True

    def analyze(self, repo_root: Path, max_files: Optional[int] = None) -> AnalysisResult:
        """Override analyze for Starlark's custom two-pass with load aliases."""
        import time as _time
        import warnings

        start_time = _time.time()

        if not self._check_grammar_available():
            warnings.warn(
                f"{self.lang} analysis skipped: grammar not available. "
                f"Install the required tree-sitter grammar package.",
                UserWarning,
                stacklevel=2,
            )
            return AnalysisResult(
                skipped=True,
                skip_reason=f"{self.lang} tree-sitter grammar not available",
                skip_reason_code=DEPENDENCY_UNAVAILABLE,
            )

        parser = self._create_parser()

        symbols: list[Symbol] = []
        edges: list[Edge] = []
        files_analyzed = 0
        run_id = new_execution_id()
        # The run exists before the files are read, so a file whose reading
        # raises is recorded on it and the others are read.
        run = AnalysisRun(execution_id=run_id, pass_id=PASS_ID, version=PASS_VERSION)

        # Track targets by name for dependency resolution
        target_ids: dict[str, str] = {}
        package_targets: dict[tuple[str, str], str] = {}
        pending_deps: list[tuple[NodeId, str, int, str]] = []
        pending_loads: list[tuple[str, str, int, str]] = []

        # Every function of each name, so a name two files define is a tie
        # the lookup sees rather than the one read last (ADR-0064).
        global_symbol_registry: dict[str, Symbol] = HolderRegistry()

        # Pass 1: Extract symbols from all files. What a file adds to the
        # run's tables (symbols, targets, pending deps and loads, registry
        # writes) reads only the file, so forked workers may share the files
        # out (``files_in_workers``): a file fills tables of its own, returned
        # in a ``_StarlarkRead``, and they are added here in file order.
        def symbols_of(file_path: Path) -> Optional[_StarlarkRead]:
            try:
                source = file_path.read_bytes()
            except (OSError, IOError):  # pragma: no cover
                return None

            rel_path = str(file_path.relative_to(repo_root))
            read = _StarlarkRead()
            registry = _RegistryWrites()
            # A file whose reading raises is recorded and skipped. What it
            # added before the raise (symbols, targets, pending deps) is
            # kept: the shared tables are filled as the walk goes, so the
            # part read is kept, and the file is not read for calls.
            with skipping_failed_file(run, rel_path, "symbols") as failure:
                tree = parser.parse(source)
                ctx = _FileContext(
                    source=source,
                    rel_path=rel_path,
                    run_id=run_id,
                    symbols=read.symbols,
                    edges=[],  # Pass 1 adds no edge
                    target_ids=read.target_ids,
                    # WI-bokab (v7): repo-relative anchor, computed once per file and
                    # reused across every symbol's compute_stable_id call below.
                    file_anchor=self._file_anchor(rel_path),
                    package_targets=read.package_targets,
                    pending_deps=read.pending_deps,
                    pending_loads=read.pending_loads,
                )

                _extract_starlark_symbols(self, ctx, tree.root_node, registry)
                # This analyze() replaces the base loop: run its shape step here.
                stamp_shape_ids(FileAnalysis(
                    symbols=ctx.symbols, shape_from_for_symbol=ctx.shape_from,
                ))
                populate_docstrings_from_tree(tree.root_node, source, ctx.symbols)

                # Store for pass 2 (including load_aliases for path_hint resolution)
                read.file = _StarlarkFile(rel_path, source, ctx.load_aliases, tree)
            read.registered = registry.writes
            read.failed = failure.failed
            return read

        parsed_files: list[_StarlarkFile] = []
        starlark_files = list(find_starlark_files(repo_root))
        symbol_outcomes = files_in_workers(starlark_files, symbols_of, run)
        for index, file_path in enumerate(starlark_files):
            read = file_outcome(symbol_outcomes, index, file_path, symbols_of, run)
            if read is None:  # pragma: no cover - the file could not be read
                continue
            symbols.extend(read.symbols)
            target_ids.update(read.target_ids)
            package_targets.update(read.package_targets)
            pending_deps.extend(read.pending_deps)
            pending_loads.extend(read.pending_loads)
            for name, sym in read.registered:
                global_symbol_registry[name] = sym
            if read.file is not None:
                parsed_files.append(read.file)
            if read.failed:
                run.files_skipped += 1
            else:
                files_analyzed += 1

        run_files = {parsed.rel_path for parsed in parsed_files}
        edges.extend(_resolve_load_edges(pending_loads, symbols, run_files, run_id))
        edges.extend(_resolve_dependency_edges(pending_deps, package_targets, run_id))

        # Create resolver from global registry
        resolver = NameResolver(global_symbol_registry)
        # Each file's functions, in the order of ``symbols``: what the call
        # pass maps by name, gathered in one sweep.
        functions_by_path: dict[str, list[Symbol]] = {}
        for sym in symbols:
            if sym.kind == "function":
                functions_by_path.setdefault(sym.path, []).append(sym)

        # Pass 2: Extract call edges. Each file's calls read the file and the
        # tables Pass 1 built and change nothing else, so forked workers may
        # share the files out; its edges (those made before an error
        # included) are added here in file order.
        def edges_of(parsed: _StarlarkFile) -> list[Edge]:
            # Build local symbol map for this file (functions only)
            local_symbols = {s.name: s for s in functions_by_path.get(parsed.rel_path, [])}
            file_edges: list[Edge] = []

            ctx = _FileContext(
                source=parsed.source,
                rel_path=parsed.rel_path,
                run_id=run_id,
                symbols=[],  # Not adding symbols in pass 2
                edges=file_edges,
                target_ids=target_ids,
                load_aliases=parsed.load_aliases,
            )

            # A file read in a forked worker comes without its tree.
            tree = parsed.tree or parser.parse(parsed.source)
            # A file whose calls raise keeps its symbols; its call edges up to
            # the raise are kept, as Pass 1 keeps a partial file.
            with skipping_failed_file(run, parsed.rel_path, "edges"):
                _extract_starlark_edges(ctx, tree.root_node, local_symbols, resolver, run_files)
            return file_edges

        edge_outcomes = files_in_workers(parsed_files, edges_of, run)
        for index, parsed in enumerate(parsed_files):
            edges.extend(file_outcome(edge_outcomes, index, parsed, edges_of, run))

        run.files_analyzed = files_analyzed
        run.duration_ms = int((_time.time() - start_time) * 1000)
        return AnalysisResult(
            symbols=symbols,
            edges=edges,
            run=run,
        )


_analyzer = StarlarkAnalyzer()


def is_starlark_tree_sitter_available() -> bool:
    """Check if tree-sitter-starlark is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("starlark")
def analyze_starlark(repo_root: Path) -> AnalysisResult:
    """Analyze Starlark files in a repository.

    Uses two-pass analysis:
    - Pass 1: Extract all symbols from all files
    - Pass 2: Extract edges (imports + calls) using NameResolver

    Returns a AnalysisResult with symbols for functions, targets, and variables,
    plus edges for load statements, target dependencies, and function calls.
    """
    return _analyzer.analyze(repo_root)
