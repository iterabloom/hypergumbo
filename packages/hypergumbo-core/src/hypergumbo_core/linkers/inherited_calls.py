# SPDX-License-Identifier: AGPL-3.0-or-later
"""Infrastructure linker: inherited-call resolution via ancestor walking.

Why a linker
------------
Resolving a call against a class's ancestors is the same walk in every
language; only the MRO order differs. Done per analyzer, it is duplicated
where it exists and silently missing everywhere else, so per ADR-3bbb it
lives here, in one Tier-2 Infrastructure linker at the same layer as
``inheritance.py``, serving every analyzer that stamps the hints below.
(history: INV-nilud, WI-puluf)

Three Sites
-----------
The linker dispatches per unresolved-call edge by which hint(s)
``make_unresolved_edge`` attached to ``Edge.meta``, in specificity order:

- **Site 3** (``inherited_field_receiver`` + ``enclosing_class``):
  ``field.method()`` where ``field`` is declared on an ancestor of
  ``enclosing_class``. The linker walks ``extends``/``implements``/
  ``inherits``/``includes`` edges from the enclosing class, consults each parent
  symbol's ``meta["fields"]`` (``{field: type_name}``, populated by the
  Java and Python analyzers) for a matching field name, looks up the
  field's type as a class symbol, and resolves the method on that type's
  MRO. Emits a ``receiver_type`` bind at confidence 0.80. For Python the parent
  walk follows the C3 linearization (WI-rarab), so a field name declared
  at two depths with divergent types takes the MRO-earlier declaration,
  as Python's attribute lookup does; other languages walk insertion-order
  BFS.

- **Site 2** (``receiver_type_hint``): ``var.method()`` where the
  analyzer inferred ``var``'s type. Resolution:
  (1) direct method on the type → confidence 0.85;
  (2) MRO walk on the type → confidence 0.70.
  A method on neither leaves the CALL unresolved; for Java
  (``_SITE2_TYPE_USE_LANGS``) step (3) adds a ``uses`` edge from the caller
  to the type (at 0.70, with no resolution mark): the caller depends on
  the type, which is not the callee. It must not be a ``calls`` edge: such a
  call targets a method inherited from an external base (``getMessage``,
  ``getClass``, an ``InputStream`` subclass's ``read``) or an in-repo method
  the walk missed, and a ``calls`` edge to the type would hand
  ``method_call_recovery`` a class hint that binds ``...builder().build()``
  to an unrelated ``Builder.build``. (history: WI-jomik)

- **Site 1** (``enclosing_class`` only): bare or ``this.method()`` call.
  Walks the enclosing class's MRO via the registered per-language
  walker. Emits an ``own_type`` bind at 0.90.

Every edge the three Sites make has ``evidence_type="ast_call"``: the pathway
is a call expression. A construction bound by name (``new Conn()``) carries
``ast_new``, and a function bound through its imported name carries
``ast_call_direct``. WHICH site bound it is the resolution mark
(``Edge.resolved_by``: ``own_type`` for Site 1, ``receiver_type`` or
``qualified`` for Sites 2 and 3) and the confidence above. A per-Site
evidence type would say the same thing a second time, so there is none.
(history: ADR-0064, open question 3)

Each unresolved edge produces at most one resolved edge from the three
Sites. A call by imported name in a file compiled once per build (a Clojure
``.cljc`` file) gets one edge per declaration its builds bind; two builds
that bind the same declaration give one edge. Site 3 takes priority
when both ``enclosing_class`` and
``inherited_field_receiver`` are present; Site 3 finding nothing does
NOT fall through to Site 1 (the call shape is structurally
``field.method``, not bare).

A stub its analyzer marks ``call_construct="constructor"`` (Ruby's ``X.new``
whose ``initialize`` an ancestor declares) passes the mark on: each ``calls``
edge it is answered with carries it, unless that edge states a call construct
of its own (``_carrying_the_construction_mark``).

Priority + ordering
-------------------
Registered at ``priority=18``, between ``inheritance`` (15, produces the
extends/implements/includes edges this linker walks) and
``type_hierarchy`` (60, the next caller of ``build_method_index``). The
linker only emits NEW edges; it never mutates existing ones.

Per-language MRO walkers
------------------------
The dispatch table is hardcoded (YAML / decorator hooks would be ceremony
for static language semantics):

- ``_walk_insertion_order``: Ruby, Groovy, Go, Rust, C++. BFS through
  inheritance edges in declaration order. Per-source visited set guards
  against cycles.
- ``_walk_single_then_interfaces``: Java, Kotlin, PHP, JavaScript,
  TypeScript, C#, Objective-C. Single superclass (``extends``) walked
  before interfaces (``implements``/``includes``) via edge-type priority.
- ``_walk_c3`` (Python): true C3 linearization over the in-tree
  ``extends`` chain. Python's MRO is C3, not insertion-order BFS — the two
  diverge on uneven-depth diamonds, where BFS picks the wrong ancestor.
  Registered for ``python`` only; deliberately NOT added to
  ``_LEGACY_SITE2_LANGS`` (Python keeps the strict Site-2 collision guard).
- ``_walk_linearization`` (Scala): right-to-left BFS approximating Scala
  trait linearization (``extends B with T1 with T2`` → ``C, T2, T1, B``;
  rightmost mixin wins, superclass last).
- ``_walk_left_to_right`` (Swift): left-to-right pre-order DFS (single
  superclass chain, then protocol extensions in declaration order).
- ``_walk_mixins_then_superclass`` (Dart): the class, then its ``with``
  mixins (``includes``) right to left, since the last mixin applied
  overrides the earlier ones, then the superclass (``extends``) and its
  chain the same way. ``implements`` supplies no implementation and is not
  walked.

The Scala and Swift analyzers stamp ``receiver_type_hint``, so Site-2
resolves a method directly on the typed receiver for them; their walkers
add the ancestor-chain step. External-base shadowing (INV-guviv) is guarded
for Python only — at Site-1, Site-2 and Site-3; the other walkers see only
in-tree ancestors and share that limitation unguarded.

The analyzer must opt in by emitting the hint. Without a registered walker
for the source language, Site-2 still resolves a method directly on the
typed receiver (its step 1); only the ancestor-chain steps need a walker.

Every walk leaves out an ancestor the inheritance linker guessed
(``_build_typed_inheritance_index``: an edge marked ``disambiguation_fallback``
whose namesakes are different types, not declarations of one type):
unresolved beats a guess. Where the stub records ``argument_count``, the
method index is first narrowed to the overloads that take that many
arguments with the least help (a parameter per argument, before a default,
before a variadic; ``_admitting`` via ``overload_arity.best_by_arity``), so
a type whose overloads all refuse the count hands the walk on to its
ancestors. The run's index is read by class (``_RunMethods``: a name's
holders grouped once per run) and the narrowing is a view that narrows a
class when the walk first asks of it (``_Narrowed``), so a call costs the
classes it visits, not every class holding the name. Where the stub also states its arguments (``meta["arguments"]``,
:mod:`hypergumbo_core.arguments`), a type's overloads still several are
narrowed by them (``overload_arity.best_by_arguments`` judged by
``argument_fit`` in the world :class:`ArgumentTypes` gives it: each written
type read from its own side's place, the inheritance index for ancestors);
an argument stated by its origin is typed as a receiver's origin is
(below), only when the stated types leave a tie. The same step narrows the
overloads the declared-name step and a construction's initializer choose
among (a construction's initializer through
``construction.chosen_initializer``). In Swift the call's labels and the
members' modifiers screen the candidates BEFORE the count
(:class:`_Narrowing`): an overload the labels
cannot bind (``argument_fit.bindings``) or the call cannot reach
(``overload_arity.reaches``: a type member from a call on a value, an
instance member from a call on the type, a ``fileprivate`` member from
another file) is dropped, so the count never prefers an overload taking it
exactly with the wrong labels. Overloads still several are a TIE in a language whose overloads are
chosen by their parameters' types (``argument_fit.judges``: Java, Kotlin,
C#, Swift, Scala): the call stays unresolved and the linker reports them
(``LinkerResult.refused``; the registry states them on the stub as
``candidates``), from every site (ADR-0064 ruling 4; INV-jutog). One
exception, in Swift: when the walk started at a protocol (the receiver's
static type, or the type a bare call is written in) and the tie, found on a
protocol, is one requirement of it and that requirement's default
implementations (``protocol_defaults.requirement_standing_for``), the
requirement stands for the tie and the Site's edge is drawn to it. A walk
from a concrete type keeps the tie: there Swift runs a default. C++
overloads are chosen by their parameters' types too, which this linker
does not judge: there, overloads the count leaves several of are a tie when
they declare different parameter types (``_a_tie``; one qualified name with
one parameter list is one callable, declared and defined, or written once
per ``#if`` branch). Elsewhere the walkers keep the one the index lists last and the declared-name step
the first by position, with one exception: a ``calls`` stub whose analyzer
already left the call tied among the overloads of ONE callable
(``candidates`` of one qualified name at any of its call sites,
``candidates.tied_callables``; C++'s own-class members and file-local
functions) is not answered here at all. The analyzer said which callable
the call runs, and this linker has nothing it lacked: the preference for an
overload that needs no default is Java's, C#'s and Kotlin's rule and not
C++'s, a pick by position would undo the refusal, and a walk by the class's
NAME can reach a namesake class of another file, which the list rules out.
The stub's own list stands; nothing is reported. Of several declarations of one type, one in a source file is
asked before one in a header, and, where the call shows whether it names a
value of the type or the type itself, a class before or after its
companion singleton (``_definitions_first``).

In C++ a walk, from the enclosing type or from a receiver's, ends at a class
that DECLARES the name (``_cpp_classes.declared_member_names``) and has no method of it
in the run: the name hides every base's, and the call stays unresolved, with no
function of the name outside the class taken for it either (:class:`_Hidden`).

Language scoping (INV-milud)
----------------------------
``class_ids_by_name`` is a language-AGNOSTIC short-name index — a Python
``Handler`` and a Java ``Handler`` collide on the same key. But MRO /
typed-receiver dispatch never crosses a language boundary (cross-language
edges are the FFI/bridge linkers' job), so every place a Site turns a
receiver / enclosing-class / field-type NAME into candidate class ids goes
through ``_same_language_class_ids``, which restricts the candidates to the
call's own language (``type_visibility.call_language``, under which
JavaScript, TypeScript, Vue and Svelte are one). This is one chokepoint (not
a per-Site sweep) and it closes two failures at once: a confidently-wrong
cross-language ``calls`` edge (the Java legacy-permissive Site-2 skips the
same-name ambiguity guard and would otherwise bind to a foreign namesake),
and a false-negative where a foreign namesake inflates the strict
``len(...) > 1`` ambiguity count and suppresses a legitimate same-language
resolution.

Same-name ambiguity guards and class-id hints (INV-fahub, WI-supat)
-------------------------------------------------------------------
Name hints under-determine the class when two same-language classes share a
short name. On the name path, Site-2 refuses such a collision for every
language outside ``_LEGACY_SITE2_LANGS`` (Java). At Site-1 and Site-3 the
guard is limited to ``_SITE1_STRICT_LANGS`` (Python only): Python's module
namespaces make same-name classes distinct, while in Ruby they are one
reopened class, and guarding there would drop the Ruby ``X.new`` ->
inherited ``#initialize`` resolution. Site-3 applies the guard twice, to the
enclosing class and to the field's type name.

A refusal by one of these guards says what it was among, as a tie does
(ADR-0064 rulings 4 and 5): the Site walks from EACH of the same-named
classes as it would from one (the same walker over the same narrowed
method index, so the argument count and stated arguments apply; for Site 3
the field looked up from each enclosing class, its type, and the method on
that type) and returns the distinct callables found
(:class:`_NameUnsettled`; a member of a judged overload tie stands for the
whole tie). Two or more are reported in ``LinkerResult.refused`` for a stub
this linker leaves open and has not refused already; fewer is no tie and
reports nothing. No edge is drawn from them. A producing call of a receiver
origin, answered on a scratch ledger, records none: two namesakes' methods
of one qualified name there would read as one callable's overloads and
type the receiver.

To recover the recall the guard gives up, a producer can attach concrete
class ids next to the names: ``enclosing_class_id`` (an exact lexical
method-to-class map) and ``receiver_type_id`` (stamped only when the type's
short name is unique within the file) on the edge meta, and
``meta["field_type_ids"]`` (``{field: class_id}``) on the parent class
symbol for Site-3. The Python analyzer stamps all three; the Scala and
JavaScript/TypeScript analyzers stamp ``enclosing_class_id``. The Java
analyzer stamps ``enclosing_class_id`` only, found by the call's position. A
Java typed receiver is settled instead by its file's import table (next
section); it goes by name, with Java's first match, only where visibility
cannot judge. An id
that is a known class symbol in the call's language replaces the name lookup
and skips that guard; a missing, stale or foreign-language id falls back to
the name path and its guard.

Which type a name means (ADR-0064)
----------------------------------
A producer-threaded id is one way to know which class a name is. The other,
for an analyzer that hands over its files' import tables
(``LinkerContext.import_scopes``), is to ask: ``type_visibility.visible_types``
turns the name on the stub into the declarations it can mean from the
caller's place (the caller's enclosing scopes and the file's imports for a
language with declared names; the caller's own file and the files its imports
name for a language whose imports name files). One type: it is used exactly
as an id is (several declarations when the type is partial, told from a
generic namesake by ``meta["type_arity"]``). None, or two: the call stays
unresolved, whatever namesakes the repository holds. A file with no table is
untouched by any of this.

Six more things ride on the same loop, each read only for a file with a
table unless said otherwise:

* ``meta["qualifier"]`` (``Util.Helper()``: the call names its owner) goes
  through Site 2 and the bind is marked ``qualified``.
* A call fact for every file: ``meta["super_receiver"]`` makes Site 1 start
  at the enclosing type's parents (``base.M()``, ``super.m()``).
* Site 2, step 2b: where the type is settled and no method of the name is on
  it, a field or property of the name is bound (an invoked delegate).
* A function called by its imported name, in a language whose imports name
  files: an explicit binding names the function with the original name in the
  bound file; a qualifier that is a namespace binding names that file's
  function; a bare name with no binding names the function a wildcard import
  supplies. A file that only passes the name on (a barrel file, ``pub use``)
  is followed to the one that declares it. Marked ``import``. This is not one of the three Sites: there is
  no type in it.

* A declaration named by a bare call or a ``new``, in a language of declared
  names (``_declaration_named``): once the enclosing type's own members have
  been tried, a bare ``helper()`` means the function of that name visible
  from the caller's file (its own package, an import, a wildcard), and
  ``new Conn()`` (an unresolved ``instantiates`` stub) the type of that name;
  in a language that writes a construction as a call (Kotlin ``Request(url)``)
  a bare call may name a type too. The mark is the rule that scoped it
  (``type_visibility.visible_declarations``): ``same_module``, ``import`` or
  ``qualified``. Not visible, or two candidates: unresolved. A call bound to
  a type it constructs, in a language that constructs so
  (``construction.constructed_by_a_call``; Kotlin and Swift, not Scala), is
  drawn ``instantiates``, as a ``new`` is: one pair, one record, so the pair
  sets that say a pair is already held read the calls and the constructions
  for it (``held``), and no ``calls`` record of the pair is drawn. A
  construction bound to its type also gets a ``calls`` edge, from the same
  caller at the same line, straight to the one initializer it selects,
  marked ``call_construct="constructor"`` (the call runs the initializer a
  construction selected; an ``instantiates`` edge names the type made, never
  a callable), in a language whose pass chooses one
  (``construction.chooses_initializer``; C++, Kotlin, Swift), and there
  every site of one (caller, type) pair is drawn so the folded edge lists
  each line. One chooser selects it (``construction.chosen_initializer``):
  of the initializers the method index puts under the type and the ones
  declared under its qualified name (in Kotlin, which writes every
  constructor in the type's body: the constructors and every ``operator
  fun invoke`` the type contains within its own span, a companion's or an
  instance's, which the map does not tell apart, an ``invoke`` chosen
  drawing nothing; in Swift, whose ``init`` may be written in an extension
  in any file, the ones ``construction.initializers_by_name`` places under
  the type, of two types of one chain the one the caller's file names (its
  table's own namespace first, else the one module it opens), none where it
  cannot place them or an extension's type is undecided),
  none when an initializer the
  source does not declare competes
  (``construction.undeclared_initializer_competes``: C++'s implicit copy
  constructor for one argument; none in Kotlin, where every constructor
  that can run is written; in Swift a memberwise or inherited init, a
  macro's, or one a protocol supplies), else the call's screen
  where its language's table reads labels or modifiers (``argument_fit``)
  before the count, then the stated types; one left is chosen.
* A Swift DELEGATION, ``self.init(..)`` / ``super.init(..)`` in an
  initializer (an ``init`` stub with ``enclosing_class`` and no qualifier or
  receiver type), runs an initializer and constructs nothing: when the
  delegated-to type is declared in another file than the call (in the
  call's own file the analyzer binds it), a ``calls`` edge to the ONE
  candidate that takes the call (``delegation_edges``;
  ``construction.initializers_taking``: the chooser's screen, count and
  stated types), else unresolved, its candidates stated when several take
  it. ``self.init``: the enclosing type's initializers, and nothing when
  the type's row of undeclared competitors says another may take the call,
  as for a construction. ``super.init``: the superclass's DESIGNATED
  initializers, the non-``convenience`` ones its body declares, else
  (inherited) the next class's up; nothing at a class the run does not
  declare.

A receiver stated by where it came from
---------------------------------------
An analyzer types a call's result only when it resolved the call itself, so
``val call = client.newCall(r); call.execute()`` reaches this linker with an
untyped ``call``. Where the stub says where the receiver came from
(``meta["receiver_origin"]``, :mod:`hypergumbo_core.receiver_origin`), of kind
``call``, and carries none of ``receiver_type_hint``, ``qualifier``,
``inherited_field_receiver`` and ``super_receiver``, the linker types the
receiver itself:

1. The producing call is answered by the machinery a stub of it would get
   (``answer``: the import step, Sites 1-3, the declared-name step), from the
   same caller, on a stub built from the origin's facts. It is answered
   against a scratch ledger: the caller may already reach the producing
   call's target through an edge of the run, which suppresses a second EDGE
   but must not suppress the answer, and nothing found there is drawn,
   stated as consumed or stated as refused. A producing call written on a
   receiver of its own (the origin's ``receiver``: a chain ``f().g().h()``)
   is answered only through that receiver's type, typed the same way first;
   a builtin value there types nothing.
2. The result's type, from the ONE declaration the producing call reached:
   a type (a Kotlin, Scala or Swift bare call naming a type constructs it)
   is the type. An edge the answer drew to a type stands for the type, a
   ``calls`` edge or an ``instantiates`` one; the ``calls`` edge marked
   ``call_construct="constructor"`` to the initializer a construction
   selected (and an ``instantiates`` edge to an initializer, where an
   analyzer draws one) names code the construction ran, not what it made,
   and is not read (``_what_the_call_made``). A callable's ``meta["return_type"]`` is asked which
   declaration it means FROM THE CALLEE'S PLACE (``_type_meant`` with the
   callee as the asker and its file's table: okhttp's ``fun code(..):
   Builder`` is ``Response.Builder`` because it is declared inside
   ``Response``, whatever ``Builder`` the caller imports). Where the callee's
   file handed over no table, or visibility cannot judge, the written type is
   looked up by name, as a ``receiver_type_hint`` is from a file with no
   table. A nullable mark is dropped (``Call?``); an array, a function type
   or an annotated type is no type here (``_written_return_type``). The
   callee's language picks the reading (``_return_type_read``): a Rust
   callee's reference is its referent (``&mut Builder``), its path the dotted
   name (``crate::a::Foo``), its ``Self`` the type its ``impl`` is for (never
   a trait's, which is whatever implements it), and nothing is unwrapped:
   ``Result<Foo, E>`` names ``Result`` (``_rust_return_type``).
3. Typed: the stub is answered as Site 2 answers a typed receiver, the
   declarations as its settled type, marked ``receiver_type``.

A Rust method call (``v.f()``, ``call_construct == "method"``), typed by
any of these means or by its hint, is answered only by a member that takes
``self``: one the analyzer records ``meta["static"]`` (an associated
function, called by its path) is no candidate (``_taking_self``). A path call
(``Type::f(..)``) and every other language are unchanged.

A producing call left among overloads of one type (a tie, ADR-0064 ruling
4) types the receiver when every one of them declares a return type that
means one declaration from its own place (``Request.Builder().url(x)
.build()``: three ``url``, each returning ``Builder``), whatever type
arguments each writes.

Anything else (a producing call that resolves to nothing or to two targets,
a callable with no declared return type, a type two declarations or none
answer from the callee's place, an origin the reader refuses: malformed or
deeper than its cap) types nothing, and the stub goes on as a stub without
the key does. A construction types its result by the type edge it drew,
never by the edge to the constructor it selected (``_what_the_call_made``).

The name of this module is narrower than what it now does; it stays until the
pilot of ADR-0064 has settled what belongs here.
"""

from __future__ import annotations

import json
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence, TypeVar

from .. import resolved_by
from ..analyze.base import make_unresolved_edge
from ..argument_fit import (
    MEANT_KEY, MISMATCH, NOT_DECLARED, TABLES, Meant, TypeWorld, bound_types, judges, verdicts,
)
from ..arguments import stated as stated_arguments
from ..axis_meta_keys import call_family_edge_types
from ..call_constructs import site_constructs
from ..candidates import tied_callables
from ..construction import (
    ConstructionWorld, _inside, _last, _named_in, _start, attribute_may_add_initializers,
    chooses_initializer, chosen_initializer, constructed_by_a_call, initializers_by_name,
    initializers_taking, rules_out_by_stated_types, undeclared_initializer_competes, world_of,
)
from ..edge_types import INHERITANCE_EDGE_TYPES
from ..fallback_coherence import FALLBACK_META_KEY
from ..import_scope import MODULES_ARE_FILES, ImportScope
from ..ir import (
    PASS_VERSION, AnalysisRun, Edge, Span, Symbol, make_pass_id, receiver_varies_by_site,
)
from ..member_names import member_owner, specialized_template
from ..overload_arity import (
    PARAMETERS_KEY, Judge, best_by_arguments, best_by_arity, best_by_arity_shown,
    by_type_arguments, parameter_types, screened, written_type_arguments,
)
from ..paths import is_header_file
from ..protocol_defaults import (
    is_protocol, requirement_standing_for, supplies_defaults_in_extensions,
)
from ..receiver_origin import CALL, stated as stated_origin
from ..symbol_kinds import is_initializer, runs_on_a_value, type_like_kind_names
from ..type_visibility import (
    call_language, callable_in_a_named_file, declaring_files, dotted, module_keys,
    stub_call_language, visible_declarations,
    visible_types, without_type_arguments, written_arity,
)
from ._cpp_classes import declared_member_names
from .method_call_recovery import short_name, stub_callee_name
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerResult,
    register_linker,
)
from .type_hierarchy import (
    _TypeHierarchyIndex,
    build_method_index,
)

PASS_ID = make_pass_id("inherited-calls-linker")

# The registry's inheritance family plus ``includes`` for the Ruby mixin walk.
# Taking the family from the registry, not a hand-written tuple, keeps every
# member walked (``inherits`` carries Solidity ancestors). ``includes`` is
# unioned rather than registry-resident because most of its producers mean
# file inclusion; the MRO walkers below only ever see edges whose src is a
# type, so a Makefile ``include`` cannot reach them. (history: INV-nosoz)
_INHERITED_CALL_EDGE_TYPES: tuple[str, ...] = tuple(sorted(
    INHERITANCE_EDGE_TYPES | frozenset({"includes"})
))

