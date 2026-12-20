# SPDX-License-Identifier: AGPL-3.0-or-later
"""VHDL analysis pass using tree-sitter-vhdl.

This analyzer uses tree-sitter to parse VHDL files and extract:
- Entity declarations
- Architecture definitions
- Package declarations
- Component declarations (in an architecture or a package)
- Function and procedure bodies, as ``function`` / ``procedure`` symbols
- Component, entity and configuration instances, as ``instantiates`` edges
- Calls of the design's functions and procedures, as ``calls`` edges

If tree-sitter-vhdl is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Parse all files, extract all entity/architecture/package definitions
2. Pass 2: Resolve each architecture to its entity (kind-preferring entity over
   same-named symbols) and emit architecture->entity implements edges; emit
   an ``instantiates`` edge per instance and a ``calls`` edge per call

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the VHDL-specific extraction
logic.

Symbols are registered by lowercased name in a multi-value registry
(resolver_class = ListNameResolver); architecture->entity implements-edge
resolution kind-prefers an entity over a same-named package/architecture/
component (WI-morud).

Citations
---------
Section numbers (§) are IEEE Std 1076-2008's, NOT verified against the
standard, which is not freely published. Secondary evidence only: GHDL's
analyzer sources quote the 2008 text under 7.3 (Configuration
specification), 7.3.2 (Binding indication), 12.1 to 12.4 (declarative
region, scope, visibility, use clauses), 13.1 (Design units) and 13.4
(Context clauses), and the default binding under the 1993 number (5.2.2);
13.2 (Design libraries) and 8.3 (Selected names) are not seen there.

Instantiations
--------------
An instance (``component_instantiation_statement``; ``u : c;`` with no map,
which the grammar reads as a labelled procedure call, when the run declares a
component ``c``) is an ``instantiates`` edge from the enclosing architecture
to the ENTITY it elaborates, found by position. ``entity [lib.]e[(a)]`` names
the entity. A component instance (``u : c port map ...``, ``u : component
c``) elaborates what a configuration specification of the architecture
binds it to (§7.3 Configuration specification, its binding indication
§7.3.2: ``use entity``, ``use configuration``, ``use open`` for no edge),
else the default binding (§7.3.3, Default binding indication). That rule
takes the first of three: (a) an entity of the component's simple name that
is directly visible; (b) one that would be directly visible but for the
component declaration of that name; (c) ``L.C``, with ``L`` the target
library (the one holding the design unit that declares the component) and
``C`` the component's simple name. This analyzer applies (c) alone, with
``L`` = ``work`` read as the run: it does not read which entities a use
clause makes visible, so where (a) or (b) would name an entity of another
library, the edge names the run's entity of the name instead. Configuration
declarations, which can rebind an instance from another design unit, are not
read.

Which entity a name means: ``work`` is the design's own library (§13.2) and a
library holds one primary unit per simple name (§13.1; GHDL replaces a
library's unit of the same name on re-analysis). So an entity of the
design's library (``work.e``, or ``e`` alone) binds through the shared
lookup when the run holds one entity of that name (``resolved_by`` ``name``)
or several of which one is in the caller's own file (``same_file``). Several
and none in the caller's file are several libraries with nothing at the site
choosing: an unresolved edge. So are an entity of another library (its
logical name is mapped by tool settings the source does not state), a
configuration (not a symbol here) and an entity the run does not declare
(vendor primitives, IP): ``make_unresolved_edge`` with the library as the
``qualifier``.

Calls
-----
A subprogram BODY (``subprogram_definition``) is a ``function`` or
``procedure`` symbol: in a package body, an architecture, a process, a block,
a generate body or another subprogram. A specification without a body (a
package declaration's ``function f(...) return t;``) is none, its body being
the one declaration a call reaches; an operator (``function "+"``) is none.
Its stable_id hashes the regions around it and its parameters' type marks,
so overloads differ. A name the standard libraries also define is read too
(the grammar spells ``to_integer`` as ``library_function``): a design may
declare its own.

A call is a procedure call statement (concurrent or sequential, ``p(x);`` or
``p;``), or in an expression a name with an argument list (``f(x)``) or a
bare name (``f``, a function of no argument, unless the file declares an
object of that name). A name no function (in an expression) or procedure (in
a statement) of the run has is no call: an array element, a type conversion,
a constrained type, a library's subprogram. The caller is the innermost
subprogram, architecture, entity or package declaration, found by position;
else the file.

Which subprogram a name means is VHDL's visibility (§12; see "Citations"):

- directly visible (§12.3): one declared in a region around the call
  (``lexical_scope``);
- potentially visible (§12.4): one of a package of the design's library that
  a use clause in force names (``use work.p.all``, ``use work.p.f``, ``use
  p.all`` after ``use work.p``): in the design unit's context clause, in the
  declarative parts around the call, or the primary unit's for an
  architecture or a package body (§13.4); hidden by a directly visible one
  of the same profile (``import``);
- an expanded name, ``p.f`` / ``work.p.f`` (§8.3): the package the call
  names (``qualified``).

Two parts of §12 are not read, each conservative. Scope starts at the
declaration (§12.2), but a region's subprograms are visible from anywhere in
it here: a call before a later body in its region binds that body, which is
right when an earlier declaration (a package specification) makes it
visible and is code VHDL rejects otherwise. An inner declaration hides an
outer homograph (§12.3), but here both stay candidates: a call two nested
regions answer with the same profile is unresolved, never bound to the
wrong one. Only a use clause's subprogram is hidden by a directly visible
one of the same profile.

One candidate binds. Several (overloads, or homographs from two use clauses)
are narrowed by the number of arguments written; the argument TYPES, which
overload resolution reads, are not read, so several left are an unresolved
edge (``make_unresolved_edge`` with ``argument_count``; ``qualifier`` for an
expanded name). A package of another library (``use mylib.p.all``,
``mylib.p.f``) is never bound, its logical name being mapped by tool
settings: a call it would answer is an unresolved edge. With nothing
visible, a procedure call statement is still an unresolved edge (the run
declares a procedure of the name); an expression is none (``f(1)`` may be an
array). Not read: calls through operators, protected-type methods
(``obj.m(x)``), an entity's own declarative part, configuration declarations.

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

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Iterator, Optional

from hypergumbo_core import resolved_by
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
    symbol_declared_by,
    symbols_at,
)
from hypergumbo_core.analyze.edge_target import external_target
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import DeclaredArity, scoped_stable_id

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
#: current working library (§13.2, unverified; see "Citations").
_WORK = "work"

#: A reference to a design unit: (``entity`` / ``component`` /
#: ``configuration``, the library as written or None, the unit's name).
_UnitRef = tuple[str, Optional[str], str]


def _name_segments(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The identifiers of a selected name, in order (``work.p.f(3)`` gives
    ``work``, ``p``, ``f``); the reading stops at the first part that is not
    a selection (an argument list, an attribute). The grammar spells a name
    the standard libraries define (``to_integer``, ``rising_edge``) as
    ``library_function``: it is read too, since a design may declare its own."""
    segments: list[str] = []
    for child in node.children:
        if child.type in ("identifier", "library_namespace", "library_function") and not segments:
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
    ``all``, else ``others``) and the component binds it (§7.3, its binding
    indication §7.3.2): ``use entity`` / ``use configuration`` names the unit, ``use
    open`` leaves it unbound, a spec with no entity aspect keeps the default.
    The default binding (§7.3.3, its alternative (c) only; see
    "Instantiations" in the module docstring) is the entity of the component's simple name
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


