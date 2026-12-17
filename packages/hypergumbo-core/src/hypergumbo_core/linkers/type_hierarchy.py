# SPDX-License-Identifier: AGPL-3.0-or-later
"""Framework linker: type hierarchy for polymorphic dispatch resolution.

Creates `dispatches_to` edges from interface/abstract class methods
to their concrete implementations, enabling polymorphic call resolution.

How It Works
------------
1. Build inheritance maps from inheritance-family edges (`extends`,
   `implements`, and e.g. Solidity `inherits` / Ruby `includes`), then
   close them transitively so a grandparent method reaches an override
   that skips the intermediate class
2. For each class/interface with subclasses or implementors:
   - Find methods on that class/interface
   - Find matching methods (same short name) in child classes
   - Create `dispatches_to` edges from parent method to child methods
3. Each edge keeps the flat 0.85 confidence; ranking adjustments live on
   `rank_score` (a 1/sqrt(N) fan-out dampener over the N overrides, and a
   fixed low score for test-file overrides) so wide interfaces and test
   doubles don't dominate centrality. `derived_from` names the inheritance
   edges along the path, not just the two endpoints
4. A protocol requirement also dispatches to each DEFAULT IMPLEMENTATION an
   extension of the protocol writes (Swift's `extension P { func f() {..} }`
   for `protocol P { func f() }`; `protocol_defaults` says which pairs),
   whether or not a type conforms, with the confidence and evidence of rule
   3 and its rank formula taken over the requirement's defaults alone (its
   edges to conforming types' implementations are counted apart);
   `derived_from` names the two ends and then the protocol both are placed
   under (where rule 3 names the inheritance edges), since no inheritance
   edge leads from a protocol to its extension. A call on a value of the
   protocol binds the requirement (the inherited-calls pass), and this edge
   reaches the default it may run

Use Case
--------
- Interface `UserService` with method `findUser()`
- Class `UserServiceImpl implements UserService` with `findUser()`
- When code calls `service.findUser()` (typed as UserService), we currently
  resolve to `UserService.findUser`. The `dispatches_to` edge shows that
  this call may actually execute `UserServiceImpl.findUser`.

Benefits
--------
- Helps navigate from interface to implementations
- Shows polymorphic targets for method calls
- Particularly valuable for DI-heavy codebases (Spring, ASP.NET, Angular)

Limitations
-----------
- Only works where some pass emits inheritance edges: `inheritance-linker`
  (e.g. Go struct embedding) or the analyzers listed in `depends_on`
- Dispatch through concrete `extends` is disabled for Go and Rust
  (`NO_VIRTUAL_EXTENDS_LANGUAGES`) unless the child or the parent is abstract
  (interface, trait, protocol); `implements` is unaffected
- C# and C++ are decided per METHOD instead (WI-digaj). C#: through a class
  parent a pair dispatches only when the child method carries `override`.
  C++: when the member is virtual in the parent or an ancestor (the class
  symbol's `virtual_members`, or a pure virtual's own `virtual` modifier), or
  the child declares it `override` / `final`. So `new` and plain name-hiding
  methods get no edge, and a concrete base's virtual/override pair does. A
  `static` method never dispatches in C#, Java, C++, Swift, Dart or WebIDL
  (`STATIC_BOUND_LANGUAGES`, plus the C++ class's `static_members`). A C++
  destructor pairs `~Base` with `~Derived`, the one override whose name
  differs, when a destructor is virtual in the parent or an ancestor. Where
  a C++ name is overloaded in the parent or the child, a parent overload pairs
  with the child's overload of the same parameter types (spelling normalized:
  qualifiers, top-level const), else with the one of the same count that no
  other parent overload claims, else with none (`_overloads_matched`). Not
  checked in Java, C#, Kotlin, Swift or Scala: overloads of one name with
  different signatures, which still pair
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Collection

from ..edge_types import (
    DISPATCH_ROLE_CONCRETE,
    inheritance_dispatch_role,
    is_inheritance_edge_record,
)
from ..construction import world_of
from ..ir import PASS_VERSION, AnalysisRun, Edge, NodeId, Symbol, make_pass_id
from ..paths import is_test_node
from ..protocol_defaults import default_implementations, is_protocol, is_requirement
from ..member_names import member_owner, member_short_name
from ..overload_arity import parameter_types
from ..symbol_kinds import is_abstract_type, type_like_kind_names
from ..type_visibility import dotted, module_keys
from ._generated_classes import generated_class_first
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerResult,
    register_linker,
)

if TYPE_CHECKING:
    pass

PASS_ID = make_pass_id("type-hierarchy-linker")


# WI-sukav A1: per-language gate for concrete-extends → virtual dispatch.
#
# Some languages model concrete inheritance/composition with an `extends`
# edge but do NOT use virtual dispatch through it.  For these languages,
# the type-hierarchy linker must NOT create dispatches_to edges from a
# parent's method to a child's same-named method via an `extends` edge,
# because there is no code path through which the parent's static type
# could land in the child's method.
#
# Languages WITHOUT virtual dispatch through `extends` (filtered):
#   - go     — struct embedding is composition; calling a method on the
#              embedded type always lands in the embedded type's method,
#              never the embedder's same-named shadow method.
#   - rust   — no inheritance; struct/trait are separate concepts.  Trait
#              dispatch flows through `implements` edges, which are
#              unaffected by this gate.
#
# C# and C++ are not in this set (WI-digaj): their analyzers record which
# members are virtual / overriding / static (C# per method, C++ per class), so
# the hop is admitted and the per-METHOD rule (:func:`_method_pair_dispatches`)
# decides instead.
#
# Languages WITH virtual dispatch through `extends` (default behavior):
# Java, Kotlin, Python, Ruby, Scala, Swift, and any analyzer not in the
# deny set.  Defaulting to allow keeps the linker conservative for
# analyzers we have not yet investigated.
#
# `implements` edges are unaffected — interface satisfaction is virtual
# dispatch in every language that has the concept.
NO_VIRTUAL_EXTENDS_LANGUAGES: frozenset[str] = frozenset({
    "go", "rust",
})

# WI-digaj: languages whose class symbols record, by member name, which
# members are ``virtual_members`` / ``override_members`` / ``static_members``
# (meta keys). C++ is the case that needs it: those keywords exist only on the
# in-class declaration, and an out-of-line definition (``int Square::area()``,
# usually in a ``.cc`` apart from the header) repeats none of them. A pair
# dispatches when the member is virtual in the parent or any of its
# ancestors, or the child declares it ``override`` / ``final``; never when it
# is static on either side.
DECLARED_VIRTUAL_LANGUAGES: frozenset[str] = frozenset({"cpp"})

#: Languages whose override of an OVERLOADED name is the one with the
#: parent's parameter types (:func:`_overloads_matched`), not every method of
#: the name. Java, C#, Kotlin, Swift and Scala overload too and record
#: parameter types, but are not in it.
OVERLOAD_MATCHED_LANGUAGES: frozenset[str] = frozenset({"cpp"})

# WI-digaj: languages whose analyzer records ``override`` on every overriding
# method. Through a CLASS parent (not an interface / trait / protocol, whose
# members are implemented without the keyword) a pair dispatches only when the
# child method carries it: a ``new`` method or a plain same-named one hides the
# parent's and is statically bound, and an abstract or virtual parent member
# is implemented WITH it (C# requires the keyword for both).
OVERRIDE_KEYWORD_LANGUAGES: frozenset[str] = frozenset({"csharp"})

# WI-digaj: languages where a ``static`` member is bound at compile time, so a
# same-named static in a subclass hides rather than overrides. Not universal:
# PHP's ``static::`` late static binding, JavaScript statics reached through
# ``this`` and Python classmethods all dispatch to the subclass, so the guard
# is per language. It reads the method's recorded modifiers, so it is exact
# where the producer records ``static`` (C#, Java) and inert where it does not
# (C++ member functions record none yet).
STATIC_BOUND_LANGUAGES: frozenset[str] = frozenset({
    "csharp", "java", "cpp", "swift", "dart", "webidl",
})


def _meta_names(symbol: Symbol | None, key: str) -> list[str]:
    """A per-class member-name list from ``symbol.meta`` (``[]`` when absent)."""
    if symbol is None or not symbol.meta:
        return []
    names = symbol.meta.get(key)
    return names if isinstance(names, list) else []


def _destructor_name(owner: Symbol) -> str:
    """The short name of ``owner``'s destructor: ``~Owner``."""
    return "~" + _get_method_short_name(owner.name.partition("<")[0])


