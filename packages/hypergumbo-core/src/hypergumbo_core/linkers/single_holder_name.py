# SPDX-License-Identifier: AGPL-3.0-or-later
"""Infrastructure linker: the last resort, a call bound by its name alone.

Why this exists
---------------
ADR-0064 moves the choice of a call's target out of the analyzers: an
analyzer binds on evidence the language itself uses and otherwise reports the
call with facts, and the shared passes decide (``inherited_calls``,
``receiver_type_dispatch``, ``method_call_recovery``). What is left after them
is a call nobody could scope: ``x.drain()`` with an ``x`` of unknown type.

Every analyzer used to answer that with a lookup of the name among
everything. The sample behind ADR-0064 (424 edges, 8 languages, judged in the
source) split that population in two: where SEVERAL declarations hold the
name the bind was wrong 57 times in 120, where ONE does it was wrong 10 times
in 96, and nine of those ten were calls that leave the repository. The first
half is a guess; the second is mostly right, and a dynamically typed language
has little else: on five JavaScript / TypeScript trees, deleting the name
lookup outright lost 11,805 resolved calls, 13 of 15 sampled ones right, and
the name had one holder in 10,652 of them.

So the name keeps ONE use, in one place, for every file whose analyzer has
adopted the pass AND screens the names of the language's own library (its
table, ``LinkerContext.import_scopes``, says so:
``ImportScope.library_names_screened``): a call no earlier linker resolved is bound
to the ONE declaration of the caller's language that has its name, and
marked ``resolved_by="name"``. Several holders: unresolved, and the stub
keeps them as its ``candidates`` (``LinkerResult.refused``). A holder is a
METHOD for a call written on a receiver (``x.drain()``) and a FUNCTION for a
bare call (``drain()``), as in the lookups this replaces and the sample that
measured them: ``cd.shout()`` on an imported object is not the module-level
function ``shout`` of the same file, whatever the name. A function declared
to be called on a receiver (a Kotlin extension ``fun Socket.closeQuietly()``,
``receiver_type_dispatch.RECEIVER_META_KEYS``) holds its name for a call on a
receiver too: beside a method of that name it makes two holders.

When the name is refused although one declaration holds it
----------------------------------------------------------
The nine-in-ten wrongs are calls whose own text points away from the
repository. The stub's facts say so, and each refuses:

* ``receiver_type_hint``: the caller named the receiver's type. If the type
  lookup did not bind the call, the type is a library's, or the method is not
  on it. ``List<T>.drain()`` is not the repository's one ``drain``.
* ``enclosing_class`` / ``super_receiver`` / ``inherited_field_receiver``: the
  hierarchy walk has answered.
* ``qualifier`` (``Owner.f()``): the caller named an owner. In a language of
  declared names (the table's modules are namespaces) the type lookup is the
  whole answer. In a language whose imports name files, the name is tried
  only when the owner's first segment is a binding of the file's table, which
  holds bindings to files of the repository only: an imported object or
  instance (``import {store} from './store'; store.drain()``), whose type the
  analyzer could not say. ``console.log()`` binds nothing. An owner that is
  a MODULE binding (``import * as util``; ``use crate::db;``) makes the
  callee a function of that module: the holder asked for is a function,
  never some type's method.
* ``receiver_origin`` of kind ``builtin_value``: the analyzer says the
  receiver is a literal or another value of the language itself. A method of
  a repository type is not called on one (``"x".drain()`` is not
  ``Pipe.drain``), so such a method is no holder for this call; a callable
  that DECLARES its receiver's type (an extension function,
  ``fun String.toHttpUrl()``) still is.
* ``receiver_origin`` of kind ``call`` whose producing call names an owner
  that is not the repository's (``let x = extlib::make(); x.drain()``;
  ``env::current_exe().unwrap().parent()``, where the chain's FIRST call
  does): the receiver is what a library returned, or what was reached from
  it, and no instance of the repository's one holder. The owner is the
  repository's when the file's table binds its first segment or the whole
  of it, when a type, a module or a value of the caller's language is
  declared under that name (a class of the caller's own file is no import;
  a method or a field of that name is no owner), or when it is a path root
  (``crate``, ``self``, ``super``, ``Self``, ``this``). Read only where the
  table's modules are files, as the rule for the stub's own ``qualifier``
  is. Any other origin of kind ``call`` (a bare producing call, a call on a
  receiver) refuses nothing: the inherited-calls linker has tried to type
  it, and a call it could not type is the population this linker exists
  for.
* A call written on a value (``call_construct == "method"``) is not bound to
  a member no call on a value can run (``symbol_kinds.runs_on_a_value``: a
  Rust associated function, ``fn open(p: &str) -> Db``), the rule the
  inherited-calls pass refused it by: the name does not undo that refusal.
* ``stdlib_member_name``: the analyzer says the language's own library
  defines this name on its types (JavaScript ``push``, ``then``,
  ``forEach``). The library is then a second holder: ``items.push(x)`` on an
  untyped ``items`` is not the repository's one ``push``.
* A stated module (``dst_ref`` with a module path, ``ir.stated_module_of``)
  on a call with no qualifier: the producer said where the callee lives
  (``require('lib').m()``), and it is not here.
* A bare call (no receiver) whose name is not a binding of the file's table:
  in the adopted languages a bare name is lexical, imported or a global, and
  the first two were tried before this pass. A name the table does bind, to a
  file that does not declare it (a re-export through a barrel file), is looked
  up by its ORIGINAL name.
* A bare call in a language of declared names (the table's modules are
  namespaces): the declared-name rule is the whole answer. An import that
  names a declaration of the repository was bound by it; one that names none
  is a library's (``import okio.buffer``), and the repository's one
  ``buffer`` is not it.

A stub the import step answered is not looked up either. That step makes
one edge per caller and target, so the second ``aid()`` in one function stays
an open stub beside the edge the first one got. Where the import the call
goes through leads to a declaration (``type_visibility.declaring_files``),
the call is answered and the name is not tried: measured on diesel before
this rule, 19 of 36 new name binds were the second ``diesel::insert_into(..)``
of a caller, bound to a method of that name.

What this does not know: that a receiver's first name is not declared in the
caller's file at all (a global such as ``document``). No stub says so; a
single ``getElementById`` in a repository would be bound to it, unless the
analyzer lists the name as the library's.

Why the analyzer must screen library names first
-------------------------------------------------
Measured on the C# adapter, which has no list of the names the base class
library defines: of 15 calls this pass newly bound, read in the source, 5
were wrong (``string.Join(..)`` on the repository's one ``Join``,
``task.AsTask()``, ``stopwatch.Start()``). JavaScript before its list was
passed on: about 15 wrong of 20 (``items.push(x)``, ``p.catch(f)``). A
receiver nobody could type is, more often than not in a typed language, a
library value. So the pass does nothing for a file whose table does not say
its analyzer screens those names; the JavaScript / TypeScript analyzer marks
them (``stdlib_member_name``), the Rust analyzer withholds the stub
(``analyzer_disclosure.SUPPRESSED_METHOD_NAMES``).

The number
----------
0.7, for every bind made here: the confidence the JavaScript analyzer gave a
method found by name, the lowest of the numbers the replaced lookups used
(owner ruling 4 of ADR-0064: a name-only match keeps its number until the
owner decides what it becomes; none gains).

Order
-----
Priority 36: after ``inherited_calls`` (18), ``receiver_type_dispatch`` (19),
``rust_trait_dispatch`` (23) and ``method_call_recovery`` (35), each of which
has better evidence than a name. A stub one of them resolved is recognised by
the resolved edge that names it in ``derived_from``, an edge of the call
family (``axis_meta_keys.call_family_edge_types``), ``calls`` or
``instantiates``.
"""