# Confidence per Site (see module docstring).
_SITE_1_CONFIDENCE = 0.90
_SITE_2_DIRECT_CONFIDENCE = 0.85  # the type declares the method
_SITE_2_INHERITED_CONFIDENCE = 0.70  # an ancestor of the type does
_SITE_3_CONFIDENCE = 0.80  # the receiver is an inherited field

# Maximum ancestor hops any walker takes.
_DEFAULT_DEPTH_CAP = 10

# Edge-type priority for the single-then-interfaces walker (see _MRO_WALKERS).
# Lower value = walked first. extends is the single-superclass MRO; implements
# / includes are interfaces / mixin contributions consulted after the extends
# chain is exhausted at the same depth.
_EDGE_TYPE_PRIORITY: dict[str, int] = {
    "extends": 0, "inherits": 0, "implements": 1, "includes": 2,
}


# ---------------------------------------------------------------------------
# Index building.
# ---------------------------------------------------------------------------

def _build_typed_inheritance_index(
    edges: list[Edge],
    edge_types: tuple[str, ...],
    symbols: list[Symbol],
) -> dict[str, list[tuple[str, str]]]:
    """Build a child_id -> [(parent_id, edge_type), ...] map.

    Like ``build_inheritance_index`` from ``_transitive_bases.py`` but
    preserves the per-parent ``edge_type`` so MRO walkers can prioritize
    extends over implements / includes (Java/Kotlin/C# single-superclass
    semantics). Used by all walkers in this module; Ruby/Groovy's
    insertion-order walker ignores the edge_type and walks in build order.

    An ancestor the inheritance linker GUESSED is left out (ADR-0064:
    unresolved beats a guess). Its name fallback
    (``meta["disambiguation_fallback"]``) takes, of several declarations of
    the base's name with none in the child's file, the first by sorted id. That
    is a guess when the namesakes are different types (two packages each
    with a ``BaseAPI``): a call bound through it would be the guess published
    as ``own_type`` or ``receiver_type``. It is no guess when they are
    declarations of ONE type, which they are when they share one declared
    (qualified) name: an Objective-C ``@interface`` and its
    ``@implementation``, a C++ forward declaration and the definition.
    """
    type_kinds = type_like_kind_names()
    declared: dict[tuple[str | None, str], set[str | None]] = defaultdict(set)
    types: dict[str, Symbol] = {}
    for symbol in symbols:
        if symbol.kind in type_kinds:
            declared[(symbol.language, symbol.name)].add(symbol.qualified_name)
            types[symbol.id] = symbol

    def guessed(edge: Edge) -> bool:
        if not (edge.meta or {}).get(FALLBACK_META_KEY):
            return False
        parent = types.get(edge.dst)
        return (
            parent is None or parent.qualified_name is None
            or declared[(parent.language, parent.name)] != {parent.qualified_name}
        )

    index: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for edge in edges:
        if edge.edge_type in edge_types and not guessed(edge):
            index[edge.src].append((edge.dst, edge.edge_type))
    return index


def _reorder_python_bases_by_source(
    inheritance_index: dict[str, list[tuple[str, str]]],
    class_symbols: dict[str, Symbol],
) -> None:
    """Reorder each Python class's parent list to match SOURCE base order.

    C3 correctness needs the left-to-right base order (``class D(B, C)`` →
    ``[B, C]``). ``_build_typed_inheritance_index`` preserves edge-ARRIVAL
    order, which diverges for a QUALIFIED in-tree base: py.py's short-name base
    resolver misses ``class D(mod.Bar, Mixin)``'s ``mod.Bar``, so that
    ``extends`` edge is recovered LATE by the inheritance-linker and arrives
    after ``Mixin`` — reversing the base order and (on a method-name collision)
    resolving to the wrong ancestor. Each Python child's authoritative source
    order lives in ``meta['base_classes']`` (``node.bases`` order, dotted names
    intact); parents are sorted by their short name's position there, with
    parents whose short name isn't found kept in a stable trailing block. In
    place; only Python multi-base children are touched, so ruby / groovy / java
    walkers (which rely on edge-arrival / edge-type order) are unaffected.
    """
    for child in class_symbols.values():
        if child.language != "python":
            continue
        parents = inheritance_index.get(child.id)
        if not parents or len(parents) < 2:
            continue
        base_names = [
            str(b).split(".")[-1]
            for b in ((child.meta or {}).get("base_classes") or [])
        ]
        if not base_names:
            continue
        pos = {name: i for i, name in enumerate(base_names)}
        fallback = len(base_names)
        decorated: list[tuple[int, int, tuple[str, str]]] = []
        for arrival, parent_entry in enumerate(parents):
            psym = class_symbols.get(parent_entry[0])
            if psym is None:  # pragma: no cover - an extends dst is always an in-tree class
                short = ""
            else:
                short = psym.name.split(".")[-1]
            decorated.append((pos.get(short, fallback), arrival, parent_entry))
        decorated.sort()
        inheritance_index[child.id] = [entry for _, _, entry in decorated]


# ---------------------------------------------------------------------------
# Per-language MRO walkers.
# ---------------------------------------------------------------------------

def _walk_insertion_order(
    start_class_id: str,
    callee_short_name: str,
    inheritance_index: dict[str, list[tuple[str, str]]],
    method_index: _TypeHierarchyIndex,
    depth_cap: int = _DEFAULT_DEPTH_CAP,
) -> Symbol | None:
    """BFS through inheritance edges in declaration order (Ruby/Groovy MRO).

    Ruby's method resolution order walks ancestors in declaration order —
    the class itself first, then each mixin in declaration order, then
    the superclass, etc. (Ruby's actual MRO is more nuanced, but for the
    "is this method defined on any ancestor?" question, insertion-order
    BFS produces the same answer.) The same BFS works for Groovy
    interface mixins.

    Args:
        start_class_id: Symbol ID of the class whose ancestor chain to walk.
        callee_short_name: Short method name to find (e.g., ``"initialize"``).
        inheritance_index: Map ``child_id -> [(parent_id, edge_type), ...]``
            produced by ``_build_typed_inheritance_index``. The
            ``edge_type`` is ignored by this walker; it iterates parents in
            the order they appear in the list.
        method_index: Method lookup index built by
            ``build_method_index(...)``.
        depth_cap: Maximum walk depth (``_DEFAULT_DEPTH_CAP``, 10 hops).

    Returns:
        First matching method ``Symbol``, or ``None`` if not found within
        the depth cap.
    """
    visited: set[str] = {start_class_id}
    queue: deque[tuple[str, int]] = deque([(start_class_id, 0)])
    methods_by_class = _by_class(method_index, callee_short_name)

    while queue:
        class_id, depth = queue.popleft()
        candidate = methods_by_class.get(class_id)
        if candidate is not None:
            return candidate
        if depth >= depth_cap:
            continue
        for parent_id, _edge_type in inheritance_index.get(class_id, ()):
            if parent_id in visited:
                continue
            visited.add(parent_id)
            queue.append((parent_id, depth + 1))
    return None


def _walk_single_then_interfaces(
    start_class_id: str,
    callee_short_name: str,
    inheritance_index: dict[str, list[tuple[str, str]]],
    method_index: _TypeHierarchyIndex,
    depth_cap: int = _DEFAULT_DEPTH_CAP,
) -> Symbol | None:
    """BFS prioritizing extends parents over interfaces (Java-like MRO).

    Java method dispatch walks the single superclass chain (``extends``)
    before considering interface default methods (``implements``). When a
    class has both an extends parent and implements interfaces and both
    define a method of the matching short name, the extends parent wins.
    When the extends chain is exhausted without a match, interface default
    methods are consulted (Java 8+).

    This is implemented as BFS where, at each node, parents are pushed in
    edge-type priority order (extends first, then implements / includes).
    The visited set ensures each class is examined once. Within one depth
    the extends parent is checked before the implements parent, because
    the queue order at each push respects edge-type priority. Across depths
    BFS order holds, so an interface at depth 1 is checked before the
    superclass's own superclass at depth 2 — an approximation of Java's
    rule, which exhausts the whole superclass chain first.

    Registered for Java, Kotlin, PHP, JavaScript, TypeScript, C# and
    Objective-C (``_MRO_WALKERS``).
    """
    visited: set[str] = {start_class_id}
    queue: deque[tuple[str, int]] = deque([(start_class_id, 0)])
    methods_by_class = _by_class(method_index, callee_short_name)

    while queue:
        class_id, depth = queue.popleft()
        candidate = methods_by_class.get(class_id)
        if candidate is not None:
            return candidate
        if depth >= depth_cap:
            continue
        parents = inheritance_index.get(class_id, [])
        ordered = sorted(
            parents,
            key=lambda p: _EDGE_TYPE_PRIORITY.get(p[1], 99),
        )
        for parent_id, _edge_type in ordered:
            if parent_id in visited:
                continue
            visited.add(parent_id)
            queue.append((parent_id, depth + 1))
    return None


def _c3_merge(sequences: list[list[str]]) -> list[str]:
    """C3 merge: combine linearizations preserving monotonicity + local order.

    Repeatedly takes a *good head* — a class that is the head of some sequence
    and appears in NO sequence's tail — appends it, and removes it from every
    sequence. A mathematically-inconsistent hierarchy (real Python raises
    ``TypeError``) has no good head; a static walker must stay total, so we
    DEGRADE by taking the first available head instead of raising. The result
    has no duplicates (each pick is removed from all sequences).
    """
    seqs = [list(s) for s in sequences if s]
    result: list[str] = []
    while seqs:
        head: str | None = None
        for seq in seqs:
            candidate = seq[0]
            if not any(candidate in s[1:] for s in seqs):
                head = candidate
                break
        if head is None:  # inconsistent hierarchy — degrade, never raise
            head = seqs[0][0]
        result.append(head)
        seqs = [[c for c in s if c != head] for s in seqs]
        seqs = [s for s in seqs if s]
    return result


def _linearize_c3(
    class_id: str,
    inheritance_index: dict[str, list[tuple[str, str]]],
    depth_cap: int = _DEFAULT_DEPTH_CAP,
    _memo: dict[str, list[str] | None] | None = None,
    _in_progress: frozenset[str] = frozenset(),
) -> list[str] | None:
    """Compute the C3 linearization (Python MRO order) of ``class_id``.

    ``L[C] = [C] + merge(L[B1], ..., L[Bn], [B1, ..., Bn])`` over the in-tree
    ancestor subgraph, using the ORDERED base list from ``inheritance_index``
    (left-to-right ``extends`` order, which C3's local-precedence rule needs).
    Results are memoized per class.

    Returns ``None`` — a "cannot linearize reliably, bias to unresolved" signal
    — rather than a best-effort order in two cases that would otherwise emit a
    CONFIDENTLY-WRONG resolution: an inheritance **cycle** (``_in_progress``;
    malformed, can't be valid Python) and **depth exhaustion** (``depth_cap``;
    a truncated branch would silently drop a precedence edge and reorder two
    real ancestors). ``None`` propagates: if any base branch is unreliable, the
    whole linearization is. A final dedup pass keeps the result robust to
    repeated classes. Never raises.
    """
    if _memo is None:
        _memo = {}
    if class_id in _memo:
        return _memo[class_id]
    if class_id in _in_progress or depth_cap <= 0:
        return None
    child_in_progress = _in_progress | {class_id}
    parents = [parent_id for parent_id, _edge_type in inheritance_index.get(class_id, ())]
    seqs: list[list[str]] = []
    for parent_id in parents:
        parent_lin = _linearize_c3(
            parent_id, inheritance_index, depth_cap - 1, _memo, child_in_progress,
        )
        if parent_lin is None:
            return None
        seqs.append(parent_lin)
    if parents:
        seqs.append(list(parents))
    merged = [class_id] + _c3_merge(seqs)
    seen: set[str] = set()
    deduped = [c for c in merged if not (c in seen or seen.add(c))]
    _memo[class_id] = deduped
    return deduped


def _walk_c3(
    start_class_id: str,
    callee_short_name: str,
    inheritance_index: dict[str, list[tuple[str, str]]],
    method_index: _TypeHierarchyIndex,
    depth_cap: int = _DEFAULT_DEPTH_CAP,
) -> Symbol | None:
    """C3-linearization MRO walk (Python).

    Python's MRO is C3 linearization, NOT the insertion-order BFS the Ruby /
    Groovy walker uses. They agree on single inheritance and even diamonds but
    diverge on uneven-depth diamonds, where insertion-order picks the *wrong*
    ancestor (a confidently-wrong ``calls`` edge). This walker computes the C3
    order and returns the first class in it that defines ``callee_short_name``;
    an un-linearizable hierarchy (cycle / too deep) biases to unresolved.

    Scope caveat (INV-guviv): the linearization spans only in-tree bases. An
    EXTERNAL base (``dict`` / a 3rd-party class) produces no ``extends`` edge, so
    it is invisible to the walk — and if such a base sits ahead of the in-tree
    ancestor in the real MRO *and* defines the same method name, the walk would
    resolve to the wrong (in-tree) method. The Site resolvers guard the BUILTIN
    subset of this via ``_python_stdlib_base_shadows`` (the ``_STDLIB_BASE_METHODS``
    catalog): a cataloged builtin base declared ahead of the in-tree ancestor and
    defining the method biases the resolution to unresolved. A generic 3rd-party
    external base (not cataloged — the catalog is deliberately not open-ended, to
    avoid over-suppressing the external-mixin-first idiom) remains a documented
    residual, shared with every intra-repo-only walker.
    """
    methods_by_class = _by_class(method_index, callee_short_name)
    if not methods_by_class:
        return None
    linearization = _linearize_c3(start_class_id, inheritance_index, depth_cap)
    if linearization is None:
        return None
    for class_id in linearization:
        candidate = methods_by_class.get(class_id)
        if candidate is not None:
            return candidate
    return None


def _walk_linearization(
    start_class_id: str,
    callee_short_name: str,
    inheritance_index: dict[str, list[tuple[str, str]]],
    method_index: _TypeHierarchyIndex,
    depth_cap: int = _DEFAULT_DEPTH_CAP,
) -> Symbol | None:
    """Right-to-left BFS approximating Scala trait linearization (WI-nazab).

    Scala linearizes ``class C extends B with T1 with T2`` as ``C, T2, T1,
    B`` — a later mixin overrides an earlier one, and the superclass
    resolves last. So for the "is this method defined on an ancestor, and
    which wins?" question, walking each node's parents in REVERSED
    declaration order (rightmost mixin first) reproduces the precedence
    without computing the full C3 merge — the same pragmatic approximation
    ``_walk_insertion_order`` makes for Ruby's declaration-order MRO. The
    ``inheritance_index`` preserves ``extends``/``with`` declaration order,
    which this walker reverses per level.
    """
    visited: set[str] = {start_class_id}
    queue: deque[tuple[str, int]] = deque([(start_class_id, 0)])
    methods_by_class = _by_class(method_index, callee_short_name)
    while queue:
        class_id, depth = queue.popleft()
        candidate = methods_by_class.get(class_id)
        if candidate is not None:
            return candidate
        if depth >= depth_cap:
            continue
        for parent_id, _edge_type in reversed(
            inheritance_index.get(class_id, []),
        ):
            if parent_id in visited:
                continue
            visited.add(parent_id)
            queue.append((parent_id, depth + 1))
    return None


def _walk_left_to_right(
    start_class_id: str,
    callee_short_name: str,
    inheritance_index: dict[str, list[tuple[str, str]]],
    method_index: _TypeHierarchyIndex,
    depth_cap: int = _DEFAULT_DEPTH_CAP,
) -> Symbol | None:
    """Left-to-right depth-first walk (Swift MRO; WI-sojim).

    Swift resolves a call against the single superclass chain first, then
    protocol extensions in declaration order. Implemented with an
    explicit stack whose parents are pushed in REVERSED order so the
    leftmost parent's subtree is popped (explored) before its right
    siblings — a left-to-right pre-order DFS. Registered for Swift only;
    PHP and Obj-C use ``_walk_single_then_interfaces`` and C++ uses
    ``_walk_insertion_order`` (``_MRO_WALKERS``).
    """
    visited: set[str] = {start_class_id}
    methods_by_class = _by_class(method_index, callee_short_name)
    stack: list[tuple[str, int]] = [(start_class_id, 0)]
    while stack:
        class_id, depth = stack.pop()
        candidate = methods_by_class.get(class_id)
        if candidate is not None:
            return candidate
        if depth >= depth_cap:
            continue
        for parent_id, _edge_type in reversed(
            inheritance_index.get(class_id, []),
        ):
            if parent_id in visited:
                continue
            visited.add(parent_id)
            stack.append((parent_id, depth + 1))
    return None


def _walk_mixins_then_superclass(
    start_class_id: str,
    callee_short_name: str,
    inheritance_index: dict[str, list[tuple[str, str]]],
    method_index: _TypeHierarchyIndex,
    depth_cap: int = _DEFAULT_DEPTH_CAP,
) -> Symbol | None:
    """Dart's member lookup (WI-riroz): the class, then its ``with`` mixins
    (``includes``) RIGHT TO LEFT, then its superclass (``extends``) and that
    class's chain the same way.

    ``class C extends S with M1, M2`` is ``S`` with ``M1`` applied, then
    ``M2``: the last mixin applied overrides the earlier ones and the
    superclass (Dart Language Specification, "Mixins"). ``implements``
    contributes no implementation and is not walked. A mixin's ``on`` type
    (an ``extends`` edge the analyzer writes from the mixin) is the class a
    call in the mixin's own body reaches next. The index keeps the order the
    analyzer wrote a declaration's clauses in, which is source order.
    """
    methods_by_class = _by_class(method_index, callee_short_name)
    current: str | None = start_class_id
    visited: set[str] = set()
    for _ in range(depth_cap + 1):
        if current is None or current in visited:
            return None
        visited.add(current)
        parents = inheritance_index.get(current, [])
        for class_id in [current, *reversed([p for p, t in parents if t == "includes"])]:
            if class_id in methods_by_class:
                return methods_by_class[class_id]
        current = next((p for p, t in parents if t == "extends"), None)
    return None


# Per-language MRO dispatch. Hardcoded clauses (no YAML / no decorator
# hooks) because the table is static language semantics (ADR-3bbb).
_Walker = Callable[
    [str, str, dict[str, list[tuple[str, str]]], _TypeHierarchyIndex, int], Symbol | None,
]

_MRO_WALKERS: dict[str, _Walker] = {
    "ruby": _walk_insertion_order,
    "groovy": _walk_insertion_order,
    "java": _walk_single_then_interfaces,
    "python": _walk_c3,
    "scala": _walk_linearization,  # WI-nazab
    "swift": _walk_left_to_right,  # WI-sojim
    # These walkers recover the inherited implicit-``this``/``self`` calls
    # the analyzers defer to this linker (INV-fahub). Each language's analyzer
    # emits ``base_classes`` (or, for Rust, ``implements``) metadata that the
    # language-agnostic ``inheritance`` linker turns into the extends/implements
    # edges these walkers traverse. Walker choice follows the language's MRO
    # shape: single-superclass-then-interfaces (Java-like) for php/js/ts/csharp/
    # objc; insertion-order BFS for go struct embedding, rust trait impls, and
    # C++ multiple inheritance. (zig emits no inheritance model, so no walker
    # recovers anything for it. lua writes ``base_classes`` for a table made
    # with ``R:extend(..)`` / ``R:subclass(..)`` and nothing else: most of
    # its tables have no type symbol a walk could start from, so it is
    # unregistered too.)
    "go": _walk_insertion_order,
    "rust": _walk_insertion_order,
    "php": _walk_single_then_interfaces,
    # Kotlin: one superclass, then interfaces (which may carry default
    # implementations). Its analyzer stamps ``enclosing_class`` on the bare
    # calls it withholds and leaves the inherited ones to this linker; without
    # this entry nothing resolves them. (history: INV-fahub, ADR-0064 batch 5a)
    "kotlin": _walk_single_then_interfaces,
    "javascript": _walk_single_then_interfaces,
    "typescript": _walk_single_then_interfaces,
    "csharp": _walk_single_then_interfaces,
    "cpp": _walk_insertion_order,
    "objc": _walk_single_then_interfaces,
    # Dart: the class, its ``with`` mixins right to left, then the
    # superclass; never ``implements`` (WI-riroz).
    "dart": _walk_mixins_then_superclass,
}


# INV-guviv: hardcoded stdlib-base-method catalog for the Python C3 walker's
# external-base shadow guard. Static language semantics — hardcoded over YAML,
# consistent with ``_MRO_WALKERS`` (ADR-0029) and the sibling framework-base
# tables (``DJANGO_BASE_METHODS`` in django_orm_dispatch, ``THIRD_PARTY_BASE_METHODS``
# in _third_party_bases — "the table lives with its consumer"). Maps a builtin
# container base's short name → the named methods it defines. Scoped to the
# small, STABLE builtin collision types: a class inheriting one of these plus an
# in-tree mixin, where the builtin is declared first, has the builtin's method
# win Python's real MRO — invisible to the in-tree-only C3 walk. Non-stdlib
# external bases (a 3rd-party ORM base, an auth mixin) are DELIBERATELY not
# cataloged: that list is open-ended, and the common external-mixin-first idiom
# must not be over-suppressed (a naive "any external base ahead → suppress"
# gate would suppress exactly that idiom). They remain a documented residual;
# extend the catalog to well-known ORM bases only if a bakeoff shows real hits.
_STDLIB_BASE_METHODS: dict[str, frozenset[str]] = {
    "dict": frozenset({
        "keys", "values", "items", "get", "pop", "popitem",
        "setdefault", "update", "clear", "copy", "fromkeys",
    }),
    "list": frozenset({
        "append", "extend", "insert", "remove", "pop", "clear",
        "index", "count", "sort", "reverse", "copy",
    }),
    "set": frozenset({
        "add", "remove", "discard", "pop", "clear", "copy",
        "union", "intersection", "difference", "symmetric_difference",
        "update", "intersection_update", "difference_update",
        "symmetric_difference_update", "issubset", "issuperset", "isdisjoint",
    }),
    "frozenset": frozenset({
        "copy", "union", "intersection", "difference",
        "symmetric_difference", "issubset", "issuperset", "isdisjoint",
    }),
    "tuple": frozenset({"index", "count"}),
    "str": frozenset({
        "capitalize", "casefold", "center", "count", "encode", "endswith",
        "expandtabs", "find", "format", "format_map", "index", "isalnum",
        "isalpha", "isascii", "isdecimal", "isdigit", "isidentifier",
        "islower", "isnumeric", "isprintable", "isspace", "istitle",
        "isupper", "join", "ljust", "lower", "lstrip", "maketrans",
        "partition", "removeprefix", "removesuffix", "replace", "rfind",
        "rindex", "rjust", "rpartition", "rsplit", "rstrip", "split",
        "splitlines", "startswith", "strip", "swapcase", "title",
        "translate", "upper", "zfill",
    }),
    "bytes": frozenset({
        "decode", "hex", "count", "find", "index", "rfind", "rindex",
        "split", "rsplit", "splitlines", "join", "replace", "startswith",
        "endswith", "strip", "lstrip", "rstrip", "partition", "rpartition",
        "translate", "center", "ljust", "rjust", "zfill",
    }),
    "bytearray": frozenset({
        "append", "extend", "insert", "remove", "pop", "clear", "reverse",
        "copy", "decode", "hex", "count", "find", "index", "split", "join",
        "replace", "startswith", "endswith", "strip",
    }),
}


def _stdlib_short_base(raw: str) -> str:
    """Strip generics + dotted qualifier so a declared base name → its short form.

    Mirrors the sibling linkers' ``_short_base_name``. Only the bare builtin
    names (``dict``/``list``/...) match the catalog; a dotted form takes the
    last segment.
    """
    name = raw.split("[")[0].split("<")[0].strip()
    if "." in name:
        name = name.rsplit(".", 1)[-1]
    return name