# --- Subprograms and their calls (see "Calls" in the module docstring) -------

#: Nodes that open a declarative region a subprogram body can stand in
#: (§12.1, unverified; see "Citations"). A subprogram declared directly in one is visible in all
#: of it, inner regions included (§12.2 starts the scope at the declaration;
#: see "Calls" in the module docstring).
_REGION_TYPES = frozenset({
    "architecture_definition", "block_statement", "entity_declaration",
    "generate_body", "package_declaration", "package_definition",
    "process_statement", "subprogram_definition",
})

#: The children of a region node that hold its declarative part (its
#: declarations and its ``use`` clauses).
_DECLARATIVE_PARTS = frozenset({
    "architecture_head", "block_head", "entity_head", "generate_head",
    "package_declaration_body", "package_definition_body", "process_head",
    "subprogram_head",
})

#: The declarations a call is drawn from: the innermost one holding it.
_CALL_SOURCES = frozenset({
    "architecture_definition", "entity_declaration", "package_declaration",
    "subprogram_definition",
})

#: The statements that are a procedure call; anything else that calls is a
#: function call in an expression.
_PROCEDURE_CALLS = frozenset({"procedure_call_statement", "concurrent_procedure_call_statement"})

#: A ``use`` clause item: (library, lowercased, or None when not written;
#: the package, lowercased; the item: a lowercased name, ``None`` for
#: ``.all``, ``""`` for the package itself).
_UseItem = tuple[Optional[str], str, Optional[str]]