def _is_destructor_of(method: Symbol, owner: Symbol) -> bool:
    """Whether ``method`` is ``~Owner``. A parse that lost a class's end puts
    another class's destructor in it."""
    return _get_method_short_name(method.name) == _destructor_name(owner)


def _method_pair_dispatches(
    parent_method: Symbol,
    parent_class: Symbol,
    override: Symbol,
    override_class: Symbol | None = None,
    virtual_in_ancestry: Callable[[str, str], bool] | None = None,
) -> bool:
    """Per-METHOD dispatch rule, applied after the per-hop gate (WI-digaj).

    The hop gate (:func:`_extends_admits_dispatch`) decides whether a type's
    methods can be reached through its parent at all; this decides it for one
    same-named pair, from the modifiers the producers record.
    ``virtual_in_ancestry(class_id, name)`` answers whether ``name`` is virtual
    in that class or any ancestor (C++'s implicit virtual).
    """
    language = override.language or parent_method.language
    if language in STATIC_BOUND_LANGUAGES and (
        "static" in (parent_method.modifiers or ())
        or "static" in (override.modifiers or ())
    ):
        return False
    if language in DECLARED_VIRTUAL_LANGUAGES:
        name = _get_method_short_name(parent_method.name)
        if name.startswith("~"):
            # ``~Derived() override`` overrides SOME base's destructor, which
            # need not be this one: only the parent's own side decides.
            return virtual_in_ancestry is not None and virtual_in_ancestry(parent_class.id, name)
        if name in _meta_names(parent_class, "static_members") or name in _meta_names(
            override_class, "static_members",
        ):
            return False
        return (
            # A pure virtual's own symbol carries the keyword (it is emitted
            # from the declaration); every other member is read off its class.
            "virtual" in (parent_method.modifiers or ())
            or (virtual_in_ancestry is not None
                and virtual_in_ancestry(parent_class.id, name))
            or name in _meta_names(override_class, "override_members")
        )
    if language in OVERRIDE_KEYWORD_LANGUAGES and not is_abstract_type(
        parent_class.kind, (),
    ):
        return "override" in (override.modifiers or ())
    return True


def _overloads_matched(
    parent_method: Symbol,
    parent_id: str,
    overrides: list[Symbol],
    class_of_method: Mapping[NodeId, str],
    named_methods: Callable[[str], dict[str, list[Symbol]] | None],
    types_of: Callable[[Symbol], tuple[str, ...] | None],
) -> list[Symbol]:
    """The ``overrides`` of ``parent_method`` that override THIS overload.

    Where the parent class and an override's class each have one parameter
    list for the name, the pair stands as found. Where either has more (an
    overloaded virtual, ``Trace(JS::Heap<JSObject*>*)`` beside
    ``Trace(JS::Heap<JS::Value>*)``), an override in a class is the one whose
    parameter types are the parent's (``parameter_types``, normalized); with
    none, the one method of that class with the parent's parameter count that
    no overload of the parent claims by type, when the parent has no other
    unclaimed overload of that count; else none of them.

    ``named_methods(class_id)``: the class's methods grouped by short name
    (``None`` for a class with none), and ``types_of``: a method's normalized
    parameter types, both kept by the caller for the whole run, so one call
    reads only the methods of the name: a class of P methods costs P, not
    P x P, and a pair costs the overloads of the name, not the child's
    methods.
    """
    name = _get_method_short_name(parent_method.name)
    parent_lists = {types_of(m) for m in (named_methods(parent_id) or {}).get(name, ())}
    wanted = types_of(parent_method)
    by_class: dict[str, list[Symbol]] = defaultdict(list)
    for override in overrides:
        by_class[class_of_method.get(override.id, "")].append(override)
    kept: set[str] = set()
    for class_id, found in by_class.items():
        named = named_methods(class_id)
        siblings = (found if named is None else named.get(name, [])) or found
        typed = {m.id: types_of(m) for m in siblings}
        if len(parent_lists) <= 1 and len(set(typed.values())) <= 1:
            kept.update(o.id for o in found)
            continue
        if wanted is None:
            continue
        same = [o.id for o in found if typed.get(o.id) == wanted]
        if not same:
            # Unclaimed by type on both sides, one of the count each.
            claimed = set(typed.values())
            counted = [
                m.id for m in siblings
                if typed[m.id] is not None and len(typed[m.id] or ()) == len(wanted)
                and typed[m.id] not in parent_lists
            ]
            rivals = [
                t for t in parent_lists
                if t is not None and len(t) == len(wanted) and t not in claimed
            ]
            same = counted if len(counted) == 1 and len(rivals) == 1 else []
        kept.update(same)
    return [o for o in overrides if o.id in kept]