def _python_stdlib_base_shadows(
    start_class_id: str,
    callee_short: str,
    inheritance_index: dict[str, list[tuple[str, str]]],
    class_symbols: dict[str, Symbol],
    method_index: _TypeHierarchyIndex,
) -> bool:
    """True when a resolved Python inherited method is shadowed by a builtin base.

    INV-guviv: ``_walk_c3`` spans only in-tree ``extends`` edges, so an external
    builtin base is invisible. If such a base is declared BEFORE the first
    in-tree base of ``start_class_id`` AND it defines ``callee_short``, Python's
    real MRO dispatches to the (unseen) builtin method — the walk's in-tree
    binding is confidently wrong, so bias to unresolved.

    Sound by construction (never over-suppresses the external-mixin-first idiom):
    fires only when a CATALOGED builtin that DEFINES the method precedes ANY
    in-tree base. A non-stdlib external mixin is not cataloged; a builtin that
    does not define the method is skipped; a class defining the method itself is
    exempt (its own method is first in the MRO). Scoped to the start class's own
    declared bases — a builtin declared in an in-tree ANCESTOR is a documented
    residual. The scan stops at the FIRST in-tree base, so a builtin declared
    AFTER an in-tree base that lacks the method but BEFORE a LATER in-tree base
    that has it is a documented UNDER-suppression residual (safe: it leaves the
    pre-existing edge, never over-suppresses a correct one).
    """
    start_sym = class_symbols.get(start_class_id)
    declared = (
        ((start_sym.meta or {}).get("base_classes") if start_sym else None) or []
    )
    if not declared:
        return False
    # The class's own method is first in the MRO — never shadowed.
    if start_class_id in _by_class(method_index, callee_short):
        return False
    # ``str(raw)`` coercion mirrors the sibling ``_reorder_python_bases_by_source``
    # defense (the producer is typed ``-> str``, so this is belt-and-suspenders).
    declared_short = [_stdlib_short_base(str(raw)) for raw in declared]
    in_tree_short = {
        _stdlib_short_base(class_symbols[pid].name)
        for pid, _ in inheritance_index.get(start_class_id, ())
        if pid in class_symbols
    }
    # Soundness guard: the shadow reasoning aligns declared base ORDER with the
    # in-tree parents. If an in-tree parent's name is ABSENT from the declared
    # bases (e.g. an in-tree class import-aliased to a builtin's exact name, or
    # any name divergence), the alignment is unreliable — bias to no-shadow
    # rather than risk over-suppressing a correct resolution.
    if not in_tree_short.issubset(declared_short):
        return False
    for short in declared_short:
        if short in in_tree_short:
            # Reached the in-tree resolution path before any shadowing builtin.
            return False
        methods = _STDLIB_BASE_METHODS.get(short)
        if methods is not None and callee_short in methods:
            return True
    return False  # pragma: no cover - the subset guard guarantees an in-tree hit


# Languages whose Site-2 typed-receiver resolution is LEGACY-PERMISSIVE: a
# same-name-class collision resolves by first match (the first same-named
# class that has the method) rather than biasing to unresolved. Java only,
# on evidence rather than precedent: Java has no ``receiver_type_id``
# producer, and most Java first-match bindings agree with Java's own name
# rule (same file, single-type import, same package), so the guard would
# drop far more right edges than wrong ones (history: WI-jomik). Java's
# files hand over import tables, so a Java receiver is settled by visibility
# (``_type_meant``) and a visible tie stays unresolved; this set governs only
# the name path, taken when visibility cannot judge.
#
# Every OTHER language that emits ``receiver_type_hint`` (Python, WI-noham,
# and the other analyzers that stamp it) gets the STRICT INV-fahub mode: a
# same-name-class collision is unresolved (an under-determined receiver
# must stay ambiguous/external). No language
# gets a ``calls→class`` fallback (module docstring, Site 2).
#
# DELIBERATELY DECOUPLED from ``_MRO_WALKERS``: this is NOT ``set(_MRO_WALKERS)``.
# Adding an MRO walker must NOT silently make a language permissive; a
# language opts in only by being listed HERE, consciously.
_LEGACY_SITE2_LANGS: frozenset[str] = frozenset({"java"})

# Languages whose Site-2 step 3 records a ``uses`` edge from the caller to the
# receiver's TYPE when the method is nowhere on its chain: ``repo.save(e)``
# on a Spring Data ``OwnerRepository`` (``save`` is ``JpaRepository``'s) is a
# controller -> repository dependency, and Java emits no other method -> type
# edge. It is ``uses``, not ``calls``: the type is not the callee, and a
# ``calls`` edge here would hand ``method_call_recovery`` a false class hint
# (module docstring, Site 2). Java only, the one language measured with it;
# another opts in after its own A/B.
_SITE2_TYPE_USE_LANGS: frozenset[str] = frozenset({"java"})


# ``_SITE1_STRICT_LANGS`` — languages whose Site-1 (``enclosing_class``)
# resolution applies the INV-fahub same-short-name ambiguity guard, as do the
# two Site-3 guards. This is DELIBERATELY NOT
# ``all langs except _LEGACY_SITE2_LANGS``: the
# guard's premise is that two in-tree classes sharing a short name are DISTINCT
# classes (true in Python, which has module namespaces — a bare ``enclosing_class``
# name genuinely under-determines which module's class the caller is in). It is
# FALSE in Ruby (and any single-global-namespace language): a *reopened* class
# (``class Worker`` opened in several files — ubiquitous in Rails) emits one class
# symbol per definition, all sharing the same short name, yet they are ONE logical
# class. Applying the guard there would suppress the Ruby
# ``X.new → inherited #initialize`` Site-1 resolution (INV-nilud). So the guard
# is opt-in per language, and only Python is a member; Ruby/Groovy keep their
# loop-all-first-match Site-1 behavior. A concrete class id threaded by the
# producer recovers Python's guard-sacrificed recall (module docstring; WI-supat).
_SITE1_STRICT_LANGS: frozenset[str] = frozenset({"python"})


# ---------------------------------------------------------------------------
# Site-3 helpers (inherited-field walk).
# ---------------------------------------------------------------------------


def _walk_parents_for_field(
    start_class_id: str,
    field_short_name: str,
    inheritance_index: dict[str, list[tuple[str, str]]],
    class_symbols: dict[str, Symbol],
    depth_cap: int = _DEFAULT_DEPTH_CAP,
    src_lang: str | None = None,
) -> tuple[str, str | None] | None:
    """Walk the parent chain looking for ``meta["fields"][field_short_name]``.

    WI-rarab: for Python (``src_lang == "python"``) the walk follows the C3
    linearization, not insertion-order BFS — on an uneven-depth diamond where
    the same field name is declared at different depths with DIVERGENT types,
    BFS returns a direct base's field while C3 returns the MRO-earlier
    ancestor's (the one Python's real attribute lookup would use). An
    un-linearizable (cyclic / too-deep) Python hierarchy biases to unresolved
    (``None``), matching ``_walk_c3``. Other languages keep the insertion-order
    BFS below.

    Used by Site-3 resolution. The Java and Python analyzers populate each
    class symbol's ``meta["fields"]`` with its ``{field_name: type_name}``
    map. This walker traverses the enclosing class's parents and returns
    the first field-type name it finds; the caller then looks up the
    method on that type.

    Args:
        start_class_id: Symbol ID of the enclosing class. The walk does
            NOT examine its own fields — by design: Site-3 is for a
            receiver that is not one of the enclosing class's own fields.
        field_short_name: The receiver-as-field name to look for.
        inheritance_index: Map ``child_id -> [(parent_id, edge_type), ...]``.
        class_symbols: Map ``class_id -> Symbol``. Used to read
            ``meta["fields"]`` from each parent.
        depth_cap: Maximum walk depth.

    Returns:
        On a HIT, a ``(type_name, type_id_or_None)`` 2-tuple — the field's type
        short name plus the concrete type id from the parent's parallel
        ``meta["field_type_ids"]`` (WI-supat), or ``None`` when the parent
        has no id for the field (Java stamps only the name-keyed
        ``meta["fields"]``). On a MISS (no ancestor within the depth cap
        declares the field, or a Python hierarchy cannot be linearized),
        bare ``None``.
    """
    if src_lang == "python":
        # WI-rarab: C3-ordered field walk. Linearize the enclosing class and
        # take the first ancestor (excluding the class itself — own fields are
        # not examined) that declares the field.
        linearization = _linearize_c3(start_class_id, inheritance_index, depth_cap)
        if linearization is None:
            return None
        for class_id in linearization[1:]:
            sym = class_symbols.get(class_id)
            if sym is not None and sym.meta:
                fields = sym.meta.get("fields") or {}
                if field_short_name in fields:
                    type_ids = sym.meta.get("field_type_ids") or {}
                    return fields[field_short_name], type_ids.get(field_short_name)
        return None

    visited: set[str] = {start_class_id}
    queue: deque[tuple[str, int]] = deque([(start_class_id, 0)])
    while queue:
        class_id, depth = queue.popleft()
        if depth >= depth_cap:
            continue
        for parent_id, _edge_type in inheritance_index.get(class_id, ()):
            if parent_id in visited:
                continue
            visited.add(parent_id)
            parent_sym = class_symbols.get(parent_id)
            if parent_sym is not None and parent_sym.meta:
                fields = parent_sym.meta.get("fields") or {}
                if field_short_name in fields:
                    type_ids = parent_sym.meta.get("field_type_ids") or {}
                    return fields[field_short_name], type_ids.get(field_short_name)
            queue.append((parent_id, depth + 1))
    return None


#: The kind of a declaration that is ONE VALUE carrying a type's name (Scala's
#: ``object``, beside the ``class`` or ``trait`` of the same qualified name).
_SINGLETON_KIND = "object"

#: The member a singleton declares to be called by its own name
#: (``AndThen(f)`` is ``AndThen.apply(f)``). Kotlin's ``operator fun invoke``
#: on an ``object`` is the same shape and is not read: no measurement of it.
_SINGLETON_CALL_MEMBER = "apply"


def _definitions_first(
    class_ids: list[str], class_symbols: dict[str, Symbol], *, on_a_value: bool | None = None,
) -> list[str]:
    """The declarations of one type, those in a source file before those in a
    header, each group in its given order.

    ``on_a_value``: how the call names the type, when the caller knows.
    ``True``, the receiver is a VALUE of the type (``fa.show(a)`` with ``fa:
    Show[A]``): the singleton of that name is asked last, since its members
    are not the value's. ``False``, the call is written on the type's NAME
    (``Show.show(f)``): the singleton is asked first, since the name used as
    a value is the singleton. A preference, not a filter: a member only the
    other one declares is still found. Without it, a member both declare is
    bound on the wrong one of a class and its companion object.

    A type may be declared several times and all of them be one type
    (Objective-C: ``@interface`` in ``Store.h``, ``@implementation`` in
    ``Store.m``). The lookups below take the first declaration that holds the
    method; a header's is a declaration without a body, and a call bound there
    goes no further, so asking the header first binds the call to it while
    the definition is in the tree. Where no declaration is in a header the
    order is unchanged.
    """
    def asked_late(class_id: str) -> tuple[bool, bool]:
        symbol = class_symbols.get(class_id)
        is_singleton = getattr(symbol, "kind", None) == _SINGLETON_KIND
        return (
            is_header_file(getattr(symbol, "path", "") or ""),
            on_a_value is not None and is_singleton == on_a_value,
        )

    return sorted(class_ids, key=asked_late)


def _extract_method_short_name(callee_name: str) -> str:
    """Pull the method short name from a Site-2/3 unresolved callee.

    Site-1 edges emit just the method name (``"foo"``). Site-2/3 emit
    ``"receiver.method"`` (e.g., ``"owners.save"``, ``"log.info"``). We
    want just ``"method"`` so we can index into ``method_index``. The split
    is ``member_names``' (the last owner / member separator: ``.``, ``::``,
    ``#``), so a name with none is returned unchanged (Site-1 shape), and so
    is an Objective-C selector, whose single colons separate nothing.
    """
    return short_name(callee_name)


# ---------------------------------------------------------------------------
# Linker entry point.
# ---------------------------------------------------------------------------

class _AnsweredPairs(set[tuple[str, str]]):
    """The (caller, target) pairs a resolved call edge already holds, and the
    stubs found answered by one.

    A stub this linker resolves to a target its caller already reaches gets
    no second edge. ADR-0057 §14.1 marks a stub through the edge that names it
    in ``derived_from``, so the linker states the consumption instead:
    :meth:`answered` records ``(stub id, target id)`` in ``consumed``, which
    the linker returns as ``LinkerResult.consumed`` (WI-jimis).
    """

    def __init__(self, pairs: Iterable[tuple[str, str]] = ()) -> None:
        super().__init__(pairs)
        self.consumed: list[tuple[str, str]] = []

    def answered(self, stub: Edge, target_id: str) -> bool:
        """Whether ``stub``'s caller already reaches ``target_id``; if so, the
        stub is recorded as consumed."""
        if (stub.src, target_id) not in self:
            return False
        self.consumed.append((stub.id, target_id))
        return True


@dataclass
class _Ledger:
    """What answering a stub records: the call and construction pairs held
    (``_AnsweredPairs``), the refusals to state, and the constructions bound
    per site. The run keeps one; a producing call of a receiver origin is
    answered against :meth:`scratch`, so that an edge the run already holds
    does not suppress its answer, and nothing found there is drawn, stated
    as consumed or stated as refused."""

    calls: _AnsweredPairs
    constructions: _AnsweredPairs
    refused: list[tuple[str, list[str]]]
    constructions_bound_here: set[tuple[str, str]] = field(default_factory=set)
    #: Whether a same-name refusal (:class:`_NameUnsettled`) is recorded:
    #: the run's ledger does, a scratch one does not (module docstring,
    #: "Same-name ambiguity guards").
    states_name_refusals: bool = True

    @classmethod
    def scratch(cls) -> "_Ledger":
        return cls(_AnsweredPairs(), _AnsweredPairs(), [], states_name_refusals=False)

    def refuse_by_name(self, stub: Edge, unsettled: "_NameUnsettled") -> None:
        """Record a same-name refusal of ``stub`` left open, unless this
        ledger states none or already holds a refusal of the stub (the
        earlier stands, as ``stamp_refused`` keeps the first report)."""
        if not self.states_name_refusals or any(
            stub_id == stub.id for stub_id, _ in self.refused
        ):
            return
        self.refused.append((stub.id, unsettled.ids))


#: A declared return type that names a type: a dotted name, with type
#: arguments after it or not (``_written_return_type``).
_RETURN_TYPE_NAME = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*")


def _written_return_type(value: object) -> str | None:
    """``Symbol.meta["return_type"]`` as a type a receiver can be looked up
    on: the type as written, type arguments kept, without a trailing nullable
    mark (``Call?`` is a ``Call`` or nothing, and a call on it is a call on a
    ``Call``). ``None`` for anything that does not name one type: an array
    (``Call[]``, ``List<Call>[]``), a function type, an annotated type, an
    empty or non-string value."""
    if not isinstance(value, str):
        return None
    written = value.strip()
    if written.endswith(("?", "!")):
        written = written[:-1].rstrip()
    if "<" in written and not written.endswith(">"):
        return None
    head = without_type_arguments(written)
    return written if _RETURN_TYPE_NAME.fullmatch(head) else None


#: A Rust reference before the type a callee returns: ``&``, ``&mut``,
#: ``&'a``, ``&'a mut``. A method call on it auto-dereferences it, so the
#: receiver is the referent (``_rust_return_type``).
_RUST_REFERENCE = re.compile(r"&\s*(?:'\w+\s+)?(?:mut\s+)?")

#: A Rust path naming a type: ``Foo``, ``crate::a::Foo``.
_RUST_TYPE_PATH = re.compile(r"[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*")


def _rust_return_type(callee: Symbol) -> tuple[str, bool] | None:
    """A Rust callee's ``meta["return_type"]`` as a type a receiver can be
    looked up on, with whether it stands for the callee's owner (``Self``).

    The owner's ruling for Rust: a receiver is typed only from a return type
    that names the type DIRECTLY, or ``Self``. So a reference is its referent
    (``&mut SearcherBuilder``); a path is the dotted name the lookup reads
    (``crate::a::Foo`` -> ``crate.a.Foo``, found where the callee's file binds
    ``crate::a``); a head written with type arguments names the type
    (``InsertStatement<T, U::Values, Op>``); ``Self`` is the type the
    callee's ``impl`` is for, the owner its name records (``Builder::me``),
    and the caller refuses it where that owner is a trait. A wrapper is read
    as the wrapper (``Result<Foo, E>`` names ``Result``), never as what it
    wraps. ``None`` for ``impl Trait``, ``dyn Trait``, a tuple, a slice, an
    associated type (``Self::Item``), ``Self`` on a function no type owns, and
    anything else that is no path."""
    written = (callee.meta or {}).get("return_type")
    if not isinstance(written, str):
        return None
    written = written.strip()
    while (reference := _RUST_REFERENCE.match(written)) is not None:
        written = written[reference.end():].lstrip()
    if written == "Self":
        owner = member_owner(callee.name) if callee.kind == "method" else None
        return (owner, True) if owner else None
    if "<" in written and not written.endswith(">"):
        return None
    head = without_type_arguments(written)
    if not _RUST_TYPE_PATH.fullmatch(head) or head.startswith("Self::"):
        return None
    return dotted(head) + written[len(written.split("<", 1)[0]):], False


def _carrying_the_construction_mark(stub: Edge, drawn: list[Edge]) -> list[Edge]:
    """``drawn``, the edges a stub was answered with, each ``calls`` edge
    marked ``call_construct="constructor"`` when the stub is: an analyzer
    that hands a construction's initializer call to this pass (Ruby's
    ``X.new`` whose ``initialize`` an ancestor declares) states that the call
    runs the initializer a construction selected, and the answer says it as
    the analyzer's own edge would. A ``calls`` answer that already states a
    call construct keeps it."""
    if (stub.meta or {}).get("call_construct") != "constructor":
        return drawn
    for edge in drawn:
        if edge.edge_type == "calls" and "call_construct" not in (edge.meta or {}):
            edge.meta = {**(edge.meta or {}), "call_construct": "constructor"}
    return drawn


def _what_the_call_made(drawn: Iterable[Edge], types: Mapping[str, Symbol]) -> set[str]:
    """The ids of what a producing call resolved to, read off the edges its
    answer drew. The target of a ``calls`` edge is what the call made,
    except a ``calls`` edge marked ``call_construct="constructor"``: it runs
    the initializer a construction selected (``chosen_initializer_edge``),
    and what the construction made is the type its ``instantiates`` edge
    names. An ``instantiates`` edge to a type (``types``, the run's type
    index) is what a construction made; one to anything else (an
    initializer, the shape some analyzers still draw) is code the
    construction ran, and is not read."""
    return {
        e.dst for e in drawn
        if (e.edge_type == "calls" and "constructor" not in site_constructs(e.meta))
        or (e.edge_type == "instantiates" and e.dst in types)
    }


def _a_trait_among(ids: Iterable[str], class_symbols: dict[str, Symbol]) -> bool:
    """Is one of the declarations ``ids`` a trait? A trait's ``Self`` is the
    type that implements it, which no declaration of the trait says."""
    return any(class_symbols[i].kind == "trait" for i in ids)


def _return_type_read(callee: Symbol) -> tuple[str, bool] | None:
    """The type a call resolved to ``callee`` gives its result, as written
    for the lookup, and whether it stands for the callee's owner. The
    callee's language picks the reading: Rust writes references, paths and
    ``Self`` (:func:`_rust_return_type`); every other language a dotted name
    (:func:`_written_return_type`), which owns no ``Self``."""
    if callee.language == "rust":
        return _rust_return_type(callee)
    written = _written_return_type((callee.meta or {}).get("return_type"))
    return None if written is None else (written, False)


