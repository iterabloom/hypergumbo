# SPDX-License-Identifier: AGPL-3.0-or-later
"""VHDL analysis pass using tree-sitter-vhdl.

This analyzer uses tree-sitter to parse VHDL files and extract:
- Entity declarations
- Architecture definitions
- Package declarations
- Component declarations (in an architecture or a package)
- Component, entity and configuration instances, as ``instantiates`` edges

If tree-sitter-vhdl is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Parse all files, extract all entity/architecture/package definitions
2. Pass 2: Resolve each architecture to its entity (kind-preferring entity over
   same-named symbols) and emit architecture->entity implements edges; emit
   an ``instantiates`` edge per instance

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the VHDL-specific extraction
logic.

Symbols are registered by lowercased name in a multi-value registry
(resolver_class = ListNameResolver); architecture->entity implements-edge
resolution kind-prefers an entity over a same-named package/architecture/
component (WI-morud).

Instantiations
--------------
An instance (``component_instantiation_statement``; ``u : c;`` with no map,
which the grammar reads as a labelled procedure call, when the run declares a
component ``c``) is an ``instantiates`` edge from the enclosing architecture
to the ENTITY it elaborates, found by position. ``entity [lib.]e[(a)]`` names
the entity. A component instance (``u : c port map ...``, ``u : component
c``) elaborates what a configuration specification of the architecture
binds it to (IEEE 1076-2008 §7.3.2: ``use entity``, ``use configuration``,
``use open`` for no edge), else the default binding (§7.3.3): the entity of
the component's simple name in the target library. Configuration
declarations, which can rebind an instance from another design unit, are not
read.

Which entity a name means: ``work`` is the design's own library (§13.2) and a
library holds one primary unit per simple name (§13.1). So an entity of the
design's library (``work.e``, or ``e`` alone) binds through the shared
lookup when the run holds one entity of that name (``resolved_by`` ``name``)
or several of which one is in the caller's own file (``same_file``). Several
and none in the caller's file are several libraries with nothing at the site
choosing: an unresolved edge. So are an entity of another library (its
logical name is mapped by tool settings the source does not state), a
configuration (not a symbol here) and an entity the run does not declare
(vendor primitives, IP): ``make_unresolved_edge`` with the library as the
``qualifier``.

Why This Design
---------------
- TreeSitterAnalyzer eliminates ~150 lines of boilerplate
- Optional dependency keeps base install lightweight
- Uses tree-sitter-vhdl package for grammar
- Two-pass allows cross-file entity resolution
- Hardware-specific: entities, architectures, packages are first-class
- Identity (ADR-0035, WI-tusad): every symbol mints
  ``overload_arity.scoped_stable_id``. An architecture is scoped by the
  entity it implements and a component by the architecture declaring it
  (``top/rtl``), so ``architecture rtl of a`` and ``architecture rtl of b``
  in one file are two symbols that the floor key ``(kind, path, name)``
  nulled. Entities and packages are library units, unique by name. A
  component declared in a package gets no scope, so same-named components in
  two packages of one file tie.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Iterator, Optional

from hypergumbo_core.ir import Edge, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    ancestor_labels,
    enclosing_declared_symbol,
    find_child_by_type,
    iter_tree,
    node_text,
    make_file_id,
    make_symbol_id,
    make_unresolved_edge,
    symbols_at,
)
from hypergumbo_core.analyze.edge_target import external_target
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import scoped_stable_id

from hypergumbo_core.symbol_resolution import ListNameResolver

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun, NodeId

PASS_ID = make_pass_id("vhdl")


def find_vhdl_files(repo_root: Path) -> Iterator[Path]:
    """Yield all VHDL files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)