#: A subprogram's parameter profile: (fewest arguments a call can write, most,
#: the parameters' type marks, lowercased).
_Profile = tuple[int, int, tuple[str, ...]]


@dataclass
class _RunRecord:
    """What pass 1 saw across the run that no symbol carries.

    ``package_subprograms``: the subprogram bodies declared directly in each
    package body, by the package's lowercased name. ``unit_uses``: the raw
    ``use`` items of each primary unit (its context clause and declarative
    part), by ``(kind, lowercased name)``, with the file that holds it: a
    secondary unit (an architecture, a package body) sees them (§13.4).
    ``profiles``: each subprogram's parameter profile, by symbol id.
    """

    package_subprograms: dict[str, list[Symbol]] = field(default_factory=dict)
    unit_uses: dict[tuple[str, str], list[tuple[str, list[list[Optional[str]]]]]] = field(
        default_factory=dict,
    )
    profiles: dict[str, _Profile] = field(default_factory=dict)


def _use_segments(use_clause: "tree_sitter.Node", source: bytes) -> list[list[Optional[str]]]:
    """Each selected name of a ``use`` clause, lowercased (``None`` for ``all``)."""
    found: list[list[Optional[str]]] = []
    for selected in iter_tree(use_clause):
        if selected.type == "selected_name":
            found.append([
                None if c.type == "ALL" else node_text(c, source).lower()
                for c in selected.children
                if c.type in ("library_namespace", "identifier", "ALL")
            ])
    return found


#: What a context clause holds (§13.4).
_CONTEXT_ITEMS = frozenset({"context_reference", "library_clause", "use_clause"})


def _declared_uses(node: "tree_sitter.Node", source: bytes) -> list[list[Optional[str]]]:
    """The ``use`` items written in ``node``'s own children and declarative part.

    A ``design_unit``'s are its context clause, which the grammar leaves in
    a ``design_unit`` of its own when no library clause opens it: the
    context-only units just before it count as its.
    """
    found: list[list[Optional[str]]] = []
    if node.type == "design_unit":
        previous = node.prev_named_sibling
        while (
            previous is not None and previous.type == "design_unit"
            and all(c.type in _CONTEXT_ITEMS for c in previous.named_children)
        ):
            found.extend(_declared_uses(previous, source))
            previous = previous.prev_named_sibling
    for child in node.children:
        if child.type == "use_clause":
            found.extend(_use_segments(child, source))
        elif child.type in _DECLARATIVE_PARTS:
            for item in child.children:
                if item.type == "use_clause":
                    found.extend(_use_segments(item, source))
    return found


def _use_item(segments: list[Optional[str]], packages: set[str]) -> Optional[_UseItem]:
    """What one ``use`` name makes visible (§12.4), or None for what this
    analyzer does not read (``work.all``, a library alone).

    ``lib.p.x`` / ``lib.p.all`` / ``lib.p``: package ``p`` of library
    ``lib``. ``p.x`` / ``p.all`` without a library: ``p`` is a package the
    run declares, made visible earlier.
    """
    if len(segments) == 3 and segments[1] is not None:
        return segments[0], segments[1], segments[2]
    if len(segments) == 2 and segments[0] is not None:
        if segments[0] in packages:
            return None, segments[0], segments[1]
        if segments[1] is not None:
            return segments[0], segments[1], ""
    return None


def _in_design_library(library: Optional[str]) -> bool:
    """Whether a library as written is the design's own: ``work`` (§13.2), or
    none written."""
    return library is None or library == _WORK