@register_linker(
    "inherited-calls-linker",
    priority=18,  # Between inheritance (15) and type_hierarchy (60).
    description=(
        "Resolves unresolved calls by walking the ancestor chain in each "
        "language's own method-resolution order: a bare call inside a class "
        "(enclosing_class hint), a call on a typed receiver "
        "(receiver_type_hint) and a call on an inherited field."
    ),
    activation=LinkerActivation(always=True),
    # CNF: the analyzers whose output can make this linker emit ANYTHING.
    # A hand-copied snapshot of ``_MRO_WALKERS`` goes stale as soon as a
    # walker is added (history: WI-rasal).
    #
    # Derived, not hand-copied, from the four emission paths:
    #   Site 1  — ``enclosing_class`` producers INTERSECT ``_MRO_WALKERS``
    #             (zig stamps the hint but has no walker; so does lua,
    #             which is declared for Site 2 and the table)
    #   Site 2  — ``receiver_type_hint`` producers; these need NO walker,
    #             because step 1 resolves the method directly on the inferred
    #             type (this is what adds ``d`` and ``kotlin``)
    #   Site 3  — ``inherited_field_receiver`` producers
    #   Table   — an analyzer that hands over ``import_scopes`` (ADR-0064): a
    #             bare call, a construction or an imported function is bound
    #             through the caller's file's table, with no hint at all
    #             (this is what adds ``perl`` and ``c``; ``lua`` hands over a
    #             table and stamps ``receiver_type_hint`` on a constructed local)
    # ``test_depends_on_producer_sets.py`` re-derives all four and fails when
    # this list drifts from the registry. Note ``_MRO_WALKERS`` is keyed on
    # ``Symbol.language``, a wider vocabulary than pass ids: its ``typescript``
    # key maps onto the ``javascript`` pass.
    #
    # There is no ``["inheritance-linker"]`` conjunct: it would be false, since
    # Site-2 step 1 binds a method the type itself declares with no inheritance edges
    # in the graph at all. Running after inheritance-linker, whose
    # extends/implements/includes edges the MRO walks traverse, is an
    # ordering, carried by ``priority=18`` against that linker's 15, which is
    # the axis for it.
    depends_on=[
        [
            "c", "clojure", "cpp", "csharp", "d", "dart", "elixir", "erlang", "go",
            "groovy", "java", "javascript", "kotlin", "lua", "objc", "ocaml",
            "perl", "php", "python", "qml", "r", "ruby", "rust",
            "rust_analyzer",  # WI-juzig: the second producer of rust
            "scala",
            "scip_go",  # the second producer of go
            "scip_java",  # the second producer of java and kotlin
            "scip_python",  # WI-nanom: the second producer of python
            "scip_typescript",  # the second producer of javascript and typescript
            "swift",
        ],
    ],
    # ADR-0057 §14.1: this pass's resolutions may demote the stub they were
    # derived from. Granted on audited evidence, not for being a linker: its
    # resolutions audit as correct and consistent with the declared
    # inheritance graph (docs/audits/0020). The sibling recovery pass is NOT
    # granted it: a material share of its edges are wrong and no shipped
    # signal separates them.
    supersedes_consumed_stub=True,
)
def link_inherited_calls(ctx: LinkerContext) -> LinkerResult:
    """See module docstring for the algorithm."""
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    # Build the inheritance index covering extends + implements + includes
    # (the includes axis is what makes Ruby `include`/`extend` mixins
    # participate alongside concrete inheritance). Edge type is preserved
    # per parent so the Java single-then-interfaces walker can prioritize
    # extends; Ruby/Groovy's insertion-order walker ignores the edge_type
    # tag.
    inheritance_index = _build_typed_inheritance_index(
        ctx.edges, _INHERITED_CALL_EDGE_TYPES, ctx.symbols,
    )

    # Type name → [class_id] map and class_id → Symbol map. The method index
    # treats these uniformly; the walker looks up methods by class_id.
    # What counts as a type is the symbol-kind registry's answer (a record, an
    # enum, an actor and a contract hold methods like a class does), plus the
    # Ruby ``module`` and the Dart ``mixin``, which are not type-like in the
    # registry's sense but are method owners here.
    type_kinds = type_like_kind_names() | {"module", "mixin"}
    class_ids_by_name: dict[str, list[str]] = {}
    # Types by the LAST segment of their name, for a name read through a
    # file's table (``_type_meant``, ``_declaration_named``). Java and Kotlin
    # name a nested type ``Outer.Inner``, and a file writes it ``Inner``
    # (inside ``Outer``, or imported) as well as ``Outer.Inner``: the scope
    # walk compares qualified names, so the index has only to offer every
    # type whose name ends so.
    types_by_last_name: dict[str, list[str]] = {}
    class_symbols: dict[str, Symbol] = {}
    # The templates some declaration specializes (C++ ``template <> struct
    # Tp<int>``), by dotted qualified name: ``_type_meant`` asks.
    specialized: set[str] = set()
    for s in ctx.symbols:
        if s.kind in type_kinds:
            template = specialized_template(s.qualified_name or "")
            if template is not None:
                specialized.add(dotted(template))
            class_ids_by_name.setdefault(s.name, []).append(s.id)
            types_by_last_name.setdefault(short_name(s.name), []).append(s.id)
            class_symbols[s.id] = s
    # C3 needs left-to-right base order, but a qualified in-tree base's
    # extends edge arrives out of order (recovered late by the
    # inheritance-linker). Restore each Python class's source base order from
    # meta['base_classes'] before the C3 walker consumes the index (WI-hiziz).
    _reorder_python_bases_by_source(inheritance_index, class_symbols)
    # What each class's body declares (``_declared_before_defined``), made
    # once here rather than read from the member lists at every call.
    declared_names: dict[str, frozenset[str]] = {}
    for class_id, class_symbol in class_symbols.items():
        names = declared_member_names(class_symbol)
        if names:
            declared_names[class_id] = names
    # Read by class (``_RunMethods``): a call costs the classes its walk
    # visits, not every class of the run that holds the name.
    method_index = _RunMethods(build_method_index(
        ctx.symbols, class_ids_by_name, class_symbols,
    ))
    # Members that are not methods and can still be what a call invokes: a
    # field or property holding a delegate (``Clock.Sleep(t)`` where ``Sleep``
    # is a ``Func<...>`` field). Looked at only after the methods, and only
    # where the type's identity is settled.
    member_index = _RunMethods(build_method_index(
        ctx.symbols, class_ids_by_name, class_symbols, kinds=_INVOKED_MEMBER_KINDS,
    ))

    # Pre-compute existing (src, dst) resolved-calls edges so we don't
    # emit a duplicate when the analyzer already covered the same target
    # directly.
    existing_call_pairs = _AnsweredPairs(
        (e.src, e.dst)
        for e in ctx.edges
        if e.edge_type == "calls" and e.is_resolved
    )

    symbol_by_id: dict[str, Symbol] = {s.id: s for s in ctx.symbols}

    # Functions by (module, name), for a call to a function by its imported
    # name: the file, and the directory an import may name instead
    # (``module_keys``). Built only when some file's table names files.
    functions_in_file: dict[tuple[str, str], list[Symbol]] = {}
    # The other declarations a call can invoke by name (``_INVOKED_BY_NAME_KINDS``),
    # asked only where the file declares no function of the name.
    others_in_file: dict[tuple[str, str], list[Symbol]] = {}
    if any(s.module_kind == MODULES_ARE_FILES for s in ctx.import_scopes.values()):
        for s in ctx.symbols:
            index = (
                functions_in_file if _is_a_callable_function(s)
                else others_in_file if s.kind in _INVOKED_BY_NAME_KINDS else None
            )
            if index is not None:
                for module in module_keys(s.path):
                    index.setdefault((module, s.name), []).append(s)

    # Functions by short name, and the constructions already bound, for a
    # declaration named by a bare call or a ``new`` (``_declaration_named``).
    # Built only when some file's table names namespaces.
    functions_by_name: dict[str, list[Symbol]] = {}
    members_by_name: dict[str, list[Symbol]] = {}
    existing_constructions = _AnsweredPairs()
    if any(s.module_kind != MODULES_ARE_FILES for s in ctx.import_scopes.values()):
        for s in ctx.symbols:
            if _is_a_callable_function(s):
                functions_by_name.setdefault(short_name(s.name), []).append(s)
            elif s.kind == "method" or s.kind in _INVOKED_MEMBER_KINDS:
                members_by_name.setdefault(short_name(s.name), []).append(s)
        existing_constructions = _AnsweredPairs(
            (e.src, e.dst) for e in ctx.edges
            if e.edge_type == "instantiates" and e.is_resolved
        )

    # What the run has answered: the pairs already reached, the stubs on
    # which a visible name was refused, with what it was among
    # (``LinkerResult.refused``; the registry states it on the stub), and the
    # constructions this run bound to a type whose language chooses an
    # initializer per site (``chooses_initializer``): each further site of the
    # pair gets its edge too, so that the fold leaves every site's line on the
    # one edge and a walk can read each site's own choice. A producing call of
    # a receiver origin is answered against a scratch ledger instead
    # (``_Ledger.scratch``): what the run already holds must not suppress the
    # answer, and what is found there is drawn nowhere and refused nowhere.
    refused: list[tuple[str, list[str]]] = []
    ledger = _Ledger(existing_call_pairs, existing_constructions, refused, set())

    # The world ``argument_fit`` judges in, built at the first stub that
    # states its arguments (``ArgumentTypes``).
    argument_types: ArgumentTypes | None = None

    def narrowing(edge: Edge, caller: Symbol) -> Callable[[list[Symbol]], list[Symbol]] | None:
        """The step after the count for this stub's call: the overloads of
        the type arguments it writes (``overload_arity.by_type_arguments``),
        then of its arguments (``overload_arity.best_by_arguments``); or
        ``None`` when the stub states neither. An argument stated by its
        origin is typed as a receiver's origin is, and only when the stated
        types leave a tie. In a language whose table reads labels or a
        member's modifiers (Swift), a :class:`_Narrowing` that also screens
        the candidates before the count: those the call reaches, its labels
        bind and no argument is a definite ``MISMATCH`` for, without a
        ``@_disfavoredOverload`` one while another remains that no stated
        fact shows cannot take the call (``overload_arity.without_disfavoured``;
        not for an initializer, whose screen is asked with ``disfavour=False``)."""
        nonlocal argument_types
        arguments = stated_arguments(edge.meta)
        written = written_type_arguments(edge.meta)
        if arguments is None:
            if not written:
                return None
            return lambda candidates: by_type_arguments(candidates, written)
        if argument_types is None:
            argument_types = ArgumentTypes(
                class_symbols, types_by_last_name, inheritance_index, ctx.import_scopes,
            )
        types = argument_types
        judge = types.judge_for(caller)

        def typed(origin: Mapping[str, Any]) -> dict[str, Any] | None:
            return argument_typed(dict(origin), caller, edge.line, types)

        def after(candidates: list[Symbol]) -> list[Symbol]:
            return best_by_arguments(
                by_type_arguments(candidates, written), arguments, judge, typed_origins=typed,
            )

        language = call_language(caller.language or "")
        table = TABLES.get(language)
        if table is None or not (table.binds_by_label or table.screens_members):
            return after
        meta = edge.meta or {}
        on_type = (
            False if meta.get("receiver_type_hint")
            else True if meta.get("qualifier") else None
        )
        stated = arguments

        def reading(c: Symbol) -> frozenset[Any] | None:
            # Every table that screens members binds by label (test_argument_fit
            # pins the set): a defensive branch.
            if not table.binds_by_label:  # pragma: no cover
                return None
            return bound_types(
                stated, (c.meta or {}).get("arg_labels"), (c.meta or {}).get(PARAMETERS_KEY),
                language=language,
            )

        def screen(
            candidates: list[Symbol], caller_id: str | None = None, disfavour: bool = True,
        ) -> list[Symbol]:
            return screened(
                candidates, stated, judge, language=language, on_type=on_type,
                caller_path=caller.path, caller_id=caller_id, disfavour=disfavour,
            )

        def prefer(
            candidates: list[Symbol], count: int | None, caller_id: str | None = None,
        ) -> list[Symbol]:
            return best_by_arity_shown(
                candidates, count, stated, judge, reading, caller_id=caller_id,
            )

        return _Narrowing(after, screen, prefer)

    def named_declaration(
        stub: Edge, caller: Symbol, table: ImportScope, ledger: _Ledger,
    ) -> tuple[Symbol, str] | None:
        """The declaration the stub's bare name means from the caller's file
        and the rule that scoped it, or ``None`` (``_declaration_named``)."""
        constructs = stub.edge_type == "instantiates"
        return _declaration_named(
            stub_callee_name(stub) or "",
            caller, table, ctx.import_scopes, functions_by_name, members_by_name,
            types_by_last_name, class_symbols,
            functions=not constructs,
            types=constructs or (caller.language or "") in _BARE_CALL_MAY_NAME_A_TYPE,
            argument_count=(stub.meta or {}).get("argument_count"),
            on_tie=lambda tied: ledger.refused.append((stub.id, [s.id for s in tied])),
            narrow=narrowing(stub, caller),
        )

    def constructs(stub: Edge, target: Symbol) -> bool:
        """Whether the stub, bound to ``target``, is a construction: a
        ``new`` (an ``instantiates`` stub), or a call that names a type in a
        language that constructs so (``construction.constructed_by_a_call``;
        Kotlin ``Request(url)``)."""
        if stub.edge_type == "instantiates":
            return True
        caller = symbol_by_id.get(stub.src)
        return caller is not None and constructed_by_a_call(target, caller.language or "")

    def held(stub: Edge, target: Symbol, ledger: _Ledger, *, retyped: bool) -> bool:
        """Whether the run already holds the stub's pair with ``target``:
        among the constructions for a construction, the calls otherwise, and
        for a call re-typed as a construction among both, so that one pair
        never has a ``calls`` record and an ``instantiates`` one. The
        initializer a construction written as a call selects is asked as
        re-typed (:func:`chosen_initializer_edge`): its edge is a ``calls``,
        drawn neither twice nor beside an ``instantiates`` record of the
        pair. A pair held
        states the stub as consumed against it (``_AnsweredPairs.answered``),
        whether or not the caller then draws its edge (a later site of a pair
        bound here is drawn and stated both)."""
        construction = retyped or stub.edge_type == "instantiates"
        pairs = ledger.constructions if construction else ledger.calls
        return pairs.answered(stub, target.id) or (
            retyped and ledger.calls.answered(stub, target.id)
        )

    def bound_to(stub: Edge, target: Symbol, scoped: str, ledger: _Ledger) -> Edge | None:
        """The stub's edge to the declaration it names, or ``None`` when that
        pair is already held (the stub is then stated as consumed). A call
        that constructs (:func:`constructs`) is drawn ``instantiates``."""
        retyped = stub.edge_type != "instantiates" and constructs(stub, target)
        construction = retyped or stub.edge_type == "instantiates"
        pair = (stub.src, target.id)
        # ``held`` first: a pair already held states the stub as consumed
        # even where the edge is drawn below (a later site of a pair bound
        # here), so a stub record no drawn edge names is still demoted.
        if held(stub, target, ledger, retyped=retyped) and (
            pair not in ledger.constructions_bound_here
        ):
            return None
        (ledger.constructions if construction else ledger.calls).add(pair)
        if construction and chooses_initializer(target.language or ""):
            ledger.constructions_bound_here.add(pair)
        return Edge.create(
            src=stub.src, dst=target.id,
            edge_type="instantiates" if construction else stub.edge_type,
            line=stub.line, origin=PASS_ID, origin_run_id=run.execution_id,
            evidence_type=_evidence_of(stub),
            is_resolved=True, derived_from=[stub.id, target.id],
            resolved_by=scoped,
        )

    def bound_edges(stub: Edge, target: Symbol, scoped: str, ledger: _Ledger) -> list[Edge]:
        """The stub's edges to the declaration ``target``: :func:`bound_to`'s
        and, for a construction, the marked ``calls`` edge straight to the
        initializer it selects (:func:`chosen_initializer_edge`)."""
        drawn = [bound_to(stub, target, scoped, ledger)]
        if constructs(stub, target):
            drawn.append(chosen_initializer_edge(stub, target, scoped, ledger))
        return [edge for edge in drawn if edge is not None]

    def named_declaration_edges(
        stub: Edge, caller: Symbol, table: ImportScope, ledger: _Ledger,
    ) -> list[Edge]:
        """The stub bound to the declaration its bare name means from the
        caller's file, or ``[]`` (``_declaration_named``)."""
        answer = named_declaration(stub, caller, table, ledger)
        return [] if answer is None else bound_edges(stub, *answer, ledger)

    initializers_by_declared_owner: dict[tuple[str, str], list[Symbol]] | None = None

    def initializers_declared_under(constructed: Symbol) -> list[Symbol]:
        """The initializers of ``constructed``'s language whose qualified name
        is the type's qualified name plus one segment. The table is built at
        the first construction that asks."""
        nonlocal initializers_by_declared_owner
        if initializers_by_declared_owner is None:
            initializers_by_declared_owner = {}
            for s in ctx.symbols:
                language = s.language or ""
                owner = member_owner(s.qualified_name or "")
                if owner and chooses_initializer(language) and is_initializer(
                    s.kind, s.name, language,
                ):
                    initializers_by_declared_owner.setdefault((language, owner), []).append(s)
        return initializers_by_declared_owner.get(
            (constructed.language or "", constructed.qualified_name or ""), [],
        )

    members_written_in: dict[str, list[Symbol]] | None = None

    def written_in_the_type(constructed: Symbol) -> list[Symbol]:
        """The initializers a construction of ``constructed`` may run, in a
        language that writes every one in the type's body
        (``_INITIALIZERS_WRITTEN_IN_THE_TYPE``): the ``constructor`` members
        the type ``contains`` whose span lies inside its own, and an
        ``operator fun invoke`` so contained. A companion's ``invoke`` runs
        for a call of the type's name instead of a constructor when it takes
        the arguments; an instance's never does; but both are contained by
        the class with one name, kind and modifiers (the companion object has
        no symbol, and its label is only hashed into the stable id), so the
        map does not tell them apart, and every one competes: a tie with a
        constructor, the safe direction. A ``contains`` edge to a member outside the type's span
        (the containment linker roots a member of another file at the first
        namesake of its owner) is not read. Built at the first construction
        that asks."""
        nonlocal members_written_in
        if members_written_in is None:
            members_written_in = {}
            for e in ctx.edges:
                if e.edge_type != "contains":
                    continue
                owner, member = symbol_by_id.get(e.src), symbol_by_id.get(e.dst)
                if (
                    owner is not None and member is not None
                    and owner.language in _INITIALIZERS_WRITTEN_IN_THE_TYPE
                    and member.path == owner.path and _within(member.span, owner.span)
                    and (
                        is_initializer(member.kind, member.name, member.language or "")
                        or _is_invoke_operator(member)
                    )
                ):
                    members_written_in.setdefault(owner.id, []).append(member)
        return members_written_in.get(constructed.id, [])

    worlds: dict[str, ConstructionWorld] = {}

    def named_after_the_type(language: str) -> ConstructionWorld:
        """The run's types and initializers of ``language`` by name
        (``construction.world_of``), for a language whose initializers are
        named after their type (``_INITIALIZERS_NAMED_AFTER_THE_TYPE``) and
        for its protocols' default implementations. Built at the first ask."""
        if language not in worlds:
            worlds[language] = world_of(ctx.symbols, ctx.import_scopes, language, type_kinds)
        return worlds[language]

    def requirement_standing(
        tied: list[str], owner_id: str | None, start_id: str,
    ) -> Symbol | None:
        """Which of a tie stands for the call (``_try_resolve``'s
        ``standing``): the protocol requirement, when the walk started at a
        protocol (the receiver's static type, or the type a bare call is
        written in) and the tie, found on a protocol, is that requirement and
        its default implementations (``protocol_defaults``). A walk from a
        concrete type keeps the tie: there Swift runs a default, not the
        requirement."""
        owner = class_symbols.get(owner_id) if owner_id is not None else None
        start = class_symbols.get(start_id)
        if owner is None or not is_protocol(start) or not is_protocol(owner):
            return None
        return requirement_standing_for(
            [symbol_by_id[member_id] for member_id in tied], owner,
            named_after_the_type(owner.language or ""),
        )

    def delegation_edges(stub: Edge, caller: Symbol, ledger: _Ledger) -> list[Edge] | None:
        """A Swift delegation, ``self.init(..)`` / ``super.init(..)`` in an
        initializer, to an initializer declared in ANOTHER file than the
        call: a ``calls`` edge (it constructs nothing) to the ONE candidate
        that takes it (``construction.initializers_taking``: the call's
        screen with ``@_disfavoredOverload`` read by no one, the count, the
        stated types), or ``[]`` with the candidates stated when several do.
        ``None``: the stub is no delegation (an ``init`` called on the type
        the enclosing type names, from an initializer, ``enclosing_class``
        stated and no receiver type or qualifier: the stub the Swift analyzer
        writes for one).

        ``self.init``: the enclosing type, the one whose body holds the
        initializer, else the one the extension's chain names from the
        caller's file (``construction._named_in``). Its candidates are its
        body's initializers and its extensions' the caller's file sees
        (``construction.initializers_by_name``), the caller left out; and as
        for a construction, nothing is drawn when an initializer the source
        does not declare may take the call
        (``construction.undeclared_initializer_competes``: a struct's
        memberwise init beside inits written only in extensions, a class's
        inherited designated inits, a protocol's or a library's).

        ``super.init``: only a DESIGNATED initializer of the superclass
        (:func:`_designated_initializers`): the ones its body declares that
        are not ``convenience`` (Symbol ``modifiers``), all of them when it
        declares one; else, inherited, the next class's up, and nothing at a
        class the run does not declare or cannot name, or one an attribute
        may give initializers (a macro).

        A delegated-to type declared in the caller's own file was the
        analyzer's to answer (``_choose_init``, its own rule): ``[]``."""
        meta = stub.meta or {}
        language = caller.language or ""
        if (
            language not in _INITIALIZERS_NAMED_AFTER_THE_TYPE
            or stub_callee_name(stub) != "init" or not meta.get("enclosing_class")
            or meta.get("qualifier") or meta.get("receiver_type_hint")
            or not is_initializer(caller.kind, caller.name, language)
        ):
            return None
        world = named_after_the_type(language)
        target = _enclosing_type(caller, world)
        if target is not None and meta.get("super_receiver"):
            target = _superclass(target, world)
        if target is None or target.path == caller.path:
            return []
        if meta.get("super_receiver"):
            placed = _designated_initializers(target, world)
        else:
            placed = initializers_by_name(target, world, caller.path)
            if placed is not None and undeclared_initializer_competes(
                target, placed, stub.meta, world,
            ):
                return []
        if placed is None:
            return []
        narrow = narrowing(stub, caller)
        screen: Callable[[list[Symbol]], list[Symbol]] | None = None
        prefer: Callable[[list[Symbol], int | None], list[Symbol]] | None = None
        if isinstance(narrow, _Narrowing):
            screen = partial(narrow.screen, caller_id=caller.id, disfavour=False)
            prefer = partial(narrow.prefer, caller_id=caller.id)
        left = initializers_taking(
            [init for init in placed if init.id != caller.id], stub.meta,
            screen=screen, prefer=prefer, after=narrow,
        )
        if len(left) != 1:
            if left:
                ledger.refused.append((stub.id, [init.id for init in left]))
            return []
        chosen = left[0]
        if ledger.calls.answered(stub, chosen.id):
            return []
        ledger.calls.add((stub.src, chosen.id))
        return [Edge.create(
            src=stub.src, dst=chosen.id, edge_type="calls", line=stub.line,
            confidence=_SITE_1_CONFIDENCE, origin=PASS_ID, origin_run_id=run.execution_id,
            evidence_type=_evidence_of(stub), is_resolved=True,
            derived_from=[stub.id, target.id], resolved_by=resolved_by.OWN_TYPE,
        )]

    def chosen_initializer_edge(
        stub: Edge, constructed: Symbol, scoped: str, ledger: _Ledger,
    ) -> Edge | None:
        """A construction's ``calls`` edge, from the constructing caller at
        the construction's line, straight to the ONE initializer of
        the constructed type it selects (``construction.chosen_initializer``:
        no undeclared initializer competing, the call's screen in a language
        whose table reads labels or modifiers, then the count, then the
        stated types; C++ ``C x(1, 2)`` to ``C::C(int, int)``), in a language
        that draws the edge (``construction.chooses_initializer``). ``None``
        when it selects none or several: the construction then reaches every
        initializer of the type.

        The candidates are the initializers the method index puts under the
        type by the type's own name (C++ ``C::C``, an out-of-line
        ``ns::C::C`` included) and the ones declared under its qualified
        name. The containment linker's ``contains`` edges are not read: it
        roots a member defined in another file at the FIRST type of its
        owner's name in the language (``containment._find_parent``), so a
        namesake's constructor would be a candidate, and drawn when it alone
        takes the count. In a language that writes every initializer in the
        type's body (Kotlin) the candidates are the ones written there
        instead (:func:`written_in_the_type`), and an ``invoke`` among them
        (a companion's or an instance's, which the map does not tell apart),
        chosen, draws nothing. In a language whose initializers are named
        after the type and may be declared in an extension in any file
        (Swift's ``T.init``), they are the ones
        ``construction.initializers_by_name`` places under the type, read
        from every initializer and every type of that name: none is chosen
        where it cannot place them (an extension's initializer beside a
        namesake of the type, or one that names another type of the name).
        The Swift row of the competitor rule reads the run through a
        ``construction.ConstructionWorld`` over the same tables.

        The edge is marked ``call_construct="constructor"``: the call runs
        the initializer a construction selected, which its endpoints do not
        say (an explicit or a delegating call of an initializer has the same
        kinds), and the construction's ``instantiates`` edge stays on the
        type. In a language that writes a construction as a call, a (caller,
        initializer) pair the run already holds, as ``calls`` or as
        ``instantiates`` (an analyzer's edge of the older shape), is not
        drawn again (the stub is stated as consumed against it), as
        :func:`bound_to` does for the type."""
        language = constructed.language or ""
        if not chooses_initializer(language):
            return None
        world: ConstructionWorld | None = None
        caller = symbol_by_id.get(stub.src)
        if language in _INITIALIZERS_WRITTEN_IN_THE_TYPE:
            initializers = {member.id: member for member in written_in_the_type(constructed)}
        elif language in _INITIALIZERS_NAMED_AFTER_THE_TYPE:
            world = named_after_the_type(language)
            placed = initializers_by_name(
                constructed, world, caller.path if caller is not None else None,
            )
            if placed is None:
                return None
            initializers = {member.id: member for member in placed}
        else:
            initializers = {
                member.id: member
                for owner_id, member in method_index.methods_by_short_name.get(
                    short_name(constructed.name), (),
                )
                if owner_id == constructed.id and is_initializer(
                    member.kind, member.name, member.language or "",
                )
            }
            for member in initializers_declared_under(constructed):
                initializers.setdefault(member.id, member)
        narrow = narrowing(stub, caller) if caller is not None else None
        screen: Callable[[list[Symbol]], list[Symbol]] | None = None
        prefer: Callable[[list[Symbol], int | None], list[Symbol]] | None = None
        if isinstance(narrow, _Narrowing) and caller is not None:
            # The screen and the count's preference of the call, from where
            # it is written (``_Narrowing``; Swift). An initializer's screen
            # does not read ``@_disfavoredOverload`` (``overload_arity.screened``).
            screen = partial(narrow.screen, caller_id=caller.id, disfavour=False)
            prefer = partial(narrow.prefer, caller_id=caller.id)
        arguments = stated_arguments(stub.meta)
        if (
            caller is not None and arguments is not None and argument_types is not None
            and rules_out_by_stated_types(language)
        ):
            # Before the count, as a filter is the same after it: an
            # initializer the stated types definitely contradict, even the
            # only one left (``construction.rules_out_by_stated_types``).
            screen = _without_a_mismatch(screen, arguments, argument_types.judge_for(caller))
        chosen = chosen_initializer(
            constructed, list(initializers.values()), stub.meta,
            screen=screen, prefer=prefer, after=narrow, world=world,
        )
        if chosen is None or _is_invoke_operator(chosen):
            return None
        if stub.edge_type != "instantiates" and held(stub, chosen, ledger, retyped=True):
            return None
        return Edge.create(
            src=stub.src, dst=chosen.id, edge_type="calls",
            line=stub.line, origin=PASS_ID, origin_run_id=run.execution_id,
            evidence_type=_evidence_of(stub), is_resolved=True,
            derived_from=[stub.id, constructed.id], resolved_by=scoped,
            meta={"call_construct": "constructor"},
        )

    def on_a_typed_receiver(
        edge: Edge, src_lang: str, written: str, settled: list[str] | None,
        ledger: _Ledger,
    ) -> list[Edge]:
        """The stub answered as Site 2 answers a receiver of the type
        ``written``: ``settled`` its declarations when the callee's place
        settled them, ``None`` for the lookup by name."""
        caller = symbol_by_id.get(edge.src)
        emitted = _try_resolve(
            edge=edge, callee_short=stub_callee_name(edge) or "",
            src_lang=src_lang,
            receiver_type_hint=written,
            inherited_field_receiver=None,
            enclosing_class=None,
            receiver_type_id=None,
            enclosing_class_id=None,
            class_ids_by_name=class_ids_by_name,
            class_symbols=class_symbols,
            method_index=method_index,
            inheritance_index=inheritance_index,
            existing_call_pairs=ledger.calls,
            run=run,
            settled_type_ids=settled,
            member_index=member_index,
            narrow=narrowing(edge, caller) if caller is not None else None,
            standing=requirement_standing if supplies_defaults_in_extensions(src_lang) else None,
            declared_names=declared_names,
        )
        if isinstance(emitted, _Tie):
            ledger.refused.append((edge.id, emitted.ids))
            return []
        if isinstance(emitted, _NameUnsettled):
            ledger.refuse_by_name(edge, emitted)
            return []
        if not isinstance(emitted, Edge):
            return []
        ledger.calls.add((emitted.src, emitted.dst))
        return [emitted]

    # (caller id, origin) -> the receiver type it gives, or ``None``. An
    # origin's answer does not depend on the line it is asked at.
    typed_origins: dict[tuple[str, str], tuple[str, list[str] | None] | None] = {}

    def receiver_typed(
        origin: dict[str, Any], caller: Symbol, line: int,
    ) -> tuple[str, list[str] | None] | None:
        """The type of the receiver a well-formed ``call`` origin states, as
        ``(written, declarations)`` (``declarations`` ``None`` for the lookup
        by name), or ``None`` when it types nothing (module docstring,
        "A receiver stated by where it came from")."""
        key = (caller.id, json.dumps(origin, sort_keys=True))
        if key not in typed_origins:
            typed_origins[key] = _one_answer(
                [result_type(t) for t in producing_targets(origin, caller, line)],
                meaning=_receiver_meaning,
            )
        return typed_origins[key]

    def producing_targets(origin: dict[str, Any], caller: Symbol, line: int) -> list[Symbol]:
        """The declaration the producing call resolves to, from the same
        caller, with the machinery a stub of it gets (``answer``) and a
        scratch ledger: ONE, or the overloads of one callable it tied among
        (ADR-0064 ruling 4), or none. A producing call on a receiver of its own is answered
        only through that receiver's type. The edges the answer drew are read
        by ``_what_the_call_made``."""
        language = caller.language or ""
        producing = make_unresolved_edge(
            language, caller.id, origin["callee"], line, PASS_ID, run.execution_id,
            argument_count=origin.get("argument_count"),
            qualifier=origin.get("qualifier"),
            receiver_type_hint=origin.get("receiver_type_hint"),
            enclosing_class=origin.get("enclosing_class"),
            super_receiver=bool(origin.get("super_receiver")),
            call_construct=origin.get("call_construct"),
        )
        scratch = _Ledger.scratch()
        inner = origin.get("receiver")
        if inner is None:
            drawn = answer(producing, scratch)
        else:
            typed = receiver_typed(inner, caller, line) if inner["kind"] == CALL else None
            if typed is None:
                return []
            drawn = on_a_typed_receiver(producing, language, *typed, scratch)
        targets = _what_the_call_made(drawn, class_symbols)
        if len(targets) == 1:
            return [symbol_by_id[targets.pop()]]
        tied = [
            [symbol_by_id[i] for i in ids]
            for stub_id, ids in scratch.refused if stub_id == producing.id
        ]
        # A tie among the overloads of ONE callable (one qualified name);
        # two packages that each supply the name are not one callable.
        return tied[0] if len(tied) == 1 and not targets and len(
            {dotted(t.qualified_name or "") for t in tied[0]},
        ) == 1 else []

    def result_type(target: Symbol) -> tuple[str, list[str] | None] | None:
        """The type a call resolved to ``target`` gives its result: the type
        itself for a construction; the declared ``return_type`` read from the
        callee's place for a callable (``_type_meant`` over the callee's file's
        table; the lookup by name where that file has none or visibility
        cannot judge, as for a ``receiver_type_hint``); ``None`` otherwise."""
        if target.id in class_symbols:
            return target.name, [target.id]
        read = _return_type_read(target)
        if read is None:
            return None
        written, owner = read
        table = ctx.import_scopes.get(target.path)
        if table is None:
            # The owner's name looked up by name could be a trait's.
            return None if owner else (written, None)
        meant = _type_meant(
            written, target, table, types_by_last_name, class_symbols, ctx.import_scopes,
            specialized,
        )
        if meant is _NOT_BOUND or (
            owner and (meant is None or _a_trait_among(meant, class_symbols))
        ):
            return None
        return written, meant

    # (caller id, origin) -> the argument entry it gives, or ``None``.
    typed_arguments: dict[tuple[str, str], dict[str, Any] | None] = {}

    def argument_typed(
        origin: dict[str, Any], caller: Symbol, line: int, types: ArgumentTypes,
    ) -> dict[str, Any] | None:
        """The entry an argument stated by its ``origin`` is judged as: the
        producing call resolved as for a receiver's origin
        (``producing_targets``), and the type its target gives, with the
        declarations that type means from the TARGET's place, where it is
        written (``argument_fit.MEANT_KEY``). A type the repository does not
        declare (a builtin, a library's) means none; one written as no name
        (an array) is judged as written. ``None`` when nothing is typed."""
        key = (caller.id, json.dumps(origin, sort_keys=True))
        if key not in typed_arguments:
            typed_arguments[key] = _one_answer(
                [_entry_typed_by(t, types) for t in producing_targets(origin, caller, line)],
                meaning=_argument_meaning,
            )
        return typed_arguments[key]

    def _entry_typed_by(target: Symbol, types: ArgumentTypes) -> dict[str, Any] | None:
        if target.id in class_symbols:
            return {"type": target.name, MEANT_KEY: Meant(frozenset({target.id}))}
        written = (target.meta or {}).get("return_type")
        if not isinstance(written, str) or not written.strip():
            return None
        # A type that stands for the callee's owner (Rust's ``Self``) is not
        # judged here: no language that states arguments writes one.
        read = _return_type_read(target)
        name = read[0] if read is not None and not read[1] else None
        meant = types.meant(name, target) if name is not None else None
        entry: dict[str, Any] = {"type": written.strip()}
        if meant is not None:
            entry[MEANT_KEY] = meant
        return entry

    def answer(edge: Edge, ledger: _Ledger) -> list[Edge]:
        """The edges an unresolved ``calls`` / ``instantiates`` stub resolves
        to, recorded in ``ledger``; ``[]`` when it stays open."""
        meta = edge.meta or {}
        if receiver_varies_by_site(meta):
            # The sites this stub stands for differ about their receiver,
            # so a hint or qualifier missing below is not a bare call.
            return []
        if edge.edge_type == "instantiates":
            # ``new T()``: the one thing this linker does with a construction
            # is to say which type the written name means (ADR-0064).
            constructor = symbol_by_id.get(edge.src)
            table = ctx.import_scopes.get(constructor.path) if constructor else None
            if constructor is not None and table is not None and (
                table.module_kind != MODULES_ARE_FILES
            ):
                found = named_declaration(edge, constructor, table, ledger)
                if found is not None:
                    return bound_edges(edge, *found, ledger)
            return []

        # Dispatch by hint kind, in specificity order:
        # 1. Site 3 (inherited-field-receiver + enclosing_class) — most
        #    constrained call shape (receiver is a field on a parent).
        # 2. Site 2 (receiver_type_hint) — typed local variable receiver.
        # 3. Site 1 (enclosing_class only) — bare / ``this`` call.
        # Each edge produces at most one resolved edge from this linker.
        receiver_type_hint = meta.get("receiver_type_hint")
        inherited_field_receiver = meta.get("inherited_field_receiver")
        enclosing_class = meta.get("enclosing_class")
        # The concrete class ids the producer threaded alongside the name
        # hints: an AUTHORITATIVE enclosing-class id, and a
        # within-file-uniqueness-gated receiver-type id. Consumed by the Site
        # resolvers to skip the same-short-name ambiguity guard precisely. The
        # Site-3 field-TYPE id rides the parent class symbol's meta, not here.
        # (history: WI-supat)
        receiver_type_id = meta.get("receiver_type_id")
        enclosing_class_id = meta.get("enclosing_class_id")
        # The owner the call site names (``Util`` in ``Util.Helper()``): a
        # call fact of ADR-0064, read only where the file handed over a table.
        qualifier = meta.get("qualifier")

        src_sym = symbol_by_id.get(edge.src)
        if src_sym is not None and src_sym.language:
            # An ObjC send in a C++ function of an Objective-C++ file is an
            # ObjC call (``stub_call_language``): its caller is read in ObjC.
            stub_lang = stub_call_language(src_sym.language, edge.dst.split(":", 1)[0])
            if stub_lang != src_sym.language:
                src_sym = replace(src_sym, language=stub_lang)
        src_lang = src_sym.language if src_sym else None
        if src_sym is None or src_lang is None:
            return []
        delegated = delegation_edges(edge, src_sym, ledger)
        if delegated is not None:
            return delegated
        if not judges(call_language(src_lang)) and tied_callables(
            meta, lambda i: symbol_by_id[i].qualified_name if i in symbol_by_id else None,
        ):
            # The analyzer left the call tied among one callable's overloads,
            # and nothing here judges them (module docstring).
            return []

        # Where an untyped receiver came from (``receiver_origin``), read
        # only where nothing else says what the receiver is. Typed: the call
        # is Site 2's on that type. Not typed: the stub goes on below as a
        # stub without the key does.
        origin = stated_origin(meta)
        if (
            origin is not None and origin["kind"] == CALL
            and not (
                receiver_type_hint or qualifier or inherited_field_receiver
                or meta.get("super_receiver")
            )
        ):
            typed = receiver_typed(origin, src_sym, edge.line)
            if typed is not None:
                return on_a_typed_receiver(edge, src_lang, *typed, ledger)

        # A function called by its imported name (ADR-0064). The table of a
        # language whose imports name files says which file's function the
        # name, or the qualifier, stands for. It comes first: a qualifier that
        # is a namespace binding of the file names a module, not a type.
        scope = ctx.import_scopes.get(src_sym.path)
        if (
            scope is not None and scope.module_kind == MODULES_ARE_FILES
            and not (receiver_type_hint or inherited_field_receiver)
            # A call written on a receiver (``x.merge()``) is not a call of
            # the function a same-named import binds; a qualifier is read as
            # the namespace binding it may be.
            and (qualifier or (edge.meta or {}).get("call_construct") != "method")
        ):
            callees = _imported_callees(
                stub_callee_name(edge) or "", qualifier, scope,
                (functions_in_file, others_in_file), src_lang, ctx.import_scopes,
            )
            imported_edges: list[Edge] = []
            for imported in callees:
                if not ledger.calls.answered(edge, imported.id):
                    imported_edges.append(Edge.create(
                        src=edge.src, dst=imported.id, edge_type="calls",
                        line=edge.line, origin=PASS_ID, origin_run_id=run.execution_id,
                        evidence_type="ast_call_direct", is_resolved=True,
                        derived_from=[edge.id, imported.id],
                        resolved_by=resolved_by.IMPORT,
                    ))
                    ledger.calls.add((edge.src, imported.id))
            if callees:
                return imported_edges

        # A bare call in a language of declared names: once the enclosing
        # type's own members have been tried (Site 1, below), the name means
        # a function or a type visible from the caller's file.
        bare_name = (
            scope is not None and scope.module_kind != MODULES_ARE_FILES
            and not (receiver_type_hint or inherited_field_receiver or qualifier)
            and meta.get("call_construct") != "method"
            and not meta.get("super_receiver")
        )
        if not (
            receiver_type_hint or inherited_field_receiver
            or enclosing_class or qualifier
        ):
            if bare_name and scope is not None:
                return named_declaration_edges(edge, src_sym, scope, ledger)
            return []

        # WHICH type the name means (ADR-0064). The hint is a name, and a name
        # looked up among every class of the language binds a namesake when
        # the file means a library's type, and is refused when two types share
        # it. Where the caller's file handed over its import table, the table
        # and the caller's enclosing scopes say which declaration is meant;
        # that declaration is then used exactly as a producer-threaded
        # ``receiver_type_id`` is. No table: the name lookup.
        scoped_by = resolved_by.RECEIVER_TYPE
        settled_type_ids: list[str] | None = None
        if scope is not None and not inherited_field_receiver:
            named_type = receiver_type_hint
            if not named_type and qualifier:
                named_type, scoped_by = qualifier, resolved_by.QUALIFIED
            if named_type and receiver_type_id is None:
                meant = _type_meant(
                    named_type, src_sym, scope, types_by_last_name, class_symbols,
                    ctx.import_scopes, specialized,
                )
                if meant is _NOT_BOUND:
                    return []
                if meant is not None:
                    receiver_type_hint, settled_type_ids = named_type, meant
            elif not named_type and enclosing_class and enclosing_class_id is None:
                # A bare call starts at the type the caller is declared in,
                # which the caller's own qualified name identifies.
                settled_type_ids = _enclosing_type_ids(
                    src_sym, enclosing_class, class_ids_by_name, class_symbols,
                    one_file=scope.module_kind == MODULES_ARE_FILES,
                )
        if not (receiver_type_hint or inherited_field_receiver or enclosing_class):
            return []

        callee_short = stub_callee_name(edge)
        if not callee_short:
            return []

        emitted = _try_resolve(
            edge=edge, callee_short=callee_short,
            src_lang=src_lang,
            receiver_type_hint=receiver_type_hint,
            inherited_field_receiver=inherited_field_receiver,
            enclosing_class=enclosing_class,
            receiver_type_id=receiver_type_id,
            enclosing_class_id=enclosing_class_id,
            class_ids_by_name=class_ids_by_name,
            class_symbols=class_symbols,
            method_index=method_index,
            inheritance_index=inheritance_index,
            existing_call_pairs=ledger.calls,
            run=run,
            scoped_by=scoped_by,
            settled_type_ids=settled_type_ids,
            super_receiver=bool(meta.get("super_receiver")),
            member_index=member_index,
            narrow=narrowing(edge, src_sym),
            standing=requirement_standing if supplies_defaults_in_extensions(src_lang) else None,
            declared_names=declared_names,
        )
        if isinstance(emitted, _Tie):
            # The enclosing or receiving type's own overloads tie: the call
            # is left among them, not handed to a function of the name.
            ledger.refused.append((edge.id, emitted.ids))
            return []
        if isinstance(emitted, _Hidden):
            return []
        unsettled: _NameUnsettled | None = None
        if isinstance(emitted, _NameUnsettled):
            unsettled, emitted = emitted, None
        if emitted is None and bare_name and scope is not None:
            bound = named_declaration_edges(edge, src_sym, scope, ledger)
            if bound:
                return bound
        if emitted is None:
            if unsettled is not None:
                ledger.refuse_by_name(edge, unsettled)
            return []
        ledger.calls.add((emitted.src, emitted.dst))
        return [emitted]

    new_edges: list[Edge] = []
    family = call_family_edge_types()
    for edge in ctx.edges:
        if edge.is_resolved or edge.edge_type not in family:
            continue
        new_edges.extend(_carrying_the_construction_mark(edge, answer(edge, ledger)))

    run.duration_ms = int((time.time() - start_time) * 1000)
    return LinkerResult(
        symbols=[], edges=new_edges, run=run,
        consumed=existing_call_pairs.consumed + existing_constructions.consumed,
        refused=refused,
    )