from __future__ import annotations

import time
from typing import Callable

from .. import resolved_by
from ..axis_meta_keys import call_family_edge_types
from ..ir import (
    PASS_VERSION, AnalysisRun, Edge, Symbol, make_pass_id, receiver_varies_by_site,
    stated_module_of,
)
from ..import_scope import MODULES_ARE_FILES, ImportScope
from ..type_visibility import call_language, declaring_files, dotted, module_keys
from .method_call_recovery import parse_unresolved_name, short_name
from ..receiver_origin import BUILTIN_VALUE, CALL, stated as stated_origin
from ..symbol_kinds import container_kind_names, runs_on_a_value, type_like_kind_names
from .receiver_type_dispatch import RECEIVER_META_KEYS
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerResult,
    register_linker,
    stated_as_consumed,
)

PASS_ID = make_pass_id("single-holder-name-linker")

#: What a holder of a name is, by how the call is written (module docstring).
_ON_A_RECEIVER, _BARE = "method", "function"

#: Stub facts that refuse the name: the four an earlier pass has already
#: read, and the analyzer's word that the library holds the name too.
_REFUSING_FACTS = (
    "receiver_type_hint", "enclosing_class", "super_receiver",
    "inherited_field_receiver", "stdlib_member_name",
)

_NAME_CONFIDENCE = 0.7