def _extends_admits_dispatch(
    language: str | None,
    child_kind: str | None = None,
    child_modifiers: Sequence[str] | None = None,
    *,
    parent_kind: str | None = None,
    parent_modifiers: Sequence[str] | None = None,
) -> bool:
    """Return True if this `extends` hop implies virtual dispatch.

    A None or empty language is treated as default-allow (the conservative
    choice for unknown analyzers). Outside ``NO_VIRTUAL_EXTENDS_LANGUAGES``
    every hop is admitted.

    Inside the deny-list a hop is admitted when EITHER endpoint is an
    abstract type (``is_abstract_type``: interface / trait / protocol, or a
    type carrying the ``abstract`` modifier):

    * **child abstract** — interface-extends-interface. Callers of the parent
      interface's method dispatch to whatever concrete type satisfies the
      child. Both endpoints are abstract here, so this arm and the next agree.
      C# ``interface IB : IA`` and Go interface embedding reach this arm
      since WI-ruzid / WI-gutas: their analyzers record the bases and the
      inheritance linker emits the ``extends`` hop. Rust supertraits
      (``trait Solid: Shape``) still emit no edge.
    * **parent abstract** (WI-nizug) — an abstract-base hierarchy:
      ``class Square : public Shape`` (C++) or ``class Square : Shape`` (C#)
      with ``Shape`` abstract. The hop is ``extends: Square -> Shape`` and
      ``Square`` is concrete, so a child-only test could never pass. An
      abstract type cannot be instantiated; its methods are reached through
      a concrete descendant, which is exactly the dispatch this edge records.

    The parent arm is an approximation, not per-method truth. C# and C++ no
    longer reach this gate (WI-digaj): their producers record which members
    are virtual, overriding or static, and :func:`_method_pair_dispatches`
    decides each pair.

    ``parent_kind`` is None when the parent has no in-tree symbol (an
    unresolved external base), and then only the child is tested.
    """
    if not language:
        return True
    if language not in NO_VIRTUAL_EXTENDS_LANGUAGES:
        return True
    # Registry predicate, not the literal ``child_kind == "interface"`` this
    # replaced. Audit-findings 0018: that literal named ONE of the three
    # inherently-abstract kinds, so Rust `trait` and Swift `protocol` fell
    # outside a rule the neighbouring inheritance linker got right — and a
    # Swift protocol silently produced no dispatch at all while the equivalent
    # Java interface produced one. `abstract class` reaches this too, via the
    # modifier, which the literal could never express.
    return is_abstract_type(
        child_kind or "", child_modifiers or (),
    ) or is_abstract_type(parent_kind or "", parent_modifiers or ())