# ---------------------------------------------------------------------------
# Per-Site resolvers.
# ---------------------------------------------------------------------------


#: Languages that write a construction as a call (``Request(url)``): a bare
#: call there may name a TYPE. Elsewhere a type is constructed with ``new``,
#: reported as an ``instantiates`` stub, and a bare call names a function only.
#: In Swift a type named by a bare call is the one visible from the caller,
#: so where two modules declare it the caller's own module's type is bound,
#: not whichever one a run-wide name match finds. Scala's ``Foo(x)`` is a
#: case class's or a companion object's ``apply``.
_BARE_CALL_MAY_NAME_A_TYPE = frozenset({"kotlin", "scala", "swift"})

#: Languages that write every initializer of a type in the type's body
#: (Kotlin: the primary constructor in the header, a secondary one in the
#: body): a construction's candidates are the ones the type contains within
#: its own span (``written_in_the_type`` in :func:`link_inherited_calls`).
_INITIALIZERS_WRITTEN_IN_THE_TYPE = frozenset({"kotlin"})

#: Languages whose initializers are named after their type's last name and
#: may be declared in an ``extension`` of it in any file (Swift's
#: ``Bag.init``): a construction's candidates are placed by
#: ``construction.initializers_by_name`` (``chosen_initializer_edge`` in
#: :func:`link_inherited_calls`).
_INITIALIZERS_NAMED_AFTER_THE_TYPE = frozenset({"swift"})


def _enclosing_type(caller: Symbol, world: ConstructionWorld) -> Symbol | None:
    """The type a Swift member ``caller`` belongs to: the innermost type of
    its chain whose body holds it, else (a member of an extension) the type
    the chain names from the caller's own file (``construction._named_in``),
    or ``None``."""
    owner = world.chain(caller).rsplit(".", 1)[0]
    holders = [t for t in world.types_named(_last(owner)) if world.chain(t) == owner]
    around = [t for t in holders if _inside(caller, t)]
    if around:
        return max(around, key=_start)
    if len(holders) == 1:
        return holders[0]
    return _named_in(caller.path, holders, world)


def _superclass(own: Symbol, world: ConstructionWorld) -> Symbol | None:
    """The superclass of the Swift class ``own``, as the file that declares
    it sees it: the first name of its clause (``base_classes``, the
    declaration's own entries first), when it names a repository CLASS that
    file sees, one only, or one of its own module before imported ones
    (``construction._named_in``); else ``None`` (a library superclass, a
    first name that is a protocol, a struct, two classes the file cannot
    tell apart)."""
    path = own.path
    bases = (own.meta or {}).get("base_classes") or []
    if own.kind != "class" or not bases:
        return None
    written = without_type_arguments(str(bases[0]))
    classes = [
        t for t in world.types_named(_last(written))
        if t.kind == "class" and t is not own
        and (written == world.chain(t) or written.endswith("." + world.chain(t))
             or world.chain(t).endswith("." + written))
    ]
    seen = [t for t in classes if world.sees is not None and world.sees(path, t.path)]
    if len(seen) == 1:
        return seen[0]
    return _named_in(path, seen, world) if seen else None


def _designated_initializers(cls: Symbol, world: ConstructionWorld) -> list[Symbol] | None:
    """The designated initializers of the Swift class ``cls``, which a
    ``super.init(..)`` in its subclass may run, as Swift finds them: the
    ones its BODY declares that are not ``convenience`` (an extension of a
    class adds convenience inits only), all of them when it declares one,
    whatever its own superclass is; when it declares none, it inherits its
    superclass's designated inits, asked the same way one class up.
    ``None`` when they cannot be told: the walk reaches a class an attribute
    may give initializers (``construction.attribute_may_add_initializers``,
    the competitor row's first rule: a macro's designated init would be the
    one that runs, and the class would then inherit none), or a class with
    no superclass the run declares and names (a library class
    (``NSObject``), whose inits are not seen; a root class, whose one is the
    implicit ``init()``). Only the body is read: what an extension of a
    class adds is a convenience init."""
    seen: set[str] = set()
    current: Symbol | None = cls
    while current is not None and current.id not in seen:
        seen.add(current.id)
        if attribute_may_add_initializers(current):
            return None
        chain = world.chain(current)
        designated = [
            init for init in world.initializers_named(_last(current.name))
            if _inside(init, current) and world.chain(init).rsplit(".", 1)[0] == chain
            and "convenience" not in (init.modifiers or [])
        ]
        if designated:
            return designated
        current = _superclass(current, world)
    return None


def _evidence_of(stub: Edge) -> str:
    """The evidence of an edge the pass binds a stub to: the syntax the stub
    states, not what the edge is. A ``new`` (an ``instantiates`` stub, C++'s
    construction included) is ``ast_new``; a call is ``ast_call``, also when
    it is drawn ``instantiates`` because it constructs (Kotlin
    ``Request(url)``): the name bind is as certain as when it was drawn
    ``calls``, and the confidence the evidence gives it stays what it was."""
    return "ast_new" if stub.edge_type == "instantiates" else "ast_call"


def _without_a_mismatch(
    screen: Callable[[list[Symbol]], list[Symbol]] | None,
    arguments: Sequence[Mapping[str, Any]],
    judge: Judge,
) -> Callable[[list[Symbol]], list[Symbol]]:
    """``screen`` (or none), then drop every candidate that states its
    parameters and for which some stated argument is a definite
    ``MISMATCH``. None may be left: unlike ``best_by_arguments``, which keeps
    every overload when all mismatch (a fact is wrong somewhere), a
    construction then reaches the type alone."""

    def screened_out(candidates: list[Symbol]) -> list[Symbol]:
        left = screen(candidates) if screen is not None else candidates
        return [
            c for c in left
            if PARAMETERS_KEY not in (c.meta or {}) or MISMATCH not in judge(arguments, c)
        ]

    return screened_out


def _within(inner: Span | None, outer: Span | None) -> bool:
    """Whether the span ``inner`` lies inside ``outer`` (lines and columns)."""
    if inner is None or outer is None:
        return False
    return (outer.start_line, outer.start_col) <= (inner.start_line, inner.start_col) and (
        (inner.end_line, inner.end_col) <= (outer.end_line, outer.end_col)
    )


def _is_invoke_operator(symbol: Symbol) -> bool:
    """A Kotlin ``operator fun invoke``: a call of its owner's name runs it
    when the owner's companion declares it (``V(x)``), never when the class
    itself does; the symbol does not say which."""
    return short_name(symbol.name) == "invoke" and "operator" in (symbol.modifiers or [])


_Answer = TypeVar("_Answer")