def _parameter_profile(spec: "tree_sitter.Node", source: bytes) -> _Profile:
    """The profile of a ``function_specification`` / ``procedure_specification``.

    One type mark per parameter name (``a, b : integer`` is two); a
    parameter with a default (``:= 0``) may be left out of a call.
    """
    marks: list[str] = []
    optional = 0
    params = find_child_by_type(spec, "parameter_list_specification")
    for decl in iter_tree(params) if params is not None else ():
        names = find_child_by_type(decl, "identifier_list")
        if names is None or decl.parent is None or decl.parent.type != "interface_list":
            continue
        count = len([c for c in names.children if c.type == "identifier"])
        subtype = next((n for n in iter_tree(decl) if n.type == "subtype_indication"), None)
        mark = node_text(subtype, source).lower() if subtype is not None else ""
        marks.extend([mark] * count)
        if any(n.type == "initialiser" for n in iter_tree(decl)):
            optional += count
    return len(marks) - optional, len(marks), tuple(marks)


def _argument_count(name: "tree_sitter.Node") -> int:
    """How many arguments a call's ``name`` writes (0 with no list)."""
    group = find_child_by_type(name, "parenthesis_group")
    if group is None:
        return 0
    return sum(1 for n in iter_tree(group) if n.type == "association_element"
               and n.parent is not None and n.parent.parent == group)