def build_inheritance_maps(
    symbols: list[Symbol],
    edges: list[Edge],
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Build inheritance maps from extends/implements edges.

    Per WI-sukav A1, `extends` edges from no-virtual-dispatch languages
    (``NO_VIRTUAL_EXTENDS_LANGUAGES``: Go, Rust) are filtered out of
    `parent_to_children` unless either endpoint is an abstract type, so the
    type-hierarchy linker does not create spurious dispatches_to edges
    from a parent's method to a child's shadow method.  `implements`
    edges are never filtered — interface dispatch is virtual in every
    language.

    Args:
        symbols: All symbols (for src-symbol language lookup)
        edges: All edges (to find extends/implements)

    Returns:
        Tuple of:
        - parent_to_children: class_id -> [child_class_ids] (from extends)
        - interface_to_impls: interface_id -> [implementing_class_ids] (from implements)
    """
    parent_to_children: dict[str, list[str]] = defaultdict(list)
    interface_to_impls: dict[str, list[str]] = defaultdict(list)
    for edge, is_concrete in admitted_inheritance_edges(symbols, edges):
        target = parent_to_children if is_concrete else interface_to_impls
        target[edge.dst].append(edge.src)
    return dict(parent_to_children), dict(interface_to_impls)


def admitted_inheritance_edges(
    symbols: list[Symbol],
    edges: list[Edge],
) -> Iterator[tuple[Edge, bool]]:
    """Yield ``(edge, is_concrete)`` for each inheritance edge the dispatch
    gate admits — the one place the gate is applied.

    Split out of :func:`build_inheritance_maps` so the linker can also record
    WHICH edge justified each hop (INV-rukor): the maps keep only the class
    ids, and a dispatch edge's ``derived_from`` needs the edge ids.
    """
    symbol_by_id: dict[str, Symbol] = {s.id: s for s in symbols}
    for edge in edges:
        # INV-nosoz: the family and its dispatch split come from the registry.
        # This loop used to branch on two string literals, so Solidity's
        # ``inherits`` (516 edges on openzeppelin-contracts) and Ruby's mixin
        # ``includes`` reached neither map and produced zero dispatch.
        role = inheritance_dispatch_role(
            edge.edge_type, evidence_type=edge.evidence_type,
        )
        if role is None:
            continue
        if role == DISPATCH_ROLE_CONCRETE:
            # edge: child --extends/inherits--> parent. Virtual dispatch
            # through concrete inheritance is language-dependent.
            child_sym = symbol_by_id.get(edge.src)
            parent_sym = symbol_by_id.get(edge.dst)
            if not _extends_admits_dispatch(
                child_sym.language if child_sym else None,
                child_sym.kind if child_sym else None,
                child_sym.modifiers if child_sym else None,
                parent_kind=parent_sym.kind if parent_sym else None,
                parent_modifiers=parent_sym.modifiers if parent_sym else None,
            ):
                continue
            yield edge, True
        else:
            # edge: impl --implements--> interface, or includer --includes-->
            # mixin module. Interface satisfaction and mixin inclusion are
            # virtual in every language, so no language gate applies.
            yield edge, False


def inheritance_paths_from(
    ancestor_id: str,
    one_hop: dict[str, list[str]],
    hop_edge: dict[tuple[str, str], str],
) -> Callable[[str], list[str]]:
    """The inheritance edge ids joining each descendant up to ``ancestor_id``,
    as a function of the descendant.

    Breadth-first over the one-hop ``parent -> [children]`` map, so a path is
    a SHORTEST one; under a diamond it is one justification among several, not
    all of them. Ordered from the descendant's own edge upward — the order a
    reader follows ("C implements I2, I2 extends I1, ...").
    ``hop_edge[(parent, child)]`` is the first admitted edge seen for that hop.

    The walk does not depend on the descendant: a class's predecessor is the
    parent that first reaches it, in an order fixed by the map alone, so one
    walk from the ancestor answers every descendant, and the linker makes it
    once per ancestor rather than once per dispatch edge. A descendant the
    walk does not reach (which the transitive closure the linker iterates
    rules out) has the path ``[]``.
    """
    predecessor: dict[str, str] = {}
    frontier = [ancestor_id]
    seen = {ancestor_id}
    while frontier:
        next_frontier: list[str] = []
        for parent in frontier:
            for child in one_hop.get(parent, ()):
                if child in seen:
                    continue
                seen.add(child)
                predecessor[child] = parent
                next_frontier.append(child)
        frontier = next_frontier

    def path_to(descendant_id: str) -> list[str]:
        if descendant_id not in predecessor:
            return []
        path: list[str] = []
        node = descendant_id
        while node != ancestor_id:
            parent = predecessor[node]
            path.append(hop_edge[(parent, node)])
            node = parent
        return path

    return path_to


def close_parent_to_children_transitively(
    parent_to_children: dict[str, list[str]],
) -> dict[str, list[str]]:
    """Return a parent_id -> [all transitive descendant ids] map.

    The input is a one-hop ``parent_id -> [direct child ids]`` map; the
    output replaces each value list with all transitively-reachable
    descendants (BFS) so that callers iterating override candidates can
    reach skip-level overrides — e.g. ``A.foo`` overridden only by
    ``Grandchild.foo`` when the intermediate ``Child`` doesn't override.

    Cycle protection: per-source visited set handles self-edges and
    diamonds without infinite-looping. Order is preserved relative to
    BFS traversal; duplicates are not introduced because a parent is
    enqueued at most once per source.

    WI-firuj: closes the type_hierarchy linker's skip-level dispatches_to
    gap. The fix lives at construction time so the iteration loop in
    ``link_type_hierarchy`` stays simple — get descendants, find methods,
    emit edges.

    The queue is read by index and is itself the result: every class
    dequeued is a descendant, in dequeue order, and ``pop(0)`` would move
    the rest of the queue at each step (quadratic in a wide hierarchy).
    """
    closed: dict[str, list[str]] = {}
    for source in parent_to_children:
        visited: set[str] = {source}
        queue: list[str] = list(parent_to_children.get(source, []))
        for first_hop in queue:
            visited.add(first_hop)
        position = 0
        while position < len(queue):
            current = queue[position]
            position += 1
            for grand in parent_to_children.get(current, ()):
                if grand in visited:
                    continue
                visited.add(grand)
                queue.append(grand)
        closed[source] = queue
    return closed


def _get_method_short_name(method_name: str) -> str:
    """Extract short method name from qualified name.

    Examples:
        "Animal.speak" -> "speak"
        "com.example.UserService.findUser" -> "findUser"
        "UserController#index" -> "index" (Ruby style)

    Args:
        method_name: Qualified method name

    Returns:
        Short method name (last component)
    """
    # INV-tihim: this hand-rolled `#`/`.` split knew nothing of `::`, so a
    # Rust `MyTrait::method` returned ITSELF as its short name and could
    # never name-match an implementor's `Square::area`. The vocabulary now
    # has one home.
    return member_short_name(method_name)


def _get_class_name_from_method(method_symbol: Symbol) -> str | None:
    """Extract class name from a method symbol.

    Looks for:
    1. meta.class field
    2. Qualified name before the method name

    Args:
        method_symbol: A method symbol

    Returns:
        Class name, or None if not determinable
    """
    # Check meta.class first
    if method_symbol.meta and "class" in method_symbol.meta:
        return method_symbol.meta["class"]

    # INV-tihim: same defect on the owner side — `::` was absent, so every
    # Rust member resolved to owner=None and this linker was structurally
    # incapable of firing for the language.
    return member_owner(method_symbol.name)


def _resolve_method_class_id(
    method_sym: Symbol,
    class_ids_by_name: dict[str, list[str]],
    class_symbols: dict[str, Symbol],
) -> str | None:
    """Resolve a method symbol to its actual containing class ID.

    When multiple classes share the same short name (common in Go where
    each package can define a type named ``Notifier``), this picks the
    class in the same file as the method.  For languages where methods
    and their class are defined in the same file (Python, Java, Ruby,
    Go — always same package, usually same file), same-file matching
    is the correct disambiguation.

    Within that file, the owner is the candidate whose span CONTAINS the
    method -- by position, never by name (INV-mozas). A Scala / Kotlin class
    and its companion ``object`` share a name AND a file; once ``object`` kinds
    were indexed (WI-kipol), "first same-file namesake" credited the class's
    methods to whichever was declared first, so an inherited call into the
    class found nothing (WI-vidof: gatling's ``LogFileParser``). When no
    candidate contains the method (an out-of-line definition), the first
    same-file namesake stands, as before.

    With no same-file class, the method's declared name decides: its type is
    the namesake declared under the method's own qualified name less the last
    segment, in the method's directory when several are. Only when no
    candidate matches that (a producer that records no qualified name) is it
    the first candidate, as before.
    """
    class_name = _get_class_name_from_method(method_sym)
    if not class_name:
        return None
    candidate_ids = class_ids_by_name.get(class_name, [])
    by_last_segment = not candidate_ids
    if by_last_segment:
        # An owner spelled WITH its namespace or outer class (a C++ member
        # defined out of class, ``zmq::socket_t::bind``): classes are indexed
        # by their own name, so the owner's last segment finds them and the
        # declared-name step below says which.
        candidate_ids = class_ids_by_name.get(member_short_name(class_name), [])
    if not candidate_ids:
        return None
    same_file = [
        cid for cid in candidate_ids
        if (csym := class_symbols.get(cid)) is not None and csym.path == method_sym.path
    ]
    mspan = method_sym.span
    enclosing = [
        (cid, cspan) for cid in same_file
        if (cspan := class_symbols[cid].span) is not None
        and mspan is not None and cspan.encloses(mspan)
    ]
    if enclosing:
        # The TIGHTEST encloser: a nested namesake owns its own members.
        return min(enclosing, key=lambda pair: pair[1].end_line - pair[1].start_line)[0]
    # Written inside no class of that name: a class an interface definition
    # generates stands for its forward declarations, one in this file included.
    candidate_ids = [c.id for c in generated_class_first(
        [class_symbols[cid] for cid in candidate_ids if cid in class_symbols],
        method_sym.path,
    )] or candidate_ids
    same_file = [cid for cid in same_file if cid in candidate_ids]
    if same_file:
        return same_file[0]
    # A method written outside its type's file (Go: any file of the package;
    # a partial class): the namesake whose DECLARED name is the method's own
    # less its last segment, and of those the one in the method's directory
    # when two packages share that name (two directories saying ``package
    # util``). Measured on caddy: "the first namesake in the run" gave
    # ``reverseproxy.Handler``'s methods to another package's ``Handler``.
    owner = dotted(method_sym.qualified_name or "").rpartition(".")[0]
    declared = [
        cid for cid in candidate_ids
        if owner and (csym := class_symbols.get(cid)) is not None
        and dotted(csym.qualified_name or "") == owner
    ]
    if declared:
        directory = module_keys(method_sym.path)[1]
        beside = [
            cid for cid in declared
            if directory in module_keys(class_symbols[cid].path)
        ]
        return (beside or declared)[0]
    if by_last_segment and len(candidate_ids) > 1:
        # Several classes of that last segment and none declared under the
        # owner the method spells: it belongs to none of them.
        return None
    # Fallback: first candidate (historical behavior for cross-file cases
    # where neither side records a declared name)
    return candidate_ids[0]


@dataclass
class _TypeHierarchyIndex:
    """Pre-built indexes for fast type hierarchy resolution.

    Built once in link_type_hierarchy and shared across all
    find_implementing_methods calls. Avoids rebuilding symbol_by_id
    and scanning all_symbols on every invocation.

    Methods are indexed by their resolved class ID (not name), so that
    multiple classes sharing a short name do not collide.

    See ``build_method_index`` (module-level) for the canonical
    constructor. The ``build`` classmethod is preserved as a thin
    delegate for in-module callers and any external code that pinned
    the original name before WI-gifar (PR-1 of INV-nilud) extracted
    the helper.
    """

    symbol_by_id: dict[str, Symbol]
    # short_method_name -> [(class_id, Symbol)]
    methods_by_short_name: dict[str, list[tuple[str, Symbol]]]

    @staticmethod
    def build(
        all_symbols: list[Symbol],
        class_ids_by_name: dict[str, list[str]],
        class_symbols: dict[str, Symbol],
    ) -> _TypeHierarchyIndex:
        """Delegate to module-level ``build_method_index`` (WI-gifar)."""
        return build_method_index(all_symbols, class_ids_by_name, class_symbols)


def build_method_index(
    all_symbols: list[Symbol],
    class_ids_by_name: dict[str, list[str]],
    class_symbols: dict[str, Symbol],
    kinds: Collection[str] = ("method",),
) -> _TypeHierarchyIndex:
    """Build a short-method-name -> [(class_id, Symbol)] index over methods.

    ``kinds``: the member kinds to index. Methods by default; the
    inherited-calls linker builds a second index over fields and properties
    with the same owner resolution, for a member that is invoked.

    Extracted from ``_TypeHierarchyIndex.build`` so the upcoming
    ``inherited_calls`` linker (priority=18, runs before
    ``type_hierarchy`` at priority=60) can share the same index
    construction without reaching for a private name or depending on
    ``type_hierarchy``'s execution. Both linkers call this helper
    independently. WI-gifar (PR-1 of INV-nilud).

    Args:
        all_symbols: All symbols in the analysis.
        class_ids_by_name: Multi-value short-class-name -> [class_id] map.
        class_symbols: Class-id -> Symbol map.
    """
    symbol_by_id: dict[str, Symbol] = {s.id: s for s in all_symbols}
    methods_by_short_name: dict[str, list[tuple[str, Symbol]]] = {}
    for sym in all_symbols:
        if sym.kind not in kinds:
            continue
        short_method_name = _get_method_short_name(sym.name)
        class_id = _resolve_method_class_id(
            sym, class_ids_by_name, class_symbols,
        )
        if class_id is not None:
            methods_by_short_name.setdefault(short_method_name, []).append(
                (class_id, sym)
            )
    return _TypeHierarchyIndex(
        symbol_by_id=symbol_by_id,
        methods_by_short_name=methods_by_short_name,
    )


def find_implementing_methods(
    parent_method: Symbol,
    parent_class: Symbol,
    parent_to_children: dict[str, list[str]],
    all_symbols: list[Symbol],
    index: _TypeHierarchyIndex | None = None,
) -> list[Symbol]:
    """Find methods in child classes that override a parent method.

    Args:
        parent_method: Method to find overrides for
        parent_class: Class containing the method
        parent_to_children: Map of class_id -> [child_class_ids]
        all_symbols: All symbols to search through
        index: Pre-built index for fast resolution. When provided,
            avoids O(N) linear scans and per-call dict rebuilds.

    Returns:
        List of method symbols that override the parent method
    """
    # Get short method name
    method_short_name = _get_method_short_name(parent_method.name)

    # Get child class IDs
    child_class_ids = parent_to_children.get(parent_class.id, [])
    if not child_class_ids:
        return []

    # Use pre-built index when available
    if index is not None:
        return _find_implementing_methods_indexed(
            method_short_name, child_class_ids, index
        )

    # Legacy fallback for direct callers without index
    return _find_implementing_methods_scan(  # pragma: no cover
        method_short_name, child_class_ids, all_symbols
    )


def _find_implementing_methods_indexed(
    method_short_name: str,
    child_class_ids: list[str],
    index: _TypeHierarchyIndex,
) -> list[Symbol]:
    """Find overriding methods using pre-built indexes.

    Filters by class *ID*, not class name.  This prevents false positives
    when multiple classes share the same short name — e.g., Go packages
    each defining a struct named ``Notifier`` must not cross-dispatch.
    """
    child_id_set = set(child_class_ids)
    candidates = index.methods_by_short_name.get(method_short_name, [])
    return [sym for class_id, sym in candidates
            if class_id in child_id_set]


def _find_implementing_methods_scan(
    method_short_name: str,
    child_class_ids: list[str],
    all_symbols: list[Symbol],
) -> list[Symbol]:  # pragma: no cover
    """Legacy linear-scan fallback for finding implementing methods."""
    symbol_by_id: dict[str, Symbol] = {s.id: s for s in all_symbols}

    child_class_names = set()
    for child_id in child_class_ids:
        child_sym = symbol_by_id.get(child_id)
        if child_sym:
            child_class_names.add(child_sym.name)

    overrides = []
    for sym in all_symbols:
        if sym.kind != "method":
            continue
        sym_short_name = _get_method_short_name(sym.name)
        if sym_short_name != method_short_name:
            continue
        sym_class_name = _get_class_name_from_method(sym)
        if sym_class_name and sym_class_name in child_class_names:
            overrides.append(sym)
    return overrides


def link_type_hierarchy(ctx: LinkerContext) -> LinkerResult:
    """Create dispatches_to edges for polymorphic method dispatch.

    This linker:
    1. Builds inheritance maps from extends/implements edges
    2. For each method on a class/interface that has children:
       - Finds matching methods in child classes
       - Creates dispatches_to edges from parent to child methods

    Args:
        ctx: LinkerContext with symbols and edges

    Returns:
        LinkerResult with new dispatches_to edges
    """
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    # Build inheritance maps
    parent_to_children, interface_to_impls = build_inheritance_maps(
        ctx.symbols, ctx.edges
    )

    # Combine both maps - we treat extends and implements the same way.
    # WI-firuj: close the combined map transitively so a parent reaches
    # its skip-level overrides. Without this, when ``Grandparent.foo``
    # is overridden only in ``Grandchild`` (intermediate ``Parent``
    # doesn't override), the edge ``Grandparent.foo → Grandchild.foo``
    # is never emitted because ``Grandchild`` is not in
    # ``parent_to_children[Grandparent]``.
    #
    # INV-nosoz: MERGE the two maps, do not ``update()`` one over the other.
    # ``dict.update`` REPLACES the value for a shared key, so a type that is
    # both extended (``interface Solid extends Shape``) and implemented
    # (``class Box implements Shape``) lost one whole set of children. Latent
    # rather than observed — three measured repositories (openzeppelin-
    # contracts, postal, sherpa-onnx) emit zero ``implements`` edges between
    # them, so no overlapping key was seen live — but widening the family
    # here raises the odds of a shared key, so it is closed alongside the
    # change that makes it reachable.
    one_hop_parents_to_children: dict[str, list[str]] = {}
    for source_map in (parent_to_children, interface_to_impls):
        for key, children in source_map.items():
            bucket = one_hop_parents_to_children.setdefault(key, [])
            bucket.extend(c for c in children if c not in bucket)
    # INV-rukor: which admitted edge justified each hop, so a dispatch edge can
    # name the inheritance path it was derived from rather than restating its
    # own two endpoints (342 of 342 did, with 259 extends/implements edges in
    # the same graph going unnamed).
    hop_edge: dict[tuple[str, str], str] = {}
    for inh_edge, _concrete in admitted_inheritance_edges(ctx.symbols, ctx.edges):
        hop_edge.setdefault((inh_edge.dst, inh_edge.src), inh_edge.id)
    all_parents_to_children = close_parent_to_children_transitively(
        one_hop_parents_to_children,
    )

    # A protocol requirement dispatches to its default implementations
    # whether or not anything conforms (WI-volul).
    default_edges = _requirement_default_edges(ctx, run)

    if not all_parents_to_children:
        # No inheritance relationships, nothing more to do
        return LinkerResult(edges=default_edges, run=run)

    # Build index of class/interface/struct/trait symbols by ID and
    # multi-valued by name.  Name collisions are common in Go (multiple
    # packages defining the same short type name like ``Notifier``), so we
    # track all candidates and disambiguate methods by file path.
    # Struct and trait are included to match the inheritance linker's
    # broader definition of "type with methods".
    #
    # INV-nosoz: an endpoint of an inheritance edge counts as a dispatchable
    # type even when its ``kind`` is not type-like. Ruby's mixin target is
    # ``kind="module"``, which is deliberately NOT in ``type_like_kind_names()``
    # — Python and Go modules carry the same kind and are not types, so
    # widening the kind registry would silently widen every predicate built on
    # it. The edge is the better evidence: a producer that emitted
    # ``Square --includes--> Greet`` with mixin evidence has already asserted
    # that both ends participate in method resolution, and re-deriving that
    # from the kind slot is a second opinion that disagreed. Endpoints with no
    # contained methods contribute nothing downstream, so this widens the
    # candidate set without widening the output.
    inheritance_endpoints: set[str] = set()
    for e in ctx.edges:
        if is_inheritance_edge_record(e):
            inheritance_endpoints.add(e.src)
            inheritance_endpoints.add(e.dst)
    class_symbols: dict[str, Symbol] = {
        s.id: s for s in ctx.symbols
        if s.kind in type_like_kind_names() or s.id in inheritance_endpoints
    }
    class_ids_by_name: dict[str, list[str]] = defaultdict(list)
    for cid, csym in class_symbols.items():
        class_ids_by_name[csym.name].append(cid)

    # Build index of methods by their actual containing class ID.
    # Each method is assigned to the class in the same file (preferred),
    # falling back to the first candidate with a matching name.
    methods_by_class: dict[str, list[Symbol]] = defaultdict(list)
    for sym in ctx.symbols:
        if sym.kind != "method":
            continue
        class_id = _resolve_method_class_id(
            sym, class_ids_by_name, class_symbols,
        )
        if class_id is not None:
            methods_by_class[class_id].append(sym)

    # Build shared index once for find_implementing_methods
    hierarchy_index = _TypeHierarchyIndex.build(
        ctx.symbols, class_ids_by_name, class_symbols,
    )
    class_of_method = {
        sym.id: class_id
        for candidates in hierarchy_index.methods_by_short_name.values()
        for class_id, sym in candidates
    }

    # WI-digaj: C++'s implicit virtual. A member is virtual in a class when
    # that class or any ancestor declares it so: the classes a name is
    # virtual in are those that declare it and all their descendants, found
    # once per name from the declaring classes down the one-hop map (every
    # pair of the run asks it of a parent class, and a walk up the ancestry
    # per pair cost a deep chain its depth per pair). A destructor is
    # virtual when any destructor is declared so, so all of them share the
    # name ``~``.
    def virtual_key(name: str) -> str:
        return "~" if name.startswith("~") else name

    declared_virtual: dict[str, list[str]] = defaultdict(list)
    for class_id, class_symbol in class_symbols.items():
        for key in dict.fromkeys(
            virtual_key(n) for n in _meta_names(class_symbol, "virtual_members")
            if isinstance(n, str)
        ):
            declared_virtual[key].append(class_id)
    virtual_in: dict[str, set[str]] = {}

    def virtual_in_ancestry(class_id: str, name: str) -> bool:
        key = virtual_key(name)
        reached = virtual_in.get(key)
        if reached is None:
            reached = virtual_in[key] = set()
            stack = list(declared_virtual.get(key, ()))
            while stack:
                current = stack.pop()
                if current in reached:
                    continue
                reached.add(current)
                stack.extend(one_hop_parents_to_children.get(current, ()))
        return class_id in reached

    # Each class's methods by short name, and each method's normalized
    # parameter types: read once for the run, as the overload matching and
    # the destructor pairing ask them for every parent method.
    by_name_of_class: dict[str, dict[str, list[Symbol]]] = {}
    types_by_method: dict[int, tuple[str, ...] | None] = {}

    def named_methods(class_id: str) -> dict[str, list[Symbol]] | None:
        found = by_name_of_class.get(class_id)
        if found is None:
            if class_id not in methods_by_class:
                return None
            found = by_name_of_class[class_id] = {}
            for method in methods_by_class[class_id]:
                found.setdefault(_get_method_short_name(method.name), []).append(method)
        return found

    def types_of(method: Symbol) -> tuple[str, ...] | None:
        # Keyed by the object: two input symbols may share an id.
        key = id(method)
        if key not in types_by_method:
            types_by_method[key] = parameter_types(method, normalized=True)
        return types_by_method[key]

    # A parent method's overrides are the holders of its short name whose
    # class is a descendant, in the order the index holds them
    # (``_find_implementing_methods_indexed``). A common name has holders
    # all over the run, so reading every holder for every parent method is
    # (parents) x (holders): each name's holders are grouped by class, with
    # their position, once, and a parent with fewer descendants than holders
    # gathers its descendants' and sorts them back into holder order.
    held_by_class: dict[str, dict[str, list[tuple[int, Symbol]]]] = {}

    def implementing(name: str, descendants: list[str], among: set[str]) -> list[Symbol]:
        holders = hierarchy_index.methods_by_short_name.get(name, [])
        if len(descendants) >= len(holders):
            return _find_implementing_methods_indexed(name, descendants, hierarchy_index)
        by_class = held_by_class.get(name)
        if by_class is None:
            by_class = held_by_class[name] = {}
            for position, (class_id, sym) in enumerate(holders):
                by_class.setdefault(class_id, []).append((position, sym))
        found = [held for class_id in among for held in by_class.get(class_id, ())]
        found.sort(key=lambda held: held[0])
        return [sym for _, sym in found]

    # Create dispatches_to edges
    new_edges: list[Edge] = []
    seen_pairs: set[tuple[str, str]] = set()

    for parent_id, child_ids in all_parents_to_children.items():
        parent_class = class_symbols.get(parent_id)
        if not parent_class:  # pragma: no cover - defensive for malformed inheritance
            continue
        # The paths to this parent's descendants, walked at its first edge.
        paths_to: Callable[[str], list[str]] | None = None

        # Get methods on this parent class
        parent_methods = methods_by_class.get(parent_id, [])
        descendant_set = set(child_ids)

        for parent_method in parent_methods:
            # find_implementing_methods with the index, read per name.
            overrides = implementing(
                _get_method_short_name(parent_method.name), child_ids, descendant_set,
            ) if child_ids else []
            if (
                parent_class.language in DECLARED_VIRTUAL_LANGUAGES
                and _get_method_short_name(parent_method.name).startswith("~")
            ):
                # ``delete`` of a ``Base*`` runs ``~Derived`` through a virtual
                # ``~Base``: the two names differ.
                overrides = [
                    m for child in child_ids if child in class_symbols
                    for m in (named_methods(child) or {}).get(
                        _destructor_name(class_symbols[child]), (),
                    )
                ] if _is_destructor_of(parent_method, parent_class) else []
            elif parent_class.language in OVERLOAD_MATCHED_LANGUAGES:
                overrides = _overloads_matched(
                    parent_method, parent_id, overrides, class_of_method, named_methods,
                    types_of,
                )

            # ADR-0039 ruling 3 (WI-botif): the 1/sqrt(N) fan-out dampener
            # (WI-kabom) is a RANKING adjustment, not detection reliability —
            # a dispatch to an override is a real relationship (0.85) however
            # many siblings exist. Interfaces with many implementors create N
            # edges per method; without the dampener they dominate ranking and
            # pollute reverse slices. So the dampener moves INTACT to
            # ``rank_score`` (the ranking filter keys on it), while published
            # ``confidence`` derives the flat in-band 0.85 base. Matches the
            # precedent in symbol_resolution.py for ambiguous lookups.
            num_overrides = len(overrides)

            for override in overrides:
                # Skip self-dispatch: a method cannot dispatch to itself.
                # The class-ID filter in _find_implementing_methods_indexed
                # already prevents this in normal flow; this guard only
                # fires for malformed data (e.g., a class with an extends
                # edge to itself), so it is not exercised by tests.
                if override.id == parent_method.id:  # pragma: no cover
                    continue
                # Avoid duplicate edges (defensive - the index lists each
                # method symbol once, so a pair repeats only on duplicated
                # input symbols)
                pair = (parent_method.id, override.id)
                if pair in seen_pairs:  # pragma: no cover - defensive for edge cases
                    continue
                seen_pairs.add(pair)
                if not _method_pair_dispatches(
                    parent_method, parent_class, override,
                    class_symbols.get(class_of_method[override.id]),
                    virtual_in_ancestry,
                ):
                    continue

                # Test-file override RANKING penalty (WI-supok) — also ADR-0039
                # ruling 3: test overrides (e.g. TestImpl.method → base.method)
                # inflate centrality and pollute reverse slices, so the penalty
                # relocates to ``rank_score`` alongside the fan-out dampener,
                # leaving detection confidence at the derived in-band base.
                rank = _dispatch_rank(override, num_overrides)
                if paths_to is None:
                    paths_to = inheritance_paths_from(
                        parent_id, one_hop_parents_to_children, hop_edge,
                    )

                edge = Edge.create(
                    src=parent_method.id,
                    dst=override.id,
                    edge_type="dispatches_to",
                    line=parent_method.span.start_line if parent_method.span else 0,
                    # confidence omitted -> derives the in-band 0.85 type_hierarchy
                    # base (confidence_source=evidence_derived); the dampened/
                    # penalized ranking value lives on rank_score.
                    rank_score=rank,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="type_hierarchy",
                    derived_from=[
                        parent_method.id, override.id,
                        *paths_to(class_of_method[override.id]),
                    ],
                )
                new_edges.append(edge)

    return LinkerResult(edges=default_edges + new_edges, run=run)


def _dispatch_rank(target: Symbol, fan_out: int) -> float:
    """A ``dispatches_to`` edge's ``rank_score`` (ADR-0039 ruling 3): the
    1/sqrt(N) fan-out dampener over a method's N targets, and a fixed low
    score for a target in a test file."""
    if target.path and is_test_node(target.path, target.meta):
        return 0.30
    return 0.85 / math.sqrt(max(1, fan_out))


def _requirement_default_edges(ctx: LinkerContext, run: AnalysisRun) -> list[Edge]:
    """A ``dispatches_to`` edge from each protocol requirement to each of
    its default implementations (``protocol_defaults``; Swift's
    ``extension P { func f() { .. } }`` for ``protocol P { func f() }``),
    with the conventions of the edges to a conforming type's
    implementations: confidence derived (0.85), evidence ``type_hierarchy``,
    the dampened rank. A requirement with several defaults (two
    conditional extensions) gets one edge to each. ``derived_from`` names
    the two ends: no inheritance edge leads from a protocol to its
    extension.

    A call on a value of the protocol binds the requirement (the
    inherited-calls pass); this edge is how a reader walking calls reaches
    the default it may run."""
    protocols: dict[tuple[str, str], list[Symbol]] = defaultdict(list)
    for symbol in ctx.symbols:
        if is_protocol(symbol):
            protocols[(symbol.language or "", symbol.name)].append(symbol)
    if not protocols:
        return []
    methods: dict[tuple[str, str], list[Symbol]] = defaultdict(list)
    for symbol in ctx.symbols:
        if symbol.kind == "method":
            methods[(symbol.language or "", symbol.name)].append(symbol)
    worlds = {
        language: world_of(ctx.symbols, ctx.import_scopes, language, type_like_kind_names())
        for language in sorted({language for language, _ in protocols})
    }
    edges: list[Edge] = []
    for (language, name), members in sorted(methods.items()):
        for protocol in protocols.get((language, name.rpartition(".")[0]), ()):
            for requirement in members:
                if not is_requirement(requirement, protocol):
                    continue
                defaults = default_implementations(
                    requirement, protocol, members, worlds[language],
                )
                for default in defaults:
                    edges.append(Edge.create(
                        src=requirement.id,
                        dst=default.id,
                        edge_type="dispatches_to",
                        line=requirement.span.start_line if requirement.span else 0,
                        rank_score=_dispatch_rank(default, len(defaults)),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        evidence_type="type_hierarchy",
                        derived_from=[requirement.id, default.id, protocol.id],
                    ))
    return edges


# Register the linker
@register_linker(
    "type-hierarchy-linker",
    priority=60,  # Run after analyzers, before final cleanup
    description="Creates dispatches_to edges for polymorphic method dispatch",
    activation=LinkerActivation(always=True),  # Run on all codebases
    # CNF: the passes that produce the extends/implements EDGES this linker
    # indexes (WI-rasal; 10 surveys falsified the previous list, all Go repos).
    #
    # The old list said where polymorphic dispatch is "meaningful" — a language
    # property. This linker never looks at a language: it builds its inheritance
    # map out of edges, whose language-agnostic producer is
    # ``inheritance-linker`` (hence the pass id at the head of the clause), plus
    # the analyzers that emit ``extends``/``implements`` themselves. That is why
    # Go repos falsified it — ``go`` is not and need not be in this list, since
    # inheritance-linker turns Go struct embedding into the edges. ``dart``
    # labels its own edges from the clause a base is written in (WI-lahub):
    # Dart has no interface kind, so only the clause separates extends from
    # implements, and inheritance-linker's label is keyed on the target's kind.
    #
    # ``elixir`` emits ``implements`` (module -> behaviour, WI-vitas) but this
    # linker builds no dispatch from it: an Elixir function is ``kind
    # "function"``, never ``"method"``, so the analyzer emits the
    # callback -> implementation ``dispatches_to`` itself. Declared because the
    # clause names who produces the edges indexed here, not who gains from them.
    #
    # ``kotlin`` emits both labels itself (``_extract_inheritance_edges``,
    # from a function-local ``edge_type`` ternary). It was missing because the
    # producer-set gate counted only a LITERAL ``edge_type=`` keyword; reading
    # it with the registry gate's classifier found it (WI-nakur).
    depends_on=[
        [
            "inheritance-linker", "blade", "dart", "elixir", "haskell", "java",
            "javascript", "kotlin", "python", "ruby", "rust", "rust_analyzer",
            "scip_java", "scip_python", "scip_typescript", "twig", "vhdl",
            "webidl",
        ],
    ],
)
def _link_type_hierarchy_entry(ctx: LinkerContext) -> LinkerResult:
    """Entry point for type hierarchy linker."""
    return link_type_hierarchy(ctx)