def _one_answer(
    answers: list[_Answer | None], *, meaning: Callable[[_Answer], object],
) -> _Answer | None:
    """What a producing call's result is: the answer of its one target; of
    a tie (several targets, ADR-0064 ruling 4), the first answer when every
    one MEANS the same declaration (``meaning``: the declarations an answer
    names, read from its target's own place, or ``None`` when it was not
    read there); else ``None``. ``Request.Builder().url(x).build()``: three
    ``url`` overloads tie, each returning ``Builder``; jedis's
    ``commandObjects.get(key)`` ties on ``get(String)`` / ``get(byte[])``,
    returning ``CommandObject<String>`` and ``CommandObject<byte[]>``, one
    declaration written with two type arguments."""
    if not answers or any(a is None for a in answers):
        return None
    meant = {meaning(a) for a in answers if a is not None}
    return answers[0] if len(answers) == 1 or (len(meant) == 1 and None not in meant) else None


def _receiver_meaning(typed: tuple[str, list[str] | None]) -> object:
    """The declarations a receiver's type means, when read from its place."""
    return None if typed[1] is None else frozenset(typed[1])


def _argument_meaning(entry: dict[str, Any]) -> object:
    """The declarations an argument's type means, when read from its place;
    a type no repository declaration is (a builtin) means itself as written."""
    meant = entry.get(MEANT_KEY)
    if not isinstance(meant, Meant):
        return None
    return meant if meant.ids else entry["type"]


def _declaration_named(
    written: str,
    caller: Symbol,
    scope: ImportScope,
    scopes: dict[str, ImportScope],
    functions_by_name: dict[str, list[Symbol]],
    members_by_name: dict[str, list[Symbol]],
    types_by_last_name: dict[str, list[str]],
    class_symbols: dict[str, Symbol],
    *,
    functions: bool,
    types: bool,
    argument_count: int | None = None,
    on_tie: Callable[[list[Symbol]], None] | None = None,
    narrow: Callable[[list[Symbol]], list[Symbol]] | None = None,
) -> tuple[Symbol, str] | None:
    """The function or type a bare name means from the caller's file, in a
    language of declared names, and the rule that scoped it (the edge's
    ``resolved_by``): ``type_visibility.visible_declarations`` over the
    functions and / or the types of that name in the caller's language.

    ONE declaration, or ``None``: nothing of that name is visible (a
    library's), two packages supply it, or a function and a type share the
    name in the scope that answers. Several declarations with one qualified
    name and one kind of thing are one: the overloads of a function (of those
    that can take ``argument_count`` and that the stated arguments leave,
    ``narrow``, the ONE left is bound; several are a tie, below, except in a
    language that does not judge, where the first in its file is bound) and
    the parts of a type. Where several FILES declare it, the caller's own
    file's declaration is the one meant: two scripts that each define a
    function of one name are not loaded together.

    A bare call that names no function or type may name a MEMBER the file
    IMPORTS: one imported by its name (Java ``import static
    a.b.Util.helper;``, Kotlin ``import a.b.Registry.lookup`` of an object's
    or a companion's member), or one a wildcard over a type supplies
    (``import static a.b.Util.*;``). A method, or failing one a field or
    property holding something callable (``_INVOKED_MEMBER_KINDS``). A member
    an enclosing scope declares is not bound here: the type the caller is
    declared in and its ancestors are Site 1's.

    ``argument_count``: of several declarations the name means (overloads),
    only the ones that can take that many arguments are candidates
    (``overload_arity.best_by_arity``). A type records no parameters and
    is never left out by it. The caller's own file's declarations are asked
    first, and the others only when none of them can take the count: a
    function the file defines with a default is the one a call in that file
    means, though another program's function of the name takes the count
    exactly (libzmq's ``test_pair_tcp ()``).

    ``on_tie``: told the declarations when the name is visible and is refused
    because they are not one thing (two packages supply it, or a function and
    a type share it): the candidates the stub keeps (``candidates``).

    ``narrow``: where the call states its arguments, the step after the
    count (``overload_arity.best_by_arguments``) over several overloads of a
    callable; never over a type's declarations, which are parts of one.
    Several overloads still left by a stated ``argument_count``, in a
    language that judges (``argument_fit.judges``), are a tie: ``on_tie`` is
    told them and the answer is ``None``.
    """
    language = call_language(caller.language or "")

    def same_language(symbols: Iterable[Symbol]) -> list[Symbol]:
        return [s for s in symbols if call_language(s.language or "") == language]

    def candidates(short: str) -> list[Symbol]:
        found = same_language(functions_by_name.get(short, ())) if functions else []
        if types:
            found += [
                class_symbols[class_id] for class_id in _same_language_class_ids(
                    short, language, types_by_last_name, class_symbols,
                )
            ]
        return found

    seen, scoped = visible_declarations(
        written, caller.qualified_name, scope, candidates,
        caller_path=caller.path, scopes=scopes,
    )
    if not seen and functions:
        seen, scoped = visible_declarations(
            written, caller.qualified_name, scope,
            lambda short: same_language(members_by_name.get(short, ())),
            caller_path=caller.path, scopes=scopes,
        )
        if scoped != resolved_by.IMPORT:
            return None
        seen = [s for s in seen or () if s.kind == "method"] or seen
    if not seen or scoped is None:
        return None
    by_count: Callable[..., list[Symbol]] = best_by_arity
    if isinstance(narrow, _Narrowing):
        seen = narrow.screen(seen)
        if not seen:
            return None
        by_count = narrow.prefer
    in_own_file = by_count(
        [s for s in seen if s.path == caller.path], argument_count,
    )
    seen = by_count(seen, argument_count)
    one_name = {dotted(s.qualified_name or "") for s in (*seen, *in_own_file)}
    one_kind = {s.kind == "function" for s in (*seen, *in_own_file)}
    if len(one_name) != 1 or len(one_kind) != 1:
        if on_tie is not None:
            on_tie([*seen, *in_own_file])
        return None
    meant = in_own_file or seen
    singletons = [s for s in meant if s.kind == _SINGLETON_KIND]
    if singletons and len(singletons) < len(meant):
        # A class and its companion object. A bare call ``Name(x)`` invokes
        # the object's own call member when it declares one; when it does
        # not, and for ``new Name(x)`` always, the class is constructed.
        invoked = best_by_arity([
            member for member in same_language(members_by_name.get(_SINGLETON_CALL_MEMBER, ()))
            if any(_declares(singleton, member) for singleton in singletons)
        ], argument_count) if functions else []
        meant = invoked or [s for s in meant if s.kind != _SINGLETON_KIND]
    callables = len(meant) > 1 and not any(s.id in class_symbols for s in meant)
    if narrow is not None and callables:
        meant = narrow(meant)
    if callables and isinstance(argument_count, int) and _a_tie(language, meant):
        # Overloads the count and the stated types leave several of: a tie
        # (ADR-0064 ruling 4), in a language whose overloads are chosen by
        # their parameters' types (C++ included, ``_a_tie``). Elsewhere, or
        # with no count to choose by, the first by position.
        if on_tie is not None:
            on_tie(meant)
        return None
    first = min(meant, key=lambda s: (
        s.path != caller.path, s.path, s.span.start_line if s.span else 0, s.id,
    ))
    return first, scoped


def _declares(owner: Symbol, member: Symbol) -> bool:
    """Is ``member`` a member ``owner`` itself declares: named directly under
    it, and written within its lines in its file. The name alone cannot say:
    a class and its companion object give their members one qualified name.
    The position alone cannot either: a class nested in the object declares
    its members within the object's lines (cats' ``OptionT`` has no ``apply``;
    ``OptionT.PurePartiallyApplied`` inside ``object OptionT`` has)."""
    owner_name = dotted(owner.qualified_name or "")
    return (
        bool(owner_name)
        and dotted(member.qualified_name or "").rpartition(".")[0] == owner_name
        and owner.path == member.path and owner.span is not None and member.span is not None
        and owner.span.encloses(member.span)
    )


def _imported_function(
    callee: str,
    qualifier: str | None,
    scope: ImportScope,
    functions_in_file: dict[tuple[str, str], list[Symbol]],
    language: str,
    scopes: dict[str, ImportScope],
) -> Symbol | None:
    """The function a call names through the caller's imports, in a language
    whose imports name files.

    ``callee`` an explicit binding (``import {helper as h}``; ``h()``): the
    function with the ORIGINAL name in the bound file. ``qualifier`` a
    namespace binding (``import * as util``; ``util.helper()``): the function
    ``callee`` in that file. A bare ``callee`` with no binding of its own:
    the function of that name in a file the caller's file imports wholesale
    (``use crate::schema::*;``). A file that only passes the name on (a
    barrel file, ``pub use``) is followed to the one that declares it
    (``type_visibility.declaring_files``). One function of the caller's
    language, or ``None``: no binding, a name declared nowhere the imports
    lead, or two declarations of it. (A C file's includes lead to headers
    the C++ analyzer owns: ``type_visibility.callable_in_a_named_file``.)
    """
    if qualifier:
        asked = _asked_through_a_qualifier(dotted(qualifier), callee, scope)
    else:
        bound = scope.named(callee)
        asked = (
            [(bound.module, bound.name)] if bound is not None
            else [(module, callee) for module in scope.wildcard_modules]
        )
    found: list[Symbol] = []
    for module, name in asked:
        for key in declaring_files(
            module, name, lambda f, n: (f, n) in functions_in_file, scopes,
        ):
            found += [
                f for f in functions_in_file[key]
                if callable_in_a_named_file(language, f.language or "")
                and f not in found
            ]
    return found[0] if len(found) == 1 else None


def _imported_callees(
    callee: str,
    qualifier: str | None,
    scope: ImportScope,
    indexes: tuple[dict[tuple[str, str], list[Symbol]], ...],
    language: str,
    scopes: dict[str, ImportScope],
) -> list[Symbol]:
    """The declarations a call names through the caller's imports.

    One table gives one declaration or none (:func:`_imported_function`,
    asked of each index in turn: a function of the name answers before
    another declaration invoked by name). The file's own table is asked
    first. Where it binds nothing and the file is compiled once per build
    (``ImportScope.build_variants``: a Clojure ``.cljc`` file), each build's
    table is asked, and what each build binds is a callee: ``(log/info)`` is
    ``log.clj``'s function on the JVM and ``log.cljs``'s in ClojureScript.
    In the order of the builds; a declaration two builds agree on is listed
    by each, and the caller makes one edge per pair of caller and callee.

    A file the name is only passed on through is followed by ITS own table
    (``scopes``), not by its builds: a re-export that differs per build is
    not followed.
    """
    def asked_of(table: ImportScope) -> Symbol | None:
        for index in indexes:
            found = _imported_function(callee, qualifier, table, index, language, scopes)
            if found is not None:
                return found
        return None

    own = asked_of(scope)
    if own is not None:
        return [own]
    return [found for found in map(asked_of, scope.build_variants) if found is not None]


def _is_a_callable_function(symbol: Symbol) -> bool:
    """A function a call by name can reach. Not one marked ``abstract``: a
    FUNCTION so marked is a slot that other modules fill (an Erlang
    ``-callback``, an Elixir ``@callback``), and a call written with its name
    reaches an implementation or nothing, never the slot. (An abstract METHOD
    is another matter: a call bound to a type's declared method is the
    hierarchy walk's, and is not asked here.) Counted as a candidate, a slot
    beside the function of its name would make two declarations of it (a
    tie), and a slot alone would be bound as the callee."""
    return symbol.kind == "function" and "abstract" not in (symbol.modifiers or ())


#: Declarations, other than a function, that a call invokes by their name
#: in a language whose imports name files: a macro and a multimethod are
#: called like functions. The import says which file's declaration the name
#: is. A function of the name in that file answers first; a type or a method
#: is never asked here.
#:
#: NOT a variable, though a variable can hold a function (Clojure ``(def pred
#: (complement nil?))``; JavaScript ``const writeFile =
#: promisify(fs.writeFile)``): a call bound to the variable hides what the
#: variable holds from the passes that read call targets: the taint pass
#: would match a bound variable ``.../fs.js:writeFile`` to the catalogued
#: ``fs.writeFile`` by its file name while the I/O classification sees
#: nothing, a disagreement ``test_io_taint_agreement`` rejects. Such a call
#: stays open.
_INVOKED_BY_NAME_KINDS = ("macro", "multimethod")


def _asked_through_a_qualifier(
    qualifier: str, callee: str, scope: ImportScope,
) -> list[tuple[str, str]]:
    """The (module, declared name) pairs a qualified call may mean in a table
    of files, most specific first; the first form that applies is the answer.

    1. The whole qualifier is a namespace binding (``util.helper()``): the
       function ``callee`` of that file.
    2. A leading part of it is (OCaml ``Vfs.Inode.file``: ``Vfs`` is
       ``vfs.ml``, ``Inode`` a module declared inside it): the rest goes in
       front of the callee, which is how a function of a module declared in a
       file is named there (``Inode.file``). The LONGEST bound part decides.
    3. No part of it is: the qualifier may be a module that a file imported
       wholesale declares (``open Vmnet``; ``Init.marshal``): each such file
       is asked for ``qualifier.callee``. Two that both declare it are a tie
       (the caller keeps one function or none).
    """
    parts = qualifier.split(".")
    for bound in range(len(parts), 0, -1):
        modules = scope.namespaces(".".join(parts[:bound]))
        if modules:
            # Several files under one binding (Dart's imports sharing a
            # prefix) are asked each; two that declare the name are a tie.
            return [(module, ".".join([*parts[bound:], callee])) for module in modules]
    return [(module, f"{qualifier}.{callee}") for module in scope.wildcard_modules]


#: Member kinds, other than a method, that a call can invoke through the
#: value they hold.
_INVOKED_MEMBER_KINDS = ("field", "property")

#: ``_type_meant``'s answer when the name means no single type from the
#: caller's place: the call stays unresolved.
_NOT_BOUND: list[str] = ["<not bound>"]


def _type_arity(symbol: Symbol) -> int | None:
    """How many type parameters the declaration takes, when its producer says
    (``meta["type_arity"]``); ``None`` when it does not."""
    arity = (symbol.meta or {}).get("type_arity")
    return arity if isinstance(arity, int) else None


def _of_arity(found: list[Symbol], arity: int | None) -> list[Symbol]:
    """``found`` narrowed to the declarations that take ``arity`` type
    parameters. Unchanged when ``arity`` is not known or any declaration does
    not record its own: an absent count is not a zero."""
    if arity is None or any(_type_arity(s) is None for s in found):
        return found
    return [s for s in found if _type_arity(s) == arity]


def _one_type(found: list[Symbol]) -> list[str] | None:
    """The ids of ``found`` when they are declarations of ONE type (a type
    declared in several files, a C# partial class, has several declarations
    and one qualified name); ``None`` when they are different types. The
    caller has already narrowed ``found`` to one arity (``_of_arity``), which
    is what keeps ``Policy`` and ``Policy<TResult>`` apart: they share the
    qualified name."""
    if len({dotted(s.qualified_name or "") for s in found}) != 1:
        return None
    return [s.id for s in found]


def _type_meant(
    written: str,
    caller: Symbol,
    scope: ImportScope,
    types_by_last_name: dict[str, list[str]],
    class_symbols: dict[str, Symbol],
    scopes: dict[str, ImportScope],
    specialized: set[str],
) -> list[str] | None:
    """The class ids ``written`` means for ``caller``, whose file's imports
    are ``scope`` (``type_visibility.visible_types``); ``scopes`` is every
    file's table, for a name that reaches the caller through a re-export.

    The ids of one type when the name is settled. ``_NOT_BOUND`` when no
    declaration of that name is visible from the caller (a library's type,
    however many namesakes the repository holds) or when two types are (a
    tie). ``None`` when visibility cannot judge (a candidate with no
    qualified name): the caller falls back to the name lookup.

    ``specialized``: the templates the run specializes. One written with its
    arguments (``Tp<T>::f()``) is ``_NOT_BOUND``: which specialization the
    arguments choose is a question of types, and the template's own members
    are not those of a specialization. The C++ analyzer answers it where the
    source does (``cpp_templates``) and then names no arguments here.
    """
    seen = _types_seen(written, caller, scope, types_by_last_name, class_symbols, scopes)
    if seen is None:
        return None
    if written_arity(written) and any(
        dotted(s.qualified_name or "") in specialized for s in seen
    ):
        return _NOT_BOUND
    return (_one_type(seen) if seen else None) or _NOT_BOUND


def _types_seen(
    written: str,
    caller: Symbol,
    scope: ImportScope,
    types_by_last_name: dict[str, list[str]],
    class_symbols: dict[str, Symbol],
    scopes: dict[str, ImportScope],
) -> list[Symbol] | None:
    """Every declaration ``written`` can mean for ``caller``
    (``type_visibility.visible_types``, name and arity looked up together):
    :func:`_type_meant` before it asks for ONE type. ``[]`` when none is
    visible, ``None`` when visibility cannot judge."""
    arity = written_arity(written)
    written_short = dotted(without_type_arguments(written)).rpartition(".")[2]

    def types_named(short: str) -> list[Symbol]:
        found = [
            class_symbols[class_id] for class_id in _same_language_class_ids(
                short, caller.language or "", types_by_last_name, class_symbols,
            )
        ]
        # Name and arity are looked up TOGETHER, before any scope is walked:
        # a non-generic ``Registry`` in a nearer scope does not hide the
        # ``Registry<TKey>`` the caller wrote. An alias is looked up by the
        # aliased name, which the written arity does not describe.
        return _of_arity(found, arity) if short == written_short else found

    return visible_types(
        written, caller.qualified_name, scope, types_named,
        caller_path=caller.path, scopes=scopes,
    )


def _enclosing_type_ids(
    caller: Symbol,
    enclosing_class: str,
    class_ids_by_name: dict[str, list[str]],
    class_symbols: dict[str, Symbol],
    one_file: bool = False,
) -> list[str] | None:
    """The declarations of the type ``caller`` is a member of: the classes
    named ``enclosing_class`` whose qualified name is the caller's own minus
    its last segment, or the caller's own when the caller IS that type (a
    call in a class body, outside any function: a property initialiser). ``one_file``: in a language whose imports name files a
    type is one file's declaration, so a namesake class of another file is
    another type however equal its qualified name (in a language of declared
    names it is a part of the same type: a C# partial class). ``None`` when the caller or a candidate records no
    qualified name, or none matches: the name walk is then all there is."""
    own = dotted(caller.qualified_name or "")
    owner = own if caller.id in class_symbols else own.rpartition(".")[0]
    candidates = [
        class_symbols[class_id] for class_id in _same_language_class_ids(
            enclosing_class, caller.language or "", class_ids_by_name, class_symbols,
        )
    ]
    if not owner or any(not c.qualified_name for c in candidates):
        return None
    parts = [
        c for c in candidates
        if dotted(c.qualified_name or "") == owner
        and (not one_file or c.path == caller.path)
    ]
    # A generic type and its non-generic namesake share the qualified name.
    # The caller is written inside one of them: that declaration's arity says
    # which type the others must be parts of.
    line = caller.span.start_line if caller.span else 0
    around = [
        c for c in parts
        if c.path == caller.path and c.span is not None
        and c.span.start_line <= line <= c.span.end_line
    ]
    if len(around) == 1:
        parts = _of_arity(parts, _type_arity(around[0]))
    return [c.id for c in parts] or None


def _same_language_class_ids(
    name: str,
    src_lang: str,
    class_ids_by_name: dict[str, list[str]],
    class_symbols: dict[str, Symbol],
) -> list[str]:
    """Short-name class-id candidates RESTRICTED to ``src_lang`` (INV-milud).

    ``class_ids_by_name`` is built language-agnostically: a class named
    ``Handler`` in Python and a ``Handler`` in Java collide on the same short
    name. But an inherited-/typed-receiver call in a ``src_lang`` source file
    can only bind to a ``src_lang`` class — MRO and typed-receiver dispatch
    never cross a language boundary (cross-language edges are the FFI/bridge
    linkers' job). Applying this filter at the SINGLE point where every Site
    turns a receiver / enclosing-class / field-type NAME into candidate class
    ids keeps the name path from two distinct failures:

    * **Confidently-wrong cross-language edge** — exposed at the Java
      legacy-permissive Site-2 (``_LEGACY_SITE2_LANGS``), which skips the
      same-name ambiguity guard and so would bind a Java receiver to a Python
      namesake's method (Step 1).
    * **False-negative from count pollution** — a foreign-language namesake
      inflates the strict ``len(...) > 1`` ambiguity guard, suppressing a
      legitimate same-language resolution that was never actually ambiguous.

    Every id in ``class_ids_by_name`` is a key in ``class_symbols`` (both are
    built in the same pass over ``ctx.symbols``), so the subscript is total.
    """
    return [
        cid
        for cid in class_ids_by_name.get(name, [])
        if call_language(class_symbols[cid].language or "") == call_language(src_lang)
    ]


#: The type kinds a lambda can never be passed as (``argument_fit`` rule
#: (e)): a class, an enum, a record, a struct. An interface or anything else
#: may be a functional type.
_CLASS_KINDS = frozenset({"class", "enum", "record", "struct"})