def _region_label(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """A subprogram's scope chain link: its enclosing architecture
    (``entity/arch``), package (body), process or block (by label), or
    subprogram (by name)."""
    if node.type == "architecture_definition":
        return _architecture_label(node, source)
    if node.type in ("package_definition", "package_declaration", "entity_declaration"):
        return _get_package_name(node, source)
    if node.type == "subprogram_definition":
        spec = node.children[0] if node.children else None
        ident = _subprogram_identifier(spec) if spec is not None else None
        return node_text(ident, source) if ident is not None else None
    if node.type in ("process_statement", "block_statement"):
        label = find_child_by_type(node, "label_declaration")
        return node_text(label, source).rstrip(" \t:") if label is not None else None
    return None


def _subprogram_identifier(spec: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """The name of a function or procedure specification: an ``identifier``,
    or ``library_function`` for a name the standard libraries also define
    (a design's own ``to_integer``, ``resize``); None for an operator."""
    return next(
        (c for c in spec.children if c.type in ("identifier", "library_function")), None,
    )


def _enclosing_region(node: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    current = node.parent
    while current is not None and current.type not in _REGION_TYPES:
        current = current.parent
    return current


def _component_instance(
    node: "tree_sitter.Node", source: bytes, global_symbols: dict[str, Any],
) -> Optional[str]:
    """The component a labelled ``concurrent_procedure_call_statement`` is an
    instance of, or None when it is a procedure call.

    ``u : c;`` parses as a labelled procedure call; it is an instance when
    ``c`` is a bare name (no arguments, no selection) and the run declares a
    component ``c``.
    """
    if find_child_by_type(node, "label_declaration") is None:
        return None
    named = find_child_by_type(node, "name")
    segments = _name_segments(named, source) if named is not None else []
    if (
        named is None or len(segments) != 1 or len(named.named_children) != 1
        or not any(c.kind == "component" for c in global_symbols.get(segments[0].lower(), []))
    ):
        return None
    return segments[0]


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

    _record: Optional[_RunRecord] = None
    #: The ``use`` items each node of the file being read declares, by node id
    #: (set by ``_call_edges`` for each file).
    _uses_cache: dict[int, list[list[Optional[str]]]]

    def analyze(self, repo_root: Path, max_files: Optional[int] = None) -> AnalysisResult:
        """Run both passes with a fresh run record."""
        self._record = _RunRecord()
        try:
            return super().analyze(repo_root, max_files)
        finally:
            self._record = None

    #: Pass 1 only adds to the run record, and Pass 2 reads it and keeps
    #: nothing but a per-file memo: both passes may run in forked workers.
    declares_pass1_state: ClassVar[bool] = True
    #: Pass 2 reads the run record from ``self``; its use-item cache is reset
    #: for each file. Pass 2 may run in forked workers.
    declares_pass2_facts: ClassVar[bool] = True

    def fresh_pass1_state(self) -> _RunRecord:
        """An empty run record, put on ``self`` for a forked worker. A worker
        sends it back with its files' analyses, in one message, so the
        symbols it holds are those analyses' symbols."""
        self._record = _RunRecord()
        return self._record

    def merge_pass1_state(self, state: _RunRecord) -> None:
        """Add a worker's run record to the run's, in file order."""
        assert self._record is not None
        record = self._record
        for package, symbols in state.package_subprograms.items():
            record.package_subprograms.setdefault(package, []).extend(symbols)
        for unit, uses in state.unit_uses.items():
            record.unit_uses.setdefault(unit, []).extend(uses)
        record.profiles.update(state.profiles)


    def _run_record(self) -> _RunRecord:
        """The record of the run in progress; outside ``analyze`` (a pass
        called on its own) an empty one, which keeps nothing."""
        return self._record if self._record is not None else _RunRecord()

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract entity, architecture, package, component, function and
        procedure symbols from a VHDL file."""
        analysis = FileAnalysis()
        record = self._run_record()

        for node in iter_tree(tree.root_node):
            if node.type in ("entity_declaration", "package_declaration"):
                # A secondary unit sees its primary unit's use clauses (§13.4).
                unit_name = _get_package_name(node, source)
                if unit_name:
                    uses = _declared_uses(node, source) + (
                        _declared_uses(node.parent, source) if node.parent is not None else []
                    )
                    record.unit_uses.setdefault(
                        (node.type, unit_name.lower()), [],
                    ).append((rel_path, uses))
            if node.type == "subprogram_definition":
                self._add_subprogram(node, source, rel_path, analysis, record)
            elif node.type == "entity_declaration":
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

    @staticmethod
    def _add_subprogram(
        node: "tree_sitter.Node", source: bytes, rel_path: str,
        analysis: FileAnalysis, record: _RunRecord,
    ) -> None:
        """Append the function or procedure a ``subprogram_definition`` (a
        body) declares; an operator (``function "+"``) has no identifier and
        no symbol. A declaration without a body (a package's specification)
        is no symbol: its body is the one declaration a call can reach."""
        spec = node.children[0] if node.children else None
        ident = _subprogram_identifier(spec) if spec is not None else None
        if spec is None or ident is None:
            return
        name = node_text(ident, source)
        kind = "function" if spec.type == "function_specification" else "procedure"
        profile = _parameter_profile(spec, source)
        start_line = node.start_point[0] + 1
        end_line = node.end_point[0] + 1
        sym = Symbol(
            id=make_symbol_id("vhdl", rel_path, start_line, end_line, name, kind),
            stable_id=scoped_stable_id(
                kind=kind, lang="vhdl", path=rel_path, name=name,
                scope=ancestor_labels(node, lambda n: _region_label(n, source)),
                arity=DeclaredArity(profile[1], "", profile[2]) if profile[2] else None,
            ),
            shape_id=None,
            fingerprint=None,
            kind=kind,
            name=name,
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
        # The shape is the whole definition's (specification, declarations
        # and statements): a body-less declaration is no symbol, so every
        # subprogram here has a body to hash.
        analysis.add_symbol(sym, node)
        record.profiles[sym.id] = profile
        region = _enclosing_region(node)
        if region is not None and region.type == "package_definition":
            package = _get_package_name(region, source)
            if package:
                record.package_subprograms.setdefault(package.lower(), []).append(sym)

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
        edges.extend(self._call_edges(
            tree, source, rel_path, local_symbols, global_symbols, run,
        ))
        return edges

    def _call_edges(
        self, tree: "tree_sitter.Tree", source: bytes, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Any],
        run: "AnalysisRun",
    ) -> list[Edge]:
        """One ``calls`` edge per call of a function or procedure (see
        "Calls" in the module docstring)."""
        record = self._run_record()
        self._uses_cache = {}
        index = symbols_at(self.file_symbols(local_symbols))
        packages = {
            name for name, held in global_symbols.items()
            if any(h.kind == "package" for h in held)
        }
        # Each region's own subprograms, by name (§12.2).
        lexical: dict[tuple[int, str], list[Symbol]] = {}
        objects: set[str] = set()
        for node in iter_tree(tree.root_node):
            if node.type == "subprogram_definition":
                sym = symbol_declared_by(node, index)
                region = _enclosing_region(node)
                if sym is not None and region is not None:
                    lexical.setdefault((region.id, sym.name.lower()), []).append(sym)
            elif node.type == "identifier_list":
                objects.update(node_text(c, source).lower() for c in node.children
                               if c.type == "identifier")

        edges: list[Edge] = []
        for node in iter_tree(tree.root_node):
            if node.type in _PROCEDURE_CALLS:
                if _component_instance(node, source, global_symbols) is not None:
                    continue  # an instance (see "Instantiations")
                name = find_child_by_type(node, "name")
                kind = "procedure"
            elif node.type == "name" and (node.parent is None or node.parent.type not in _PROCEDURE_CALLS):
                name = node
                kind = "function"
                if find_child_by_type(node, "parenthesis_group") is None and (
                    node.parent is None or node.parent.type != "simple_expression"
                ):
                    continue  # not an expression: a target, a formal, a type mark
            else:
                continue
            if name is None:
                continue  # pragma: no cover - the grammar requires a name
            edge = self._call_edge(
                node, name, kind, source, rel_path, run, record, global_symbols,
                lexical, objects, packages, index,
            )
            if edge is not None:
                edges.append(edge)
        return edges

    def _call_edge(
        self, statement: "tree_sitter.Node", name: "tree_sitter.Node", kind: str,
        source: bytes, rel_path: str, run: "AnalysisRun", record: _RunRecord,
        global_symbols: dict[str, Any], lexical: dict[tuple[int, str], list[Symbol]],
        objects: set[str], packages: set[str], index: dict[tuple[int, int], Symbol],
    ) -> Optional[Edge]:
        """The edge for one call site, or None when it is no call this
        analyzer reads: a name no function (in an expression) or procedure
        (in a procedure call statement) of the run is called (an array
        element, a type conversion, a record field, a library's subprogram)."""
        written = _name_segments(name, source)
        segments = [seg.lower() for seg in written]
        if not segments or len(segments) > 3:
            return None
        callee = segments[-1]
        if not any(h.kind == kind for h in global_symbols.get(callee, [])):
            return None
        has_arguments = find_child_by_type(name, "parenthesis_group") is not None
        argc = _argument_count(name)
        uses = self._visible_uses(statement, source, rel_path, packages)
        qualifier: Optional[str] = None
        if len(segments) > 1:
            # ``p.f`` / ``lib.p.f``: the call names its package (an expanded
            # name, §8.3); anything else is no package of the run.
            package = segments[-2]
            if package not in packages:
                return None
            library = segments[0] if len(segments) == 3 else next(
                (lib for lib, pkg, item in uses if pkg == package and item == ""), None,
            )
            qualifier = ".".join(written[:-1])
            declared = [
                (sym, resolved_by.QUALIFIED)
                for sym in record.package_subprograms.get(package, [])
                if sym.name.lower() == callee and sym.kind == kind
            ]
            candidates = declared if _in_design_library(library) else []
            # Nothing bound: still a call when the package declares the name
            # (in another library) or the statement is a procedure call.
            fallback = kind == "procedure" or bool(declared)
        else:
            if kind == "function" and not has_arguments and callee in objects:
                return None  # a signal, variable, constant or port of the name
            candidates = self._visible_candidates(
                statement, callee, kind, lexical, uses, record,
            )
            # Nothing visible: still a call when a package of another library
            # that a use clause names declares the name, or when the statement
            # is a procedure call (the run declares a procedure of the name).
            fallback = kind == "procedure" or any(
                not _in_design_library(lib) and item in (None, callee)
                and any(s.name.lower() == callee and s.kind == kind
                        for s in record.package_subprograms.get(pkg, []))
                for lib, pkg, item in uses
            )
        if has_arguments and len(candidates) > 1:
            # Overloads the argument count rules out are no candidates.
            candidates = [
                c for c in candidates
                if record.profiles[c[0].id][0] <= argc <= record.profiles[c[0].id][1]
            ] or candidates
        elif not has_arguments:
            candidates = [c for c in candidates if record.profiles[c[0].id][0] == 0]
        owner = enclosing_declared_symbol(statement, index, _CALL_SOURCES)
        src = owner.id if owner else make_file_id("vhdl", rel_path)
        line = statement.start_point[0] + 1
        if len(candidates) == 1:
            target, mark = candidates[0]
            return Edge.create(
                src=src,
                dst=target.id,
                edge_type="calls",
                line=line,
                origin=PASS_ID,
                evidence_type="ast_call_direct",
                origin_run_id=run.execution_id,
                resolved_by=mark,
            )
        if not candidates and not fallback:
            return None
        return make_unresolved_edge(
            "vhdl", src, written[-1], line, PASS_ID,
            run.execution_id, qualifier=qualifier, argument_count=argc,
        )

    def _visible_uses(
        self, node: "tree_sitter.Node", source: bytes, rel_path: str, packages: set[str],
    ) -> list[_UseItem]:
        """The ``use`` items in force at ``node`` (§12.4): its design unit's
        context clause, the declarative parts around it, and the primary
        unit's of an architecture or a package body (§13.4)."""
        raw: list[list[Optional[str]]] = []
        current: Optional["tree_sitter.Node"] = node
        while current is not None:
            if current.id not in self._uses_cache:
                self._uses_cache[current.id] = _declared_uses(current, source)
            raw.extend(self._uses_cache[current.id])
            primary: Optional[tuple[str, str]] = None
            if current.type == "architecture_definition":
                info = _get_architecture_info(current, source)
                primary = ("entity_declaration", info[1].lower()) if info else None
            elif current.type == "package_definition":
                unit = _get_package_name(current, source)
                primary = ("package_declaration", unit.lower()) if unit else None
            if primary is not None:
                held = self._run_record().unit_uses.get(primary, [])
                own = [uses for path, uses in held if path == rel_path]
                chosen = own if len(own) == 1 else [uses for _, uses in held] if len(held) == 1 else []
                for uses in chosen:
                    raw.extend(uses)
            current = current.parent
        return [item for item in (_use_item(seg, packages) for seg in raw) if item is not None]

    @staticmethod
    def _visible_candidates(
        node: "tree_sitter.Node", callee: str, kind: str,
        lexical: dict[tuple[int, str], list[Symbol]], uses: list[_UseItem],
        record: _RunRecord,
    ) -> list[tuple[Symbol, str]]:
        """The subprograms ``callee`` can mean at ``node``, each with what
        made it visible.

        Directly visible first, innermost region outward (§12.3): a
        subprogram declared in a region around the call; an inner one does
        not hide an outer one here, so two of one profile are a tie. Then the
        potentially visible ones (§12.4): those of a package of the design's
        library a use clause names, unless a directly visible one has the
        same profile (a homograph hides it). Overloads of different profiles
        all stay: the call is one of them by its argument types, which this
        analyzer does not read.
        """
        found: list[tuple[Symbol, str]] = []
        direct: set[tuple[str, ...]] = set()
        seen: set[str] = set()
        current = node.parent
        while current is not None:
            if current.type in _REGION_TYPES:
                for sym in lexical.get((current.id, callee), []):
                    if sym.kind == kind and sym.id not in seen:
                        seen.add(sym.id)
                        direct.add(record.profiles[sym.id][2])
                        found.append((sym, resolved_by.LEXICAL_SCOPE))
            current = current.parent
        for library, package, item in uses:
            if not _in_design_library(library) or item not in (None, callee):
                continue
            for sym in record.package_subprograms.get(package, []):
                if (
                    sym.name.lower() == callee and sym.kind == kind and sym.id not in seen
                    and record.profiles[sym.id][2] not in direct
                ):
                    seen.add(sym.id)
                    found.append((sym, resolved_by.IMPORT))
        return found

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
                component = _component_instance(node, source, global_symbols)
                if component is None:
                    continue
                ref = ("component", None, component)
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
        file: a library holds one primary unit per simple name (§13.1,
        unverified; see "Citations"), so two holders are two libraries and nothing at the site says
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