#: The kinds of declaration a call's owner can name: a type, a container
#: (module, namespace), or a value that holds an object.
_OWNER_KINDS = (
    type_like_kind_names() | container_kind_names() | {"namespace", "variable", "const"}
)

#: Words that begin a path into the caller's own crate, type or object.
_PATH_ROOTS = frozenset({"crate", "self", "super", "Self", "this"})


def _made_by_a_library_s_call(
    meta: dict[str, object], scope: ImportScope, declared: Callable[[str], bool],
) -> bool:
    """Whether the stub's receiver is the result of a call that names an
    owner outside the repository, or was reached from one through calls on
    its result (module docstring). ``declared(name)``: a declaration of the
    caller's language has that name."""
    if scope.module_kind != MODULES_ARE_FILES:
        return False
    origin = stated_origin(meta)
    while origin is not None and origin["kind"] == CALL:
        qualifier = origin.get("qualifier")
        if qualifier:
            owner = dotted(str(qualifier))
            head = owner.partition(".")[0]
            return not (
                head in _PATH_ROOTS
                or scope.namespace(owner) is not None
                or scope.named(head) is not None
                or scope.namespace(head) is not None
                or declared(head)
            )
        origin = origin.get("receiver")
    return False


def _holder_to_look_up(
    edge: Edge,
    scope: ImportScope,
    leads_to_a_function: Callable[[str, str], bool],
    declared: Callable[[str], bool],
) -> tuple[str, str] | None:
    """The (kind, name) whose one holder this stub may be bound to, or
    ``None`` when the stub's own text refuses the name (module docstring) or
    the stub is already answered: ``leads_to_a_function(file, name)`` says
    the import the call goes through reaches a declaration, which the import
    step binds (and, for a second call of one function from one caller,
    leaves as an open stub beside the edge it already made)."""
    meta = edge.meta or {}
    if any(meta.get(fact) for fact in _REFUSING_FACTS) or receiver_varies_by_site(meta):
        return None
    callee = parse_unresolved_name(edge.dst)
    if not callee:
        return None
    qualifier = meta.get("qualifier")
    if qualifier:
        if scope.module_kind != MODULES_ARE_FILES:
            return None
        owner = dotted(str(qualifier))
        module = scope.namespace(owner)
        if module is not None:
            # The owner is a MODULE (``util.helper()``, ``diesel::insert_into()``):
            # the callee is a function of it, never some type's method.
            return None if leads_to_a_function(module, callee) else (_BARE, callee)
        head = owner.partition(".")[0]
        if scope.named(head) is not None or scope.namespace(head) is not None:
            return _ON_A_RECEIVER, callee
        return None
    if meta.get("call_construct") == "method":
        if stated_module_of(edge) is not None or _made_by_a_library_s_call(meta, scope, declared):
            return None
        return _ON_A_RECEIVER, callee
    bound = scope.named(callee)
    if (
        bound is None or scope.module_kind != MODULES_ARE_FILES
        or leads_to_a_function(bound.module, bound.name)
    ):
        return None
    return _BARE, bound.name


def _declares_its_receiver(symbol: Symbol) -> bool:
    """Is ``symbol`` a callable that names the type it is called on (an
    extension function, a free function called with method syntax)?"""
    return any((symbol.meta or {}).get(key) for key in RECEIVER_META_KEYS)