class ArgumentTypes:
    """The shared pass's answers ``argument_fit`` asks for, for every linker
    that chooses among overloads by their arguments (this one,
    ``method_call_recovery``, ``receiver_type_dispatch``): which declaration
    a written type means from a given place, a type's ancestors, and whether
    it is a class.

    A type written at a call is read from the CALLER's place, one written in
    a declaration from the CALLEE's: ``_types_seen`` over that file's import
    table. A file with no table answers only for a name no type of the
    language has (no repository declaration); any other name cannot be
    told. Ancestors are the inheritance index walked to the end; a type
    whose written base names a repository type that no parent edge reached
    (a guessed or unresolved base) makes the walk not known. Answers are
    cached: a run asks the same few types many times. Built at the first
    stub that states its arguments, so a run with none pays nothing.
    """

    def __init__(
        self,
        class_symbols: dict[str, Symbol],
        types_by_last_name: dict[str, list[str]],
        inheritance_index: dict[str, list[tuple[str, str]]],
        scopes: dict[str, ImportScope],
    ) -> None:
        self._class_symbols = class_symbols
        self._types_by_last_name = types_by_last_name
        self._inheritance_index = inheritance_index
        self._scopes = scopes
        self._meant: dict[tuple[str, str, str], Meant | None] = {}
        self._ancestors: dict[frozenset[str], frozenset[str] | None] = {}

    @classmethod
    def of(cls, ctx: LinkerContext) -> "ArgumentTypes":
        """Built from a linker's context, as :func:`link_inherited_calls`
        builds its own indexes."""
        type_kinds = type_like_kind_names() | {"module", "mixin"}
        class_symbols: dict[str, Symbol] = {
            s.id: s for s in ctx.symbols if s.kind in type_kinds
        }
        by_last: dict[str, list[str]] = {}
        for s in class_symbols.values():
            by_last.setdefault(short_name(s.name), []).append(s.id)
        return cls(
            class_symbols, by_last,
            _build_typed_inheritance_index(ctx.edges, _INHERITED_CALL_EDGE_TYPES, ctx.symbols),
            ctx.import_scopes,
        )

    def meant(self, written: str, place: Symbol) -> Meant | None:
        """Which repository declarations ``written`` means at ``place``."""
        key = (place.path, place.qualified_name or "", written)
        if key not in self._meant:
            self._meant[key] = self._look_up(written, place)
        return self._meant[key]

    def _look_up(self, written: str, place: Symbol) -> Meant | None:
        if not _RETURN_TYPE_NAME.fullmatch(without_type_arguments(written)):
            return None  # a function type, an array: no declaration's name
        table = self._scopes.get(place.path)
        if table is None:
            short = dotted(without_type_arguments(written)).rpartition(".")[2]
            named = _same_language_class_ids(
                short, place.language or "", self._types_by_last_name, self._class_symbols,
            )
            return None if named else NOT_DECLARED
        seen = _types_seen(
            written, place, table, self._types_by_last_name, self._class_symbols, self._scopes,
        )
        if seen is None:
            return None
        names = {dotted(s.qualified_name or "") for s in seen}
        return Meant(frozenset(s.id for s in seen), one=len(names) <= 1)

    def ancestors(self, ids: frozenset[str]) -> frozenset[str] | None:
        """Every ancestor of the type ``ids`` declares, or ``None`` when a
        base along the way may be a repository type no edge reached."""
        if ids not in self._ancestors:
            self._ancestors[ids] = self._walk(ids)
        return self._ancestors[ids]

    def _walk(self, ids: frozenset[str]) -> frozenset[str] | None:
        found: set[str] = set()
        queue = deque(ids)
        visited = set(ids)
        while queue:
            class_id = queue.popleft()
            if not self._states_bases(class_id):
                return None
            parents = [
                parent for parent, _type in self._inheritance_index.get(class_id, ())
                if parent in self._class_symbols
            ]
            if not self._bases_reached(class_id, parents):
                return None
            for parent in parents:
                found.add(parent)
                if parent not in visited:
                    visited.add(parent)
                    queue.append(parent)
        return frozenset(found)

    def _states_bases(self, class_id: str) -> bool:
        """Does the producer record the supertypes of a declaration of this
        kind (``LanguageTypes.kinds_without_bases``)? Of one it does not, no
        ancestor is known, which is not the same as having none."""
        symbol = self._class_symbols.get(class_id)
        table = TABLES.get(call_language(symbol.language or "")) if symbol is not None else None
        return table is None or symbol is None or symbol.kind not in table.kinds_without_bases

    def _bases_reached(self, class_id: str, parents: list[str]) -> bool:
        """Every base the type writes that the repository may declare is one
        a parent edge reached."""
        symbol = self._class_symbols.get(class_id)
        written = (symbol.meta or {}).get("base_classes") if symbol is not None else None
        if not isinstance(written, list):
            return True
        reached = {short_name(self._class_symbols[p].name) for p in parents}
        for base in written:
            if not isinstance(base, str):
                continue
            short = dotted(without_type_arguments(base.split("(", 1)[0])).rpartition(".")[2]
            if short in reached:
                continue
            if _same_language_class_ids(
                short, (symbol.language if symbol else "") or "",
                self._types_by_last_name, self._class_symbols,
            ):
                return False
        return True

    def is_class(self, ids: frozenset[str]) -> bool:
        """The type is a class, an enum, a record or a struct."""
        return bool(ids) and all(
            self._class_symbols[i].kind in _CLASS_KINDS for i in ids if i in self._class_symbols
        )

    def judge_for(self, caller: Symbol, *, on_receiver: bool = False) -> Judge:
        """``overload_arity.best_by_arguments``' judge for a call written in
        ``caller``: ``argument_fit.verdicts`` with this world."""
        language = call_language(caller.language or "")
        world = TypeWorld(
            argument_type=lambda written: self.meant(written, caller),
            parameter_type=lambda written, callee: self.meant(written, callee),
            ancestors=self.ancestors,
            is_class=self.is_class,
        )

        def judge(arguments: Sequence[Mapping[str, Any]], candidate: Symbol) -> list[str]:
            parameters = (candidate.meta or {}).get(PARAMETERS_KEY)
            return verdicts(
                arguments, parameters if isinstance(parameters, list) else [],
                language=language, world=world, callee=candidate, on_receiver=on_receiver,
                labels=(candidate.meta or {}).get("arg_labels"),
            )

        return judge


def _try_resolve(
    *,
    edge: Edge,
    callee_short: str,
    src_lang: str,
    receiver_type_hint: str | None,
    inherited_field_receiver: str | None,
    enclosing_class: str | None,
    receiver_type_id: str | None,
    enclosing_class_id: str | None,
    class_ids_by_name: dict[str, list[str]],
    class_symbols: dict[str, Symbol],
    method_index: _TypeHierarchyIndex,
    inheritance_index: dict[str, list[tuple[str, str]]],
    existing_call_pairs: _AnsweredPairs,
    run: AnalysisRun,
    scoped_by: str = resolved_by.RECEIVER_TYPE,
    settled_type_ids: list[str] | None = None,
    super_receiver: bool = False,
    member_index: _TypeHierarchyIndex | None = None,
    narrow: Callable[[list[Symbol]], list[Symbol]] | None = None,
    standing: _Standing | None = None,
    declared_names: Mapping[str, frozenset[str]],
) -> Edge | _Hidden | _Tie | _NameUnsettled | None:
    """Dispatch an unresolved edge to the right Site resolver.

    ``narrow``: the step after the argument count, for a call that states
    its arguments (``_admitting``). In a language that judges
    (``argument_fit.judges``), an edge a Site draws to a member of a tie is
    returned as the :class:`_Tie` instead: the walk found the type, and the
    type's overloads are what the call is left among. A Site's same-name
    refusal comes back as the :class:`_NameUnsettled` it returned, each
    member of such a tie standing for the whole tie.

    ``settled_type_ids``: the declarations of the ONE type the caller's file
    means (ADR-0064), for Site 2 the receiver's type and for Site 1 the type
    the caller is declared in; a Site resolver uses them in place of the
    by-name candidates and skips the same-name guard, as it does for a
    producer-threaded id.

    Returns the resolved edge (or ``None`` if no Site matches). Caller
    appends to ``new_edges`` and updates the dedupe set.

    ``receiver_type_id`` / ``enclosing_class_id`` (WI-supat) are the concrete
    class ids the producer threaded alongside the name hints; a Site resolver
    prefers a valid, same-language id over the re-globalized name (skipping the
    ambiguity guard) to recover the recall the guard sacrifices.

    ``standing``: which member of a tie stands for the call, asked before the
    tie is returned (:data:`_Standing`; a protocol requirement beside its
    default implementations, ``protocol_defaults``). A member that stands
    is drawn in place of the Site's pick, on the Site's own terms.
    """
    method_short = _extract_method_short_name(callee_short)
    if call_language(src_lang) == "rust" and (edge.meta or {}).get("call_construct") == "method":
        method_index = _taking_self(method_index, {callee_short, method_short})
    argument_count = (edge.meta or {}).get("argument_count")
    ties: _Ties | dict[str, list[str]] = {}
    if isinstance(argument_count, int):
        tying = _ties_in(call_language(src_lang))
        recorded: dict[str, list[str]] = {}
        admitted = _admitting(
            method_index, {callee_short, method_short}, argument_count, edge.src, narrow,
            recorded if tying else None, call_language(src_lang),
        )
        method_index = admitted
        if tying:
            ties = _Ties(admitted, {callee_short, method_short}, recorded)
    answered = existing_call_pairs
    if isinstance(ties, _Ties):
        # A pair answers nothing only for a member of a tie, which the
        # wrapper asks of ``ties`` member by member: wrapping a call with no
        # tie changes no answer.
        existing_call_pairs = _TiesAnswerNothing(existing_call_pairs, ties)
    emitted = _dispatched_to_a_site(
        edge=edge, callee_short=callee_short, method_short=method_short, src_lang=src_lang,
        receiver_type_hint=receiver_type_hint,
        inherited_field_receiver=inherited_field_receiver, enclosing_class=enclosing_class,
        receiver_type_id=receiver_type_id, enclosing_class_id=enclosing_class_id,
        class_ids_by_name=class_ids_by_name, class_symbols=class_symbols,
        method_index=method_index, inheritance_index=inheritance_index,
        existing_call_pairs=existing_call_pairs, run=run, scoped_by=scoped_by,
        settled_type_ids=settled_type_ids, super_receiver=super_receiver,
        member_index=member_index, declared_names=declared_names,
    )
    if isinstance(emitted, _NameUnsettled):
        return _NameUnsettled(sorted({
            tied for found in emitted.ids for tied in ties.get(found, [found])
        }))
    if isinstance(emitted, Edge) and emitted.dst in ties:
        stands = (
            standing(
                ties[emitted.dst],
                _owner_of(method_index, {callee_short, method_short}, emitted.dst),
                _walk_start(emitted),
            )
            if standing is not None else None
        )
        if stands is None:
            return _Tie(ties[emitted.dst])
        if answered.answered(edge, stands.id):
            return None
        return _redrawn(emitted, stands)
    return emitted


#: Which member of a tie stands for the call: given the tied members' ids,
#: the id of the type the tie was found on and the id of the type the Site's
#: walk started from, the member that stands, or ``None`` (the tie stays).
#: Built per run by :func:`link_inherited_calls` (``requirement_standing``).
_Standing = Callable[[list[str], "str | None", str], "Symbol | None"]


def _owner_of(index: _TypeHierarchyIndex, names: set[str], member_id: str) -> str | None:
    """The type the index files ``member_id`` under, among the entries of
    ``names`` (the tie was found there); ``None`` when it files it under
    none of them."""
    keyed = _keyed(index)
    return next(
        (
            class_id for class_id in (keyed.owner(name, member_id) for name in sorted(names))
            if class_id is not None
        ),
        None,
    )


def _walk_start(drawn: Edge) -> str:
    """The type a Site's walk started from: each Site names the stub and that
    type in ``derived_from`` (Site 1 the enclosing type, Site 2 the receiver's
    type, Site 3 the field's type), wherever on the chain the member was found."""
    derived = drawn.derived_from
    assert derived is not None, "every Site names the stub and its start"
    return derived[1]


def _redrawn(drawn: Edge, target: Symbol) -> Edge:
    """The Site's edge ``drawn``, to ``target`` instead: same caller, line,
    confidence, evidence, derivation and mark."""
    return Edge.create(
        src=drawn.src, dst=target.id, edge_type=drawn.edge_type, line=drawn.line,
        confidence=drawn.confidence, origin=drawn.origin, origin_run_id=drawn.origin_run_id,
        evidence_type=drawn.evidence_type, is_resolved=True,
        derived_from=list(drawn.derived_from), resolved_by=drawn.resolved_by,
    )


def _dispatched_to_a_site(
    *,
    edge: Edge,
    callee_short: str,
    method_short: str,
    src_lang: str,
    receiver_type_hint: str | None,
    inherited_field_receiver: str | None,
    enclosing_class: str | None,
    receiver_type_id: str | None,
    enclosing_class_id: str | None,
    class_ids_by_name: dict[str, list[str]],
    class_symbols: dict[str, Symbol],
    method_index: _TypeHierarchyIndex,
    inheritance_index: dict[str, list[tuple[str, str]]],
    existing_call_pairs: _AnsweredPairs,
    run: AnalysisRun,
    scoped_by: str,
    settled_type_ids: list[str] | None,
    super_receiver: bool,
    member_index: _TypeHierarchyIndex | None,
    declared_names: Mapping[str, frozenset[str]],
) -> Edge | _Hidden | _NameUnsettled | None:
    """The Site the stub's hints choose, over the index :func:`_try_resolve`
    narrowed for the call."""

    # Site 3 (most specific): inherited-field-receiver + enclosing_class.
    if inherited_field_receiver and enclosing_class:
        emitted = _resolve_site3(
            edge=edge, method_short=method_short,
            src_lang=src_lang,
            enclosing_class=enclosing_class,
            enclosing_class_id=enclosing_class_id,
            inherited_field_receiver=inherited_field_receiver,
            class_ids_by_name=class_ids_by_name,
            class_symbols=class_symbols,
            method_index=method_index,
            inheritance_index=inheritance_index,
            existing_call_pairs=existing_call_pairs,
            run=run,
            declared_names=declared_names,
        )
        if emitted is not None:
            return emitted
        # If Site 3 finds nothing, do NOT fall through to Site 1 — the
        # edge's call shape is "field.method", not bare-call.
        return None

    # Site 2: typed receiver.
    if receiver_type_hint:
        return _resolve_site2(
            edge=edge, method_short=method_short,
            receiver_type_hint=receiver_type_hint,
            receiver_type_id=receiver_type_id,
            src_lang=src_lang,
            class_ids_by_name=class_ids_by_name,
            class_symbols=class_symbols,
            method_index=method_index,
            inheritance_index=inheritance_index,
            existing_call_pairs=existing_call_pairs,
            run=run,
            scoped_by=scoped_by,
            settled_type_ids=settled_type_ids,
            member_index=member_index,
            declared_names=declared_names,
        )

    # Site 1: bare/this call.
    if enclosing_class:
        return _resolve_site1(
            edge=edge, callee_short=callee_short,
            src_lang=src_lang,
            enclosing_class=enclosing_class,
            enclosing_class_id=enclosing_class_id,
            class_ids_by_name=class_ids_by_name,
            class_symbols=class_symbols,
            method_index=method_index,
            inheritance_index=inheritance_index,
            existing_call_pairs=existing_call_pairs,
            run=run,
            settled_type_ids=settled_type_ids,
            super_receiver=super_receiver,
            declared_names=declared_names,
        )
    return None  # pragma: no cover  # unreachable: caller gated on any-hint


@dataclass(frozen=True)
class _NameUnsettled:
    """A Site's same-name refusal (INV-fahub): a class name on the stub
    means several same-language classes and no id settles which. ``ids``:
    the distinct callables the Site's walk finds from each of them, two or
    more (fewer is no tie and the Site returns ``None``). No edge is drawn;
    the stub, if left open, keeps them as its candidates (module docstring,
    "Same-name ambiguity guards")."""

    ids: list[str]

    @classmethod
    def among(cls, found: Iterable[Symbol | None]) -> "_NameUnsettled | None":
        """The refusal over what each namesake's walk found, or ``None``
        when fewer than two distinct callables were."""
        ids = sorted({symbol.id for symbol in found if symbol is not None})
        return cls(ids) if len(ids) > 1 else None


@dataclass(frozen=True)
class _Tie:
    """A call the argument count and the stated argument types left among
    several overloads of one type, in a language whose overloads are chosen
    by their parameters' types (``argument_fit.judges``): no edge is drawn,
    and ``ids`` are the candidates the stub keeps (ADR-0064 ruling 4)."""

    ids: list[str]


@dataclass(frozen=True)
class _Hidden:
    """A C++ call whose name a class on the walk declares and the run does not
    define (:func:`_declared_before_defined`): it runs that class's member, so
    no edge is drawn, to a base's member or to a function outside."""


class _TiesAnswerNothing(_AnsweredPairs):
    """The run's answered pairs, as a Site asks them, with the members of a
    tie answering nothing: the Site draws its edge, which the dispatcher then
    turns into the tie, instead of stating the stub consumed by a pick that
    is no answer."""

    def __init__(self, pairs: _AnsweredPairs, tied: _Ties | dict[str, list[str]]) -> None:
        super().__init__()
        self._pairs = pairs
        self._tied = tied

    def answered(self, stub: Edge, target_id: str) -> bool:
        return target_id not in self._tied and self._pairs.answered(stub, target_id)


class _Unlisted(dict[str, list[tuple[str, Symbol]]]):
    """The ``methods_by_short_name`` of an index read by class only
    (:class:`_ClassKeyed`): every reader asks a class's entries, so reading
    a name's whole list is a reader left unconverted, and fails."""

    def get(self, *_args: object, **_kwargs: object) -> Any:  # pragma: no cover - defensive
        raise TypeError("an index narrowed for one call is read by class (_by_class)")

    __getitem__ = get  # pragma: no cover - defensive


class _ClassKeyed(_TypeHierarchyIndex):
    """A method index read by class: ``entries(name, class_id)``, the
    methods of the name the class holds, in the index's order;
    ``classes(name)``, the classes that may hold some; ``owner(name,
    member_id)``, the class that holds the member. A class holds a member
    under one name only (its short name) and in one class only (the class
    is resolved from the member's own name and path, which its id
    carries)."""

    def entries(self, name: str, class_id: str) -> list[Symbol]:
        raise NotImplementedError  # pragma: no cover - abstract

    def classes(self, name: str) -> Iterable[str]:
        raise NotImplementedError  # pragma: no cover - abstract

    def owner(self, name: str, member_id: str) -> str | None:
        raise NotImplementedError  # pragma: no cover - abstract


class _RunMethods(_ClassKeyed):
    """The run's method index, also read by class. A name's holders are
    grouped by class the first time the name is asked, once per run: a
    call then costs the classes its walk visits, not every class of the
    run holding the name (``dict(holders)`` in each walker, and the
    narrowing of :func:`_admitting`, read all of them for every call).
    Made for one run and dropped with it."""

    def __init__(self, index: _TypeHierarchyIndex) -> None:
        super().__init__(
            symbol_by_id=index.symbol_by_id,
            methods_by_short_name=index.methods_by_short_name,
        )
        self._grouped: dict[str, dict[str, list[Symbol]]] = {}
        self._owners: dict[str, dict[str, str]] = {}

    def _group(self, name: str) -> dict[str, list[Symbol]]:
        grouped = self._grouped.get(name)
        if grouped is None:
            grouped = self._grouped[name] = {}
            owners = self._owners[name] = {}
            for class_id, method in self.methods_by_short_name.get(name, []):
                grouped.setdefault(class_id, []).append(method)
                owners.setdefault(method.id, class_id)
        return grouped

    def entries(self, name: str, class_id: str) -> list[Symbol]:
        return self._group(name).get(class_id, [])

    def classes(self, name: str) -> Iterable[str]:
        return self._group(name).keys()

    def owner(self, name: str, member_id: str) -> str | None:
        self._group(name)
        return self._owners[name].get(member_id)


def _keyed(index: _TypeHierarchyIndex) -> _ClassKeyed:
    """``index`` read by class: as it is when it already is, else grouped."""
    return index if isinstance(index, _ClassKeyed) else _RunMethods(index)


class _Narrowed(_ClassKeyed):
    """The methods of ``names`` in ``parent`` that ``keep`` leaves, for ONE
    call; every other name has none. ``keep(class_id, entries)`` narrows one
    class's entries, when a reader first asks of the class, and only for a
    class that has some; what it left is kept for the rest of the call."""

    def __init__(
        self, parent: _ClassKeyed, names: set[str],
        keep: Callable[[str, list[Symbol]], list[Symbol]],
    ) -> None:
        super().__init__(symbol_by_id=parent.symbol_by_id, methods_by_short_name=_Unlisted())
        self._parent = parent
        self._names = names
        self._keep = keep
        self._kept: dict[tuple[str, str], list[Symbol]] = {}

    def entries(self, name: str, class_id: str) -> list[Symbol]:
        if name not in self._names:
            return []
        kept = self._kept.get((name, class_id))
        if kept is None:
            held = self._parent.entries(name, class_id)
            kept = self._kept[(name, class_id)] = self._keep(class_id, list(held)) if held else []
        return kept

    def classes(self, name: str) -> Iterable[str]:
        return self._parent.classes(name) if name in self._names else ()

    def owner(self, name: str, member_id: str) -> str | None:
        class_id = self._parent.owner(name, member_id) if name in self._names else None
        if class_id is None or all(m.id != member_id for m in self.entries(name, class_id)):
            return None
        return class_id


class _ByClass(Mapping[str, Symbol]):
    """One name of an index as ``dict(index.methods_by_short_name[name])``
    reads it: each class holding some, to the last it holds. A class is
    narrowed (:class:`_Narrowed`) when it is looked up, so a walk costs the
    classes it visits."""

    def __init__(self, index: _ClassKeyed, name: str) -> None:
        self._index = index
        self._name = name

    def __getitem__(self, class_id: str) -> Symbol:
        held = self._index.entries(self._name, class_id)
        if not held:
            raise KeyError(class_id)
        return held[-1]

    def __iter__(self) -> Iterator[str]:
        return (c for c in self._index.classes(self._name) if self._index.entries(self._name, c))

    def __len__(self) -> int:
        return sum(1 for _ in self)

    def __bool__(self) -> bool:
        return next(iter(self), None) is not None


def _by_class(index: _TypeHierarchyIndex, name: str) -> Mapping[str, Symbol]:
    """Each class's method of ``name`` in ``index``, the last it holds, read
    by class (:class:`_ByClass`)."""
    return _ByClass(_keyed(index), name)


class _Ties:
    """The ties :func:`_admitting` records for one call, asked member by
    member. A class's tie is recorded when the class is narrowed, which is
    when a reader first asks of it; asking of a member narrows the class
    that holds it first, so a member is tied here exactly when narrowing
    every class of the run at once would have recorded it."""

    def __init__(
        self, admitted: _ClassKeyed, names: set[str], recorded: dict[str, list[str]],
    ) -> None:
        self._admitted = admitted
        self._names = sorted(names)
        self._recorded = recorded

    def _find(self, member_id: str) -> list[str] | None:
        if member_id not in self._recorded:
            for name in self._names:
                self._admitted.owner(name, member_id)
        return self._recorded.get(member_id)

    def get(self, member_id: str, default: list[str]) -> list[str]:
        found = self._find(member_id)
        return default if found is None else found

    def __contains__(self, member_id: object) -> bool:
        return isinstance(member_id, str) and self._find(member_id) is not None

    def __getitem__(self, member_id: str) -> list[str]:
        found = self._find(member_id)
        if found is None:  # pragma: no cover - asked after ``in``
            raise KeyError(member_id)
        return found


def _taking_self(index: _TypeHierarchyIndex, names: set[str]) -> _TypeHierarchyIndex:
    """The method index for ONE Rust method call ``v.f()``: the members of
    ``names`` a call on a value can run (``symbol_kinds.runs_on_a_value``,
    the rule the single-holder name step and the Rust analyzer ask too).

    An associated function (``fn execute(query: Self, conn: &mut C)``) is set
    aside before the index keeps one member per type, so a type whose impls
    declare both a method and an associated function of the name offers the
    method. A path call (``Type::f(..)``) does not come here.
    """
    return _Narrowed(_keyed(index), names, lambda _class_id, held: [
        method for method in held if runs_on_a_value(method.language or "", method.meta)
    ])


@dataclass(frozen=True)
class _Narrowing:
    """The step after the count (``after``, what :func:`_admitting` calls
    ``narrow``) and, for a language whose table reads a call's labels or a
    member's modifiers (``argument_fit``: ``binds_by_label``,
    ``screens_members``; Swift), the step BEFORE it (``screen``): the
    candidates the call's labels cannot bind (``argument_fit.binds``) or its
    shape cannot reach (``overload_arity.reaches``) are dropped before the
    count prefers the one needing the least help, so that an overload taking
    the count exactly with the wrong labels does not stand in for the one
    the labels name (``bind(host:port:) { }`` is not ``bind(to:_:_:)``). A
    candidate an argument is a definite ``MISMATCH`` for (``argument_fit``: a
    two-parameter closure against ``(Int) -> Void``) is dropped there too,
    before the count could keep it alone. Every candidate dropped leaves the type with none, as a count none takes
    does: the walk goes on to its ancestors."""

    after: Callable[[list[Symbol]], list[Symbol]]
    screen: Callable[..., list[Symbol]]
    #: The count's preference in place of ``best_by_arity``
    #: (``overload_arity.best_by_arity_shown``): the rank holds only where
    #: the facts show the preferred one takes the call.
    prefer: Callable[..., list[Symbol]]

    def __call__(self, candidates: list[Symbol]) -> list[Symbol]:
        return self.after(candidates)


#: Languages with overloads whose argument types this linker does not judge
#: (no ``argument_fit`` table): of their methods left by the count, several
#: are a tie only when they declare different parameters. Two symbols of one
#: qualified name with the same parameters are one callable: a declaration
#: and its definition, or one per platform or ``#if`` branch.
_PARAMETER_TIE_LANGUAGES = frozenset({"cpp"})