def _get_entity_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract entity name from entity_declaration node."""
    for child in node.children:
        if child.type == "identifier":
            return node_text(child, source)
    return None  # pragma: no cover


def _get_architecture_info(node: "tree_sitter.Node", source: bytes) -> Optional[tuple[str, str]]:
    """Extract architecture name and entity name from architecture_definition.

    Returns:
        Tuple of (architecture_name, entity_name) or None if not found
    """
    arch_name = None
    entity_name = None

    for child in node.children:
        if child.type == "identifier" and arch_name is None:
            arch_name = node_text(child, source)
        elif child.type == "name":
            entity_name = node_text(child, source)

    if arch_name and entity_name:
        return (arch_name, entity_name)
    return None  # pragma: no cover


def _get_package_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract package name from package_declaration node."""
    for child in node.children:
        if child.type == "identifier":
            return node_text(child, source)
    return None  # pragma: no cover


#: The library a design's own units are analysed into: ``work`` denotes the
#: current working library (IEEE 1076-2008 §13.2).
_WORK = "work"

#: A reference to a design unit: (``entity`` / ``component`` /
#: ``configuration``, the library as written or None, the unit's name).
_UnitRef = tuple[str, Optional[str], str]


def _name_segments(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The identifiers of a selected name, in order (``work.p.f(3)`` gives
    ``work``, ``p``, ``f``); the reading stops at the first part that is not
    a selection (an argument list, an attribute)."""
    segments: list[str] = []
    for child in node.children:
        if child.type in ("identifier", "library_namespace") and not segments:
            segments.append(node_text(child, source))
        elif child.type == "selection":
            ident = find_child_by_type(child, "identifier")
            if ident is None:
                break  # ``.all``
            segments.append(node_text(ident, source))
        elif child.is_named:
            break
    return segments


def _unit_reference(node: "tree_sitter.Node", source: bytes) -> Optional[_UnitRef]:
    """The unit an ``instantiated_unit`` or an ``entity_aspect`` names.

    ``entity [lib.]e[(arch)]``, ``component c``, ``configuration [lib.]cfg``;
    the grammar spells the library ``library_namespace`` (``work`` and other
    names it knows) or the first identifier of a selected name. None for
    ``open``: an unbound instance.
    """
    keyword = next((c.type.lower() for c in node.children if not c.is_named), None)
    library_node = find_child_by_type(node, "library_namespace")
    name_node = find_child_by_type(node, "name")
    if keyword is None or name_node is None:
        return None  # ``open``
    segments = _name_segments(name_node, source)
    if library_node is not None:
        segments = [node_text(library_node, source), *segments]
    if not segments:
        return None  # pragma: no cover - a name always starts with an identifier
    library = segments[0] if len(segments) > 1 else None
    return keyword, library, segments[-1]


#: A configuration specification: (the labels it lists, lowercased, or
#: ``{"all"}`` / ``{"others"}``; the component's name, lowercased; its
#: ``entity_aspect`` node, None when the binding has none).
_BindingSpec = tuple[set[str], str, Optional["tree_sitter.Node"]]


def _binding_specs(architecture: "tree_sitter.Node", source: bytes) -> list[_BindingSpec]:
    """The configuration specifications of an architecture's declarative part."""
    specs: list[_BindingSpec] = []
    head = find_child_by_type(architecture, "architecture_head")
    for spec in head.children if head is not None else ():
        if spec.type != "configuration_specification":
            continue
        component_spec = find_child_by_type(spec, "component_specification")
        binding = find_child_by_type(spec, "binding_indication")
        if component_spec is None or binding is None:
            continue  # pragma: no cover - the grammar requires both
        listed = find_child_by_type(component_spec, "instantiation_list")
        component = find_child_by_type(component_spec, "name")
        if listed is None or component is None:
            continue  # pragma: no cover - the grammar requires both
        labels = {
            node_text(c, source).lower() if c.type == "label" else c.type.lower()
            for c in listed.children if c.is_named
        }
        specs.append((
            labels, node_text(component, source).lower(),
            find_child_by_type(binding, "entity_aspect"),
        ))
    return specs


def _bound_unit(
    label: str, component: str, specs: list[_BindingSpec], source: bytes,
) -> Optional[_UnitRef]:
    """What an instance ``label : component`` elaborates, or None when unbound.

    A configuration specification naming the instance (by its label, else
    ``all``, else ``others``) and the component binds it (IEEE 1076-2008
    §7.3.2): ``use entity`` / ``use configuration`` names the unit, ``use
    open`` leaves it unbound, a spec with no entity aspect keeps the default.
    The default binding (§7.3.3) is the entity of the component's simple name
    in the target library, the library holding the component's declaration:
    the design's own (``work``) here, since the run reads one design.
    """
    for wanted in (label.lower(), "all", "others"):
        for labels, named, aspect in specs:
            if named == component.lower() and wanted in labels:
                if aspect is not None:
                    return _unit_reference(aspect, source)
                return ("entity", None, component)
    return ("entity", None, component)


def _architecture_label(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """``entity/arch`` for an ``architecture_definition`` (a scope chain link)."""
    if node.type != "architecture_definition":
        return None
    info = _get_architecture_info(node, source)
    return f"{info[1]}/{info[0]}" if info else None


class VhdlAnalyzer(TreeSitterAnalyzer):
    """VHDL language analyzer using tree-sitter-vhdl."""

    lang = "vhdl"
    file_patterns: ClassVar[list[str]] = ["*.vhd", "*.vhdl"]
    grammar_module = "tree_sitter_vhdl"
    # WI-morud: multi-value global registry so the architecture-of-entity
    # lookup can kind-prefer entity over a same-named package / component /
    # architecture. ``ListNameResolver`` matches the resulting
    # ``dict[str, list[Symbol]]`` shape (the default ``NameResolver`` expects
    # single-value); an instance's entity is looked up through it.
    resolver_class: ClassVar[type] = ListNameResolver

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract entity, architecture, and package symbols from a VHDL file."""
        analysis = FileAnalysis()

        for node in iter_tree(tree.root_node):
            if node.type == "entity_declaration":
                entity_name = _get_entity_name(node, source)
                if entity_name:
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    symbol_id = make_symbol_id("vhdl", rel_path, start_line, end_line, entity_name, "entity")

                    sym = Symbol(
                        id=symbol_id,
                        stable_id=scoped_stable_id(
                            kind="entity", lang="vhdl", path=rel_path, name=entity_name,
                        ),
                        shape_id=None,
                        fingerprint=None,  # WI-vudul: central stamp_symbol_fingerprints owns this (was dead bare-hex)
                        kind="entity",
                        name=entity_name,
                        path=rel_path,
                        language="vhdl",
                        span=Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                    )
                    analysis.add_symbol(sym)
                    analysis.symbol_by_name[entity_name] = sym

            elif node.type == "architecture_definition":
                arch_info = _get_architecture_info(node, source)
                if arch_info:
                    arch_name, entity_name = arch_info
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    symbol_id = make_symbol_id("vhdl", rel_path, start_line, end_line, arch_name, "architecture")

                    sym = Symbol(
                        id=symbol_id,
                        stable_id=scoped_stable_id(
                            kind="architecture", lang="vhdl", path=rel_path,
                            name=arch_name, scope=(entity_name,),
                        ),
                        shape_id=None,
                        display_label=f"{arch_name}({entity_name})",
                        fingerprint=None,  # WI-vudul: central stamp_symbol_fingerprints owns this (was dead bare-hex)
                        kind="architecture",
                        name=arch_name,
                        path=rel_path,
                        language="vhdl",
                        span=Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                    )
                    analysis.add_symbol(sym)
                    # Store architecture with entity_name for edge creation in pass 2
                    analysis.symbol_by_name[f"__arch__{arch_name}__entity__{entity_name}"] = sym

            elif node.type == "package_declaration":
                pkg_name = _get_package_name(node, source)
                if pkg_name:
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    symbol_id = make_symbol_id("vhdl", rel_path, start_line, end_line, pkg_name, "package")

                    sym = Symbol(
                        id=symbol_id,
                        stable_id=scoped_stable_id(
                            kind="package", lang="vhdl", path=rel_path, name=pkg_name,
                        ),
                        shape_id=None,
                        fingerprint=None,  # WI-vudul: central stamp_symbol_fingerprints owns this (was dead bare-hex)
                        kind="package",
                        name=pkg_name,
                        path=rel_path,
                        language="vhdl",
                        span=Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                    )
                    analysis.add_symbol(sym)
                    analysis.symbol_by_name[pkg_name] = sym

            elif node.type == "component_declaration":
                for child in node.children:
                    if child.type == "identifier":
                        comp_name = node_text(child, source)
                        start_line = node.start_point[0] + 1
                        end_line = node.end_point[0] + 1
                        symbol_id = make_symbol_id("vhdl", rel_path, start_line, end_line, comp_name, "component")

                        sym = Symbol(
                            id=symbol_id,
                            stable_id=scoped_stable_id(
                                kind="component", lang="vhdl", path=rel_path,
                                name=comp_name,
                                scope=ancestor_labels(
                                    node, lambda n: _architecture_label(n, source),
                                ),
                            ),
                            shape_id=None,
                            fingerprint=None,  # WI-vudul: central stamp_symbol_fingerprints owns this (was dead bare-hex)
                            kind="component",
                            name=comp_name,
                            path=rel_path,
                            language="vhdl",
                            span=Span(
                                start_line=start_line,
                                end_line=end_line,
                                start_col=node.start_point[1],
                                end_col=node.end_point[1],
                            ),
                            origin=PASS_ID,
                        )
                        analysis.add_symbol(sym)
                        break

        return analysis

    def register_symbol(self, symbol: Symbol, global_symbols: dict[str, Any]) -> None:
        """Register symbols by lowercase name for case-insensitive VHDL lookup.

        WI-morud: store as a multi-value list per lowercased name so the
        ``architecture X of Y`` lookup can kind-prefer (entity > package /
        architecture / component) and avoid binding the architecture's
        implements edge to a same-named non-entity symbol — common in
        IP-block libraries where the package-of-types and the
        entity-using-those-types share a name. Mirrors Go's multi-value
        global registry (cf. ``go.py:3998``) and is the local sibling
        shape that BUG-04 / WI-milak applies on the Rust side.
        """
        key = symbol.name.lower()
        global_symbols.setdefault(key, []).append(symbol)

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Any],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: ListNameResolver,
    ) -> list[Edge]:
        """Extract architecture-entity implements edges from a VHDL file."""
        edges: list[Edge] = []

        for node in iter_tree(tree.root_node):
            if node.type == "architecture_definition":
                arch_info = _get_architecture_info(node, source)
                if arch_info:
                    arch_name, entity_name = arch_info
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    symbol_id = make_symbol_id("vhdl", rel_path, start_line, end_line, arch_name, "architecture")

                    # WI-morud: kind-prefer entity at lookup time. The
                    # global registry is multi-value (see register_symbol);
                    # pick the entity candidate, never a same-named package
                    # / architecture / component.
                    candidates = global_symbols.get(entity_name.lower(), [])
                    entity_sym = next(
                        (c for c in candidates if c.kind == "entity"), None,
                    )
                    if entity_sym is not None:
                        dst_id = entity_sym.id
                        confidence = 0.90
                    else:
                        dst_id = external_target("vhdl", entity_name)[0]
                        confidence = 0.70

                    edge = Edge.create(
                        src=symbol_id,
                        dst=dst_id,
                        edge_type="implements",
                        line=start_line,
                        confidence=confidence,
                        origin=PASS_ID,
                        evidence_type="vhdl_architecture",
                        origin_run_id=run.execution_id,
                    )
                    edges.append(edge)

        edges.extend(self._instantiation_edges(
            tree, source, rel_path, local_symbols, global_symbols, run, resolver,
        ))
        return edges

    def _instantiation_edges(
        self, tree: "tree_sitter.Tree", source: bytes, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Any],
        run: "AnalysisRun", resolver: ListNameResolver,
    ) -> list[Edge]:
        """One ``instantiates`` edge per component, entity or configuration
        instance (see "Instantiations" in the module docstring)."""
        index = symbols_at(self.file_symbols(local_symbols))
        specs: dict[int, list[_BindingSpec]] = {}
        edges: list[Edge] = []
        for node in iter_tree(tree.root_node):
            label_node = find_child_by_type(node, "label_declaration")
            label = node_text(label_node, source).rstrip(" \t:") if label_node else ""
            if node.type == "component_instantiation_statement":
                unit = find_child_by_type(node, "instantiated_unit")
                ref = _unit_reference(unit, source) if unit is not None else None
                if ref is None:
                    named = find_child_by_type(node, "name")
                    if named is None:
                        continue  # pragma: no cover - the grammar requires a unit
                    ref = ("component", None, node_text(named, source))
            elif node.type == "concurrent_procedure_call_statement" and label:
                # ``u : c;`` parses as a labelled procedure call; it is an
                # instance when ``c`` is a component (a bare name, no arguments).
                named = find_child_by_type(node, "name")
                segments = _name_segments(named, source) if named is not None else []
                if (
                    named is None or len(segments) != 1 or len(named.named_children) != 1
                    or not any(
                        c.kind == "component"
                        for c in global_symbols.get(segments[0].lower(), [])
                    )
                ):
                    continue
                ref = ("component", None, segments[0])
            else:
                continue
            architecture = node.parent
            while architecture is not None and architecture.type != "architecture_definition":
                architecture = architecture.parent
            if ref[0] == "component":
                if architecture is not None and architecture.id not in specs:
                    specs[architecture.id] = _binding_specs(architecture, source)
                ref = _bound_unit(
                    label, ref[2], specs.get(architecture.id, []) if architecture else [], source,
                )
                if ref is None:
                    continue  # ``use open``: the instance elaborates nothing
            owner = enclosing_declared_symbol(node, index, {"architecture_definition"})
            edges.append(self._instance_edge(
                ref, owner.id if owner else make_file_id("vhdl", rel_path),
                node.start_point[0] + 1, rel_path, run, resolver,
            ))
        return edges

    @staticmethod
    def _instance_edge(
        ref: _UnitRef, src: "NodeId", line: int, rel_path: str,
        run: "AnalysisRun", resolver: ListNameResolver,
    ) -> Edge:
        """The edge for one instance of ``ref``.

        An entity of the design's own library (``work``, or no library) binds
        when the run holds one entity of that name, or one in the caller's own
        file: a library holds one primary unit per simple name (IEEE 1076-2008
        §13.1), so two holders are two libraries and nothing at the site says
        which. Another library's logical name is mapped by tool settings the
        source does not state, and a configuration is not a symbol: those, a
        tie, and an entity the run does not declare are unresolved edges.
        """
        kind, library, name = ref
        if kind == "entity" and (library is None or library.lower() == _WORK):
            found = resolver.lookup(
                name.lower(), caller_path=rel_path, admit=lambda s: s.kind == "entity",
            )
            if found.symbol is not None:
                return Edge.create(
                    src=src,
                    dst=found.symbol.id,
                    edge_type="instantiates",
                    line=line,
                    origin=PASS_ID,
                    evidence_type="ast_new",
                    origin_run_id=run.execution_id,
                    resolved_by=found.resolved_by,
                )
        return make_unresolved_edge(
            "vhdl", src, name, line, PASS_ID, run.execution_id,
            qualifier=library, instantiates=True,
        )


_analyzer = VhdlAnalyzer()


def is_vhdl_tree_sitter_available() -> bool:
    """Check if tree-sitter with VHDL grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("vhdl")
def analyze_vhdl_files(repo_root: Path) -> AnalysisResult:
    """Analyze VHDL files in the repository."""
    return _analyzer.analyze(repo_root)