@register_linker(
    "single-holder-name-linker",
    priority=36,  # Last of the call resolvers: after method-call-recovery (35).
    description=(
        "Binds a call no earlier pass resolved to the one method (a call on a "
        "receiver) or function (a bare call) of the caller's language that has "
        "its name (ADR-0064); refuses when "
        "the name has several holders or the call's own text points elsewhere."
    ),
    activation=LinkerActivation(always=True),
)
def link_single_holder_name(ctx: LinkerContext) -> LinkerResult:
    """See module docstring for the rule."""
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)
    new_edges: list[Edge] = []
    if not ctx.import_scopes:
        return LinkerResult(symbols=[], edges=new_edges, run=run)

    symbol_by_id: dict[str, Symbol] = {s.id: s for s in ctx.symbols}
    holders: dict[tuple[str, str, str], list[Symbol]] = {}
    for symbol in ctx.symbols:
        if symbol.kind not in (_ON_A_RECEIVER, _BARE):
            continue
        language, name = call_language(symbol.language or ""), short_name(symbol.name)
        holders.setdefault((language, symbol.kind, name), []).append(symbol)
        if symbol.kind == _BARE and _declares_its_receiver(symbol):
            holders.setdefault((language, _ON_A_RECEIVER, name), []).append(symbol)

    # What may OWN a call in the repository (``Factory.create()``,
    # ``store.open()``): a type, a module or namespace, a value. Not a
    # callable or a field, and not the placeholder of a library's name.
    declared_names: dict[str, set[str]] = {}
    for symbol in ctx.symbols:
        if symbol.kind in _OWNER_KINDS:
            declared_names.setdefault(call_language(symbol.language or ""), set()).add(
                short_name(symbol.name))

    functions_at = {
        (module, short_name(symbol.name))
        for symbol in ctx.symbols if symbol.kind == _BARE
        for module in module_keys(symbol.path)
    }

    def leads_to_a_function(module: str, name: str) -> bool:
        return bool(declaring_files(
            module, name, lambda file, wanted: (file, wanted) in functions_at,
            ctx.import_scopes,
        ))

    refused: list[tuple[str, list[str]]] = []
    resolved_stubs: set[str] = set()
    existing_call_pairs: set[tuple[str, str]] = set()
    family = call_family_edge_types()
    for edge in ctx.edges:
        if not edge.is_resolved or edge.edge_type not in family:
            continue
        # A stub is answered by any edge of the call family that names it,
        # ``calls`` or ``instantiates``. A pair is held only by the ``calls``
        # edge this pass would otherwise draw.
        resolved_stubs.update(edge.derived_from or ())
        if edge.edge_type == "calls":
            existing_call_pairs.add((edge.src, edge.dst))

    for edge in ctx.edges:
        if (
            edge.edge_type != "calls" or edge.is_resolved or edge.id in resolved_stubs
            or stated_as_consumed(edge)
        ):
            continue
        caller = symbol_by_id.get(edge.src)
        scope = ctx.import_scopes.get(caller.path) if caller is not None else None
        if caller is None or scope is None or not scope.library_names_screened:
            continue
        names = declared_names.get(call_language(caller.language or ""), set())
        wanted = _holder_to_look_up(edge, scope, leads_to_a_function, names.__contains__)
        found = holders.get((call_language(caller.language or ""), *wanted), ()) if wanted else ()
        if (edge.meta or {}).get("call_construct") == "method":
            # A call on a value runs only what takes its receiver
            # (``symbol_kinds.runs_on_a_value``: not a Rust associated function).
            found = [
                holder for holder in found
                if runs_on_a_value(holder.language or "", holder.meta)
            ]
        origin = stated_origin(edge.meta)
        if origin is not None and origin["kind"] == BUILTIN_VALUE:
            # A value of the language: only a callable that declares its
            # receiver's type can be called on it.
            found = [holder for holder in found if _declares_its_receiver(holder)]
        if len(found) > 1:
            # Several holders: the name is refused, and the stub keeps what
            # it was refused among (``candidates``).
            refused.append((edge.id, [holder.id for holder in found]))
        if len(found) != 1 or (edge.src, found[0].id) in existing_call_pairs:
            continue
        new_edges.append(Edge.create(
            src=edge.src, dst=found[0].id, edge_type="calls",
            line=edge.line, confidence=_NAME_CONFIDENCE,
            origin=PASS_ID, origin_run_id=run.execution_id,
            evidence_type="ast_call", is_resolved=True,
            derived_from=[edge.id, found[0].id],
            resolved_by=resolved_by.NAME,
        ))
        existing_call_pairs.add((edge.src, found[0].id))

    run.duration_ms = int((time.time() - start_time) * 1000)
    return LinkerResult(symbols=[], edges=new_edges, run=run, refused=refused)