def _ties_in(language: str) -> bool:
    """Whether several overloads the count leaves are a tie in ``language``
    rather than a pick: a language that judges argument types
    (``argument_fit.judges``) or one in ``_PARAMETER_TIE_LANGUAGES``."""
    return judges(language) or language in _PARAMETER_TIE_LANGUAGES


def _a_tie(language: str, members: list[Symbol]) -> bool:
    """Whether ``members``, the overloads a call is left among, are a tie.
    In a language that judges, any two are. In C++, two are only when they
    declare different parameter types: ``static T To(const A&)`` beside
    ``static T To(const B&)`` is a tie no count settles, while a method's
    declaration beside its definition, or its ``#if`` variants, is one."""
    if len(members) < 2:
        return False
    if judges(language):
        return True
    if language not in _PARAMETER_TIE_LANGUAGES:
        return False
    return len({parameter_types(m) for m in members}) > 1


def _admitting(
    index: _TypeHierarchyIndex, names: set[str], argument_count: int, caller_id: str,
    narrow: Callable[[list[Symbol]], list[Symbol]] | None = None,
    ties: dict[str, list[str]] | None = None,
    language: str = "",
) -> _ClassKeyed:
    """The method index for ONE call: the methods of ``names`` that can take
    ``argument_count`` arguments (``overload_arity``: the parameters a method
    declares in ``meta["parameters"]``; one that declares none is of unknown
    arity and is kept).

    A type whose overloads of the name all refuse the count then holds no
    candidate, and the hierarchy walk goes on to its ancestors: an inherited
    overload is a candidate beside the type's own, in every language that
    overloads. Of a type's overloads that do take the count, only the ones
    that need the least help to take it stay (``best_by_arity``: every
    parameter given an argument, before a default, before a variadic one),
    the caller itself left out when another remains. ``narrow``: where the
    call states its arguments, the step after the count
    (``overload_arity.best_by_arguments``) over the ones still several.

    ``ties``: given in a language whose overloads are chosen by their
    parameters (``_ties_in``), each method of a type left with several
    overloads (``_a_tie`` in ``language``) is recorded there with the ids of
    all of them, a tie the dispatcher refuses (:class:`_Tie`). Otherwise
    the walkers keep the one the index lists last.

    The index returned is a view (:class:`_Narrowed`): a class is narrowed
    when a reader first asks of it, so a call costs the classes its walk
    visits rather than every class of the run holding the name, and a tie
    is recorded as its class is narrowed (:class:`_Ties` narrows the class
    of a member it is asked about first).
    """
    def keep(class_id: str, methods: list[Symbol]) -> list[Symbol]:
        if isinstance(narrow, _Narrowing):
            methods = narrow.screen(methods, caller_id)
            fitting = narrow.prefer(methods, argument_count, caller_id)
        else:
            fitting = best_by_arity(methods, argument_count, caller_id=caller_id)
        if narrow is not None and len(fitting) > 1:
            fitting = narrow(fitting)
        if ties is not None and _a_tie(language, fitting):
            ties.update((method.id, [m.id for m in fitting]) for method in fitting)
        return fitting

    return _Narrowed(_keyed(index), names, keep)


def _resolve_site1(
    *,
    edge: Edge,
    callee_short: str,
    src_lang: str,
    enclosing_class: str,
    enclosing_class_id: str | None,
    class_ids_by_name: dict[str, list[str]],
    class_symbols: dict[str, Symbol],
    method_index: _TypeHierarchyIndex,
    inheritance_index: dict[str, list[tuple[str, str]]],
    existing_call_pairs: _AnsweredPairs,
    run: AnalysisRun,
    settled_type_ids: list[str] | None = None,
    super_receiver: bool = False,
    declared_names: Mapping[str, frozenset[str]],
) -> Edge | _Hidden | _NameUnsettled | None:
    """Site 1: bare / ``this`` call → walk enclosing class's MRO.

    ``super_receiver``: the call is written on the parent (``super.m()``,
    ``base.M()``). The walk still follows the enclosing type's MRO, but the
    enclosing type's own methods are hidden from it, so the first hit is the
    nearest ancestor's.

    A same-name refusal walks from each namesake (:class:`_NameUnsettled`).
    """
    walker = _MRO_WALKERS.get(src_lang)
    if walker is None:
        return None
    # Prefer the AUTHORITATIVE concrete enclosing-class id the producer
    # threaded (an exact lexical method→class map, immune to the
    # bare-name last-write-wins clobber; WI-supat). A valid, same-language id names exactly
    # one class, so the receiver is NOT under-determined — resolve it precisely
    # and SKIP the ambiguity guard, recovering the recall the guard sacrifices
    # (both same-short-name and cross-language namesakes, since ``class_symbols``
    # is language-agnostic). ``id in class_symbols`` guards staleness; the
    # language match guards a foreign-language id keying a same-id class (belt-
    # and-suspenders: Symbol.id is language-prefixed, so this is always True for a
    # producer-stamped id — but a future shared stamp helper must not leak one).
    unsettled = False
    if settled_type_ids is not None:
        start_class_ids = settled_type_ids
    elif (
        enclosing_class_id is not None
        and enclosing_class_id in class_symbols
        and call_language(class_symbols[enclosing_class_id].language or "") == call_language(src_lang)
    ):
        start_class_ids = [enclosing_class_id]
    else:
        start_class_ids = _same_language_class_ids(
            enclosing_class, src_lang, class_ids_by_name, class_symbols,
        )
        if not start_class_ids:
            return None
        # INV-fahub ambiguity guard for Site-1. ``enclosing_class``
        # is a NAME only; in a language with module namespaces
        # (``_SITE1_STRICT_LANGS`` — Python) two in-tree classes sharing that short
        # name are DISTINCT classes, so the enclosing receiver is under-determined
        # — bias to unresolved rather than binding whichever namesake the walk hits
        # first. This is scoped to ``_SITE1_STRICT_LANGS`` (NOT "all but Java"): in
        # Ruby the same short name is a class REOPENING (one logical class), so
        # applying the guard would suppress its Site-1 resolution (INV-nilud).
        # The concrete-id path above recovers Python's guard-sacrificed
        # recall when the producer could stamp an authoritative id.
        unsettled = src_lang in _SITE1_STRICT_LANGS and len(start_class_ids) > 1
    if super_receiver:
        own = set(start_class_ids)
        method_index = _Narrowed(
            _keyed(method_index), {callee_short},
            lambda class_id, held: [] if class_id in own else held,
        )
    if unsettled:
        return _NameUnsettled.among(
            _site1_walk(
                walker, start_id, callee_short, src_lang,
                inheritance_index, class_symbols, method_index,
            )
            for start_id in start_class_ids
        )
    resolved_target: Symbol | None = None
    resolved_start_id: str = ""
    for start_id in _definitions_first(start_class_ids, class_symbols):
        if _declared_before_defined(
            start_id, callee_short, src_lang, inheritance_index, method_index, declared_names,
        ):
            return _Hidden()
        candidate = walker(
            start_id, callee_short, inheritance_index,
            method_index, _DEFAULT_DEPTH_CAP,
        )
        if candidate is not None:
            resolved_target = candidate
            resolved_start_id = start_id
            break
    if resolved_target is None:
        return None
    # INV-guviv: an external builtin base ahead of the in-tree ancestor shadows
    # the walk's resolution in Python's real MRO — bias to unresolved.
    if (
        src_lang == "python"
        and _python_stdlib_base_shadows(
            resolved_start_id, callee_short, inheritance_index,
            class_symbols, method_index,
        )
    ):
        return None
    if existing_call_pairs.answered(edge, resolved_target.id):
        return None
    return Edge.create(
        src=edge.src, dst=resolved_target.id, edge_type="calls",
        line=edge.line, confidence=_SITE_1_CONFIDENCE,
        origin=PASS_ID, origin_run_id=run.execution_id,
        evidence_type="ast_call",
        is_resolved=True,
        derived_from=[edge.id, resolved_start_id],
        resolved_by=resolved_by.OWN_TYPE,
    )


def _resolve_site2(
    *,
    edge: Edge,
    method_short: str,
    receiver_type_hint: str,
    receiver_type_id: str | None,
    src_lang: str,
    class_ids_by_name: dict[str, list[str]],
    class_symbols: dict[str, Symbol],
    method_index: _TypeHierarchyIndex,
    inheritance_index: dict[str, list[tuple[str, str]]],
    existing_call_pairs: _AnsweredPairs,
    run: AnalysisRun,
    scoped_by: str = resolved_by.RECEIVER_TYPE,
    settled_type_ids: list[str] | None = None,
    member_index: _TypeHierarchyIndex | None = None,
    declared_names: Mapping[str, frozenset[str]],
) -> Edge | _NameUnsettled | None:
    """Site 2: ``var.method()`` typed receiver, or ``Type.method()`` where the
    call site names the type (``scoped_by`` is then ``qualified``).

    Resolution:

    1. **Direct lookup** — method defined on the type itself → 0.85.
    2. **MRO walk** — method on an ancestor of the type → 0.70.

    3. **Type use** — method on neither: the call stays unresolved, and a
       language in ``_SITE2_TYPE_USE_LANGS`` (Java) gets a ``uses`` edge to
       the type symbol at 0.70, never a ``calls`` edge (module docstring,
       Site 2). It names the caller, not the call stub, in
       ``derived_from``, so the still-unresolved stub is not demoted.

    Step 2 requires the language to have an MRO walker; step 1 works
    without one.

    Two ``src_lang``-gated modes for a same-name-class collision
    (``len(type_class_ids) > 1``, WI-noham):

    * **Legacy-permissive** (``src_lang in _LEGACY_SITE2_LANGS`` — Java only):
      the first same-name class that has the method wins.
    * **Strict INV-fahub** (every other language, e.g. Python): the collision
      biases to unresolved. Only a method on the single, concretely-named
      type (step 1 / step 2 MRO) resolves. The refusal states what each
      namesake's step 1 / step 2 finds (:class:`_NameUnsettled`).
    """
    # Prefer the concrete receiver-type id the producer threaded (WI-supat).
    # It is stamped only when the type's short name is UNIQUE within the file (so
    # the bare-name inference that produced it could not have hit the wrong
    # same-file twin) and is validated here as a real, same-language
    # ``class_symbols`` key. A valid id names exactly one type, so the receiver is
    # NOT under-determined — resolve it precisely (Step 1/2) and SKIP the
    # ambiguity guard, recovering the recall the guard
    # sacrifices. Absent / stale / foreign-language → the name path below.
    unsettled = False
    if settled_type_ids is not None:
        type_class_ids = settled_type_ids
    elif (
        receiver_type_id is not None
        and receiver_type_id in class_symbols
        and call_language(class_symbols[receiver_type_id].language or "") == call_language(src_lang)
    ):
        type_class_ids = [receiver_type_id]
    else:
        type_class_ids = _same_language_class_ids(
            receiver_type_hint, src_lang, class_ids_by_name, class_symbols,
        )
        if not type_class_ids:
            return None

        # Strict INV-fahub ambiguity guard: the hint carries only a class NAME.
        # When two in-repo classes share it, the receiver is under-determined —
        # bias to unresolved instead of binding to whichever same-named class
        # happens to define the method (the concrete-id path above recovers this
        # recall precisely when the producer could stamp an authoritative id).
        unsettled = src_lang not in _LEGACY_SITE2_LANGS and len(type_class_ids) > 1

    walker = _MRO_WALKERS.get(src_lang)
    methods_by_class = _by_class(method_index, method_short)
    if unsettled:
        return _NameUnsettled.among(
            _method_on_type(
                type_class_id, method_short, src_lang, methods_by_class, walker,
                inheritance_index, class_symbols, method_index, declared_names,
            )
            for type_class_id in type_class_ids
        )

    def declared_on_the_type(member: Symbol, type_class_id: str) -> Edge:
        """The call bound to a member the type itself declares (steps 1, 2b)."""
        return Edge.create(
            src=edge.src, dst=member.id, edge_type="calls",
            line=edge.line, confidence=_SITE_2_DIRECT_CONFIDENCE,
            origin=PASS_ID, origin_run_id=run.execution_id,
            evidence_type="ast_call",
            is_resolved=True,
            derived_from=[edge.id, type_class_id],
            resolved_by=scoped_by,
        )

    # Step 1: direct method on the type.
    type_class_ids = _definitions_first(
        type_class_ids, class_symbols, on_a_value=scoped_by != resolved_by.QUALIFIED,
    )
    for type_class_id in type_class_ids:
        direct = methods_by_class.get(type_class_id)
        if direct is None:
            continue
        if existing_call_pairs.answered(edge, direct.id):
            return None
        return declared_on_the_type(direct, type_class_id)

    # Step 2: MRO walk (requires a registered walker).
    if walker is not None:
        for type_class_id in type_class_ids:
            if _declared_before_defined(
                type_class_id, method_short, src_lang, inheritance_index, method_index,
                declared_names,
            ):
                return None
            via_mro = walker(
                type_class_id, method_short, inheritance_index,
                method_index, _DEFAULT_DEPTH_CAP,
            )
            if via_mro is not None:
                # INV-guviv: skip when a builtin base shadows the resolution.
                if src_lang == "python" and _python_stdlib_base_shadows(
                    type_class_id, method_short, inheritance_index,
                    class_symbols, method_index,
                ):
                    continue
                if existing_call_pairs.answered(edge, via_mro.id):
                    return None
                return Edge.create(
                    src=edge.src, dst=via_mro.id, edge_type="calls",
                    line=edge.line,
                    confidence=_SITE_2_INHERITED_CONFIDENCE,
                    origin=PASS_ID, origin_run_id=run.execution_id,
                    evidence_type="ast_call",
                    is_resolved=True,
                    derived_from=[edge.id, type_class_id],
                    resolved_by=scoped_by,
                )

    # Step 2b: no method of that name on the type or its ancestors. Where the
    # type's identity is settled (ADR-0064), a field or property of that name
    # declared on the type is what the call invokes: the delegate it holds.
    # A type found by name alone is not evidence enough for that.
    if settled_type_ids is not None and member_index is not None:
        members = _by_class(member_index, method_short)
        for type_class_id in type_class_ids:
            member = members.get(type_class_id)
            if member is not None and not existing_call_pairs.answered(edge, member.id):
                return declared_on_the_type(member, type_class_id)

    # Step 3: the method is nowhere on the type's chain (an external base's,
    # or one the walk cannot see). The call stays unresolved; a language in
    # _SITE2_TYPE_USE_LANGS records that the caller USES the type.
    if src_lang not in _SITE2_TYPE_USE_LANGS:
        return None
    type_class_id = type_class_ids[0]
    type_sym = class_symbols.get(type_class_id)
    if type_sym is None:  # pragma: no cover
        return None
    # derived_from names the caller, not the call stub: ADR-0057 §14.1 reads
    # a stub id there as "this resolution consumed it", and this edge leaves
    # the call unresolved, so naming the stub would demote a live stub.
    # (history: WI-gupak)
    return Edge.create(
        src=edge.src, dst=type_sym.id, edge_type="uses",
        line=edge.line, confidence=_SITE_2_INHERITED_CONFIDENCE,
        origin=PASS_ID, origin_run_id=run.execution_id,
        evidence_type="ast_call",
        is_resolved=True,
        derived_from=[edge.src, type_class_id],
    )


def _resolve_site3(
    *,
    edge: Edge,
    method_short: str,
    src_lang: str,
    enclosing_class: str,
    enclosing_class_id: str | None,
    inherited_field_receiver: str,
    class_ids_by_name: dict[str, list[str]],
    class_symbols: dict[str, Symbol],
    method_index: _TypeHierarchyIndex,
    inheritance_index: dict[str, list[tuple[str, str]]],
    existing_call_pairs: _AnsweredPairs,
    run: AnalysisRun,
    declared_names: Mapping[str, frozenset[str]],
) -> Edge | _NameUnsettled | None:
    """Site 3: ``field.method()`` where ``field`` is declared on an
    ancestor of ``enclosing_class``.

    Walks the parent chain via ``_walk_parents_for_field`` to find the
    field's type, then looks up the method on that type (direct or via
    MRO walk if one is registered). Emits the bind at confidence 0.80.

    Either same-name refusal (the enclosing class, the field's type) states
    the methods found from each namesake (:class:`_NameUnsettled`); from an
    enclosing namesake, that is the field looked up from it, the classes its
    type names, and the method on each.
    """
    walker = _MRO_WALKERS.get(src_lang)
    methods_by_class = _by_class(method_index, method_short)

    def field_type_class_ids(walked: tuple[str, str | None]) -> list[str]:
        """The classes the field's type means: the concrete field-TYPE id the
        producer threaded on the parent's meta['field_type_ids'] (validated,
        same-language; WI-supat), which names exactly one type; else the
        type's name looked up as a same-language class (Java stamps no id)."""
        field_type, field_type_id = walked
        if (
            field_type_id is not None
            and field_type_id in class_symbols
            and call_language(class_symbols[field_type_id].language or "") == call_language(src_lang)
        ):
            return [field_type_id]
        return _same_language_class_ids(
            field_type, src_lang, class_ids_by_name, class_symbols,
        )

    def on_type(type_class_id: str) -> Symbol | None:
        return _method_on_type(
            type_class_id, method_short, src_lang, methods_by_class, walker,
            inheritance_index, class_symbols, method_index, declared_names,
        )

    def field_of(encl_id: str) -> tuple[str, str | None] | None:
        return _walk_parents_for_field(
            encl_id, inherited_field_receiver, inheritance_index,
            class_symbols, _DEFAULT_DEPTH_CAP, src_lang=src_lang,
        )

    # Prefer the authoritative concrete enclosing-class id (same contract as
    # Site-1; WI-supat). A valid, same-language id starts the parent-walk from
    # exactly the caller's lexical class, so the enclosing receiver is not
    # under-determined — skip the enclosing ambiguity guard. The field-TYPE
    # disambiguation below is INDEPENDENT (its own id, its own guard).
    if (
        enclosing_class_id is not None
        and enclosing_class_id in class_symbols
        and call_language(class_symbols[enclosing_class_id].language or "") == call_language(src_lang)
    ):
        encl_class_ids = [enclosing_class_id]
    else:
        encl_class_ids = _same_language_class_ids(
            enclosing_class, src_lang, class_ids_by_name, class_symbols,
        )
        if not encl_class_ids:  # pragma: no cover
            return None
        # INV-fahub ambiguity guard on the ENCLOSING class,
        # mirroring Site-1/Site-2, scoped to _SITE1_STRICT_LANGS (Python — module
        # namespaces make same-short-name classes distinct). Two same-name
        # enclosing classes would each expose different parent fields →
        # under-determined → bias to unresolved. Java/Ruby stay permissive
        # (reopening / legacy first-match).
        if src_lang in _SITE1_STRICT_LANGS and len(encl_class_ids) > 1:
            return _NameUnsettled.among(
                on_type(type_class_id)
                for encl_id in encl_class_ids
                if (walked := field_of(encl_id)) is not None
                for type_class_id in field_type_class_ids(walked)
            )

    # Find the field's type (name + optional concrete id) by walking the
    # enclosing class's parents.
    field: tuple[str, str | None] | None = None
    for encl_id in encl_class_ids:
        field = field_of(encl_id)
        if field is not None:
            break
    if field is None:
        return None

    ftids = field_type_class_ids(field)
    if not ftids:
        return None
    # The SECOND INV-fahub guard — the field's TYPE name is
    # also re-globalized; two same-short-name types are under-determined for
    # a strict language. Bias to unresolved rather than resolving the method
    # on an arbitrary namesake type (the concrete-id path above recovers this
    # recall when the producer could stamp an authoritative id, and names
    # one type).
    if src_lang in _SITE1_STRICT_LANGS and len(ftids) > 1:
        return _NameUnsettled.among(on_type(ftid) for ftid in ftids)

    # Resolve the method on the field's type (direct or MRO walk).
    resolved_target: Symbol | None = None
    resolved_field_type_id: str = ""
    for ftid in ftids:
        resolved_target = on_type(ftid)
        if resolved_target is not None:
            resolved_field_type_id = ftid
            break

    if resolved_target is None:
        return None
    # Dedup: the analyzer may already have a resolved calls edge to this target
    # (the Python producer can emit one).
    if existing_call_pairs.answered(edge, resolved_target.id):
        return None
    return Edge.create(
        src=edge.src, dst=resolved_target.id, edge_type="calls",
        line=edge.line, confidence=_SITE_3_CONFIDENCE,
        origin=PASS_ID, origin_run_id=run.execution_id,
        evidence_type="ast_call",
        is_resolved=True,
        derived_from=[edge.id, resolved_field_type_id],
        resolved_by=resolved_by.RECEIVER_TYPE,
    )


def _method_on_type(
    type_class_id: str,
    method_short: str,
    src_lang: str,
    methods_by_class: Mapping[str, Symbol],
    walker: _Walker | None,
    inheritance_index: dict[str, list[tuple[str, str]]],
    class_symbols: dict[str, Symbol],
    method_index: _TypeHierarchyIndex,
    declared_names: Mapping[str, frozenset[str]],
) -> Symbol | None:
    """The method a call on a value of ``type_class_id`` runs, as Site 2 and
    Site 3 find it: the type's own (``methods_by_class``, the narrowed index
    keyed by class), else the first on its ancestors by the language's walk.
    A Python builtin base declared ahead of the in-tree ancestor shadows the
    walk's answer (INV-guviv): ``None`` then, as with no walker."""
    direct = methods_by_class.get(type_class_id)
    if direct is not None:
        return direct
    if walker is None or _declared_before_defined(
        type_class_id, method_short, src_lang, inheritance_index, method_index, declared_names,
    ):
        return None
    via = walker(
        type_class_id, method_short, inheritance_index, method_index, _DEFAULT_DEPTH_CAP,
    )
    if via is not None and src_lang == "python" and _python_stdlib_base_shadows(
        type_class_id, method_short, inheritance_index, class_symbols, method_index,
    ):
        return None
    return via


def _declared_before_defined(
    start_id: str,
    short_name: str,
    src_lang: str,
    inheritance_index: dict[str, list[tuple[str, str]]],
    method_index: _TypeHierarchyIndex,
    declared_names: Mapping[str, frozenset[str]],
) -> bool:
    """Whether the walk from ``start_id`` (``_walk_insertion_order``) comes to
    a C++ class whose body declares ``short_name`` and that has no method of
    the name, before one that has: C++ looks no further than that class, so
    what a base has is hidden and is not what the call runs. Other languages
    write a member where they declare it. ``declared_names``: each class's
    ``declared_member_names``, made once per run."""
    if src_lang != "cpp":
        return False
    holders = _by_class(method_index, short_name)
    visited = {start_id}
    queue: deque[tuple[str, int]] = deque([(start_id, 0)])
    while queue:
        class_id, depth = queue.popleft()
        if class_id in holders:
            return False
        if short_name in declared_names.get(class_id, ()):
            return True
        for parent_id, _edge_type in inheritance_index.get(class_id, ()):
            if parent_id not in visited and depth < _DEFAULT_DEPTH_CAP:
                visited.add(parent_id)
                queue.append((parent_id, depth + 1))
    return False


def _site1_walk(
    walker: _Walker,
    start_id: str,
    callee_short: str,
    src_lang: str,
    inheritance_index: dict[str, list[tuple[str, str]]],
    class_symbols: dict[str, Symbol],
    method_index: _TypeHierarchyIndex,
) -> Symbol | None:
    """The method Site 1's walk finds from the enclosing type ``start_id``,
    or ``None``, a Python builtin base shadowing it (INV-guviv) included."""
    found = walker(start_id, callee_short, inheritance_index, method_index, _DEFAULT_DEPTH_CAP)
    if found is not None and src_lang == "python" and _python_stdlib_base_shadows(
        start_id, callee_short, inheritance_index, class_symbols, method_index,
    ):
        return None
    return found
