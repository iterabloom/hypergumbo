# SPDX-License-Identifier: AGPL-3.0-or-later
"""Protocol linker: method-call recovery (history: WI-gigoz).

Solves the chained-method-call dead-end problem at the IR level so the
forward slice can traverse from a caller through ``Class().method()``
without breaking the no-fan-out invariant enforced by
``test_forward_slice_class_reaches_method_then_no_sibling_explosion``.

The Problem
-----------
For ``CliRunner().run(args)``:

  - The constructor invocation lands on the ``CliRunner`` class node
    (a ``calls`` or ``instantiates`` edge to the class).
  - The ``.run(args)`` part falls back to an ``unresolved-call`` edge
    whose dst encodes the bare method name
    (e.g. ``kotlin:external:0-0:run:unresolved``).
  - Forward slice intentionally does NOT traverse ``contains`` edges
    (slice.py blocks structural fan-out from class -> sibling methods).

Result: without this pass the slice dead-ends at the class node and never
reaches the method or anything the method calls.

The Fix
-------
A single post-analysis pass, language-agnostic. For each caller N:

  1. Index N's outgoing ``calls``/``instantiates`` edges that land on a
     class symbol (the "class hints").
  2. Index N's outgoing ``unresolved-call`` edges and parse the bare name
     out of the dst.
  3. For each (class_hint, unresolved_name) pair, look up whether the
     class has a ``contains`` child symbol whose short name matches
     ``unresolved_name``. If yes, emit a synthetic
     ``calls -> Class.method`` edge. An initializer
     (``symbol_kinds.is_initializer``, in every language) is never such a
     child: the stub is a call on an instance, and no call on an instance
     runs an initializer; a Swift ``.init(..)`` in argument position
     constructs the PARAMETER's type, which the enclosing call's
     constructed type is not.
  3z. Refuse outright when the unresolved edge carries a COMPLETE external
     identity key (``dst_ref`` with a module path). The producer said where
     the callee lives; a short-name match is less evidence, not more
     (WI-rulik).
  3y. Refuse when the producer stamped ``meta.receiver == "field_chain"``: the
     receiver is a member chain (``v.p.m()``), so a class the caller
     instantiates is not it (WI-sulas).
  3v. Refuse a call of a language in ``_LANGUAGES_OUT_OF_RECOVERY`` (read from
     the stub's language slot): its analyzer stamps ``receiver_type_hint``
     wherever the language's own evidence types the receiver, so an unstamped
     call is a value it cannot type or a bare call, and a class the caller
     constructs is a guess about it.
  3w. Refuse when the producer stamped ``meta.super_receiver``: the call is
     written on the caller's parent (``super.m()``), which a class the caller
     constructs is not.
  3q. Refuse when the stub stands for call sites that differ about their
     receiver (``ir.receiver_varies_by_site``): no one class the caller
     constructs is the receiver of them all, and a receiver fact missing
     from the stub is missing because the sites disagree.
  3x. Skip an unresolved edge an earlier linker already resolved (a resolved
     edge of the call family, ``calls`` or ``instantiates``, names it in
     ``derived_from``, or a linker stamped it consumed,
     ``registry.stated_as_consumed``): the stub stays in the
     graph beside its answer, and a class the caller constructs is no second
     answer (without this, ``Protocol.read(new RedisInputStream(is))``,
     already bound to ``Protocol.read`` through its ``qualifier``, is also
     given ``RedisInputStream.read``).
  3a. Drop any hint that CONTRADICTS a ``receiver_type_hint`` the producer
     stamped on the unresolved edge. The premise of step 1 is that the class
     hint IS the receiver; a producer that named a different type for the
     receiver has already refuted that (``audio.getSampleRate()``, ``audio``
     stamped ``GeneratedAudio``, in a method that separately instantiates
     ``OfflineTts``; history: WI-nakut). No stamp means no second opinion and
     nothing changes.
  3r. Skip a stub an earlier linker left tied among the overloads of one
     callable (``meta.candidates`` of one qualified name): the receiver was
     typed, and the open question is which overload, not which class.
  3s. Refuse when the producer stated a ``meta.receiver_origin`` of kind
     ``builtin_value`` (``hypergumbo_core.receiver_origin``): the receiver is
     a value of the language itself, an instance of no class the caller
     constructs. An origin of kind ``call`` refuses nothing: a stub that
     reaches this linker with one is a call the inherited-calls linker could
     not type (a library callee, a callee that declares no return type), and
     the class hint's guess for those is right far more often than wrong, so
     refusing them would drop more correct binds than wrong ones.
     A value the reader does not read is no origin.
  3u. Refuse when the producer stamped ``meta.receiver_builtin_value``: the
     receiver is a literal or a local holding only builtin values
     (``f"{v:,}".replace(..)``, ``seen = set(); seen.add(x)``), an instance
     of no project class (WI-sisam).
  3t. Drop any hint that cannot be the result of the call the producer named
     in ``meta.receiver_produced_by`` (``F.col(c).max()``: ``col``): the hint
     stays only when that name is the hinted class's own, a member the
     class declares, or a callable whose declared return type
     (``meta["return_type"]``) names the class or a class it extends
     (``_hint_can_produce``; WI-sisam). Python is the one
     producer of both facts; a stub without them is unchanged.
  3n. Drop any hint that cannot be an instance of a type the producer
     named in ``meta.receiver_instance_of`` (python: an ``isinstance`` the
     call sits under; ``if isinstance(value, datetime): value.replace(..)``):
     the hint stays when a type is the hinted class, a class of its lineage
     in the repository or a marker base it names (``object``, ``Generic``,
     ``ABC``), when the lineage leaves the repository for a base whose
     ancestors are not read here, or when ``isinstance`` answers the type by
     structure or registration (``_STRUCTURAL_ISINSTANCE_TYPES``, a
     repository ``ABC`` or ``Protocol``); ``_hint_can_be_instance``. Beside
     ``receiver_produced_by`` the receiver is one or the other, so the hint
     stays when either allows it. Sites that differ about either fact state
     no type test (WI-sisam).
  3b. Drop any candidate member the repository declares as a builtin
     non-callable value (``int``, ``str``, ``list`` ...; see
     ``_declares_non_callable_value`` / ``_NON_CALLABLE_VALUE_TYPES``),
     since calling one cannot be what the site dispatched to (WI-fihun).
  3c. Drop any candidate that is a property of a language whose member
     call never reads a property (PHP; ``_is_a_property_no_call_reaches``).
  4. Disambiguate by line proximity when multiple classes match. Such a
     tie-broken edge is capped at confidence 0.5 and marked
     ``meta["disambiguation_fallback"]`` (INV-zuhub).
  5. Skip if the caller already has a direct ``calls`` edge to the
     resolved method or to another overload of its name on the chosen
     class: that call is answered, and this stub is some other receiver's.

In a language whose table binds arguments by label (Swift), a hinted
class's overloads of the name are those the inherited-calls pass's own
screen leaves (``overload_arity.screened``: reachable, the labels bind, no
definite mismatch, no disfavoured one set aside), narrowed by the type
arguments the call writes (``overload_arity.by_type_arguments``): one is
the candidate, several are a tie, none is no candidate.
``Req().validate(status: 200)`` beside ``validate(_:)`` overloads is bound
to neither.

In every other language, of a hinted class's overloads of the name, the
candidate is the last of those that take the call's argument count with the
least help (``overload_arity.best_by_arity``), that the type arguments the
call writes leave (``overload_arity.by_type_arguments``), and that the
arguments the stub states leave (``overload_arity.best_by_arguments``,
judged in the world ``inherited_calls.ArgumentTypes`` gives, built at the
first stub that states any). Several still left by a stated argument
count, in a language
whose overloads are chosen by their parameters' types
(``argument_fit.judges``), are a tie: when the
chosen hint's class ties, no edge is drawn and the stub keeps the tied
overloads as its candidates (``LinkerResult.refused``; ADR-0064 ruling 4).

The original ``calls -> Class`` (constructor) edge stays — it's
semantically correct. The unresolved edge stays too; it's a harmless
dangling edge whose dst symbol does not exist in the graph.

Why a Linker Instead of Per-Analyzer Logic
------------------------------------------
The two input signals (class-hint edge + unresolved-call edge) are
emitted by the analyzers that handle chained method calls (the languages
of this linker's ``depends_on``). A hint counts only when it lands on a
``kind="class"`` symbol, so Go (``struct``) does not participate. Doing
the recovery once in linker space avoids per-language type inference and
extends to any analyzer that follows the emit-and-fall-back convention.

Priority
--------
Runs at priority 35: after ``containment`` (12), so ``contains`` edges
are populated; after ``inheritance`` (15), so we have the class
structure; before high-level rollup linkers like ``type_hierarchy``
(60) that may want to consume the rewritten edges.
"""

from __future__ import annotations

import time
from collections import defaultdict
from typing import TYPE_CHECKING

from .. import resolved_by
from ..axis_meta_keys import call_family_edge_types
from ..member_names import member_short_name
from ..symbol_kinds import is_initializer
from ..argument_fit import TABLES, judges
from ..arguments import stated as stated_arguments
from ..candidates import tied_callables
from ..overload_arity import (
    Judge, best_by_arguments, best_by_arity, by_type_arguments, screened,
    written_type_arguments,
)
from ..receiver_origin import BUILTIN_VALUE, stated as stated_origin
from ..type_visibility import call_language, without_type_arguments
from ..ir import (
    PASS_VERSION, AnalysisRun, Edge, NodeId, make_pass_id, receiver_varies_by_site,
    stated_module_of,
)
from .registry import LinkerContext, LinkerResult, register_linker, always_on_unreviewed, stated_as_consumed

if TYPE_CHECKING:
    from ..ir import Symbol
    from .inherited_calls import ArgumentTypes

PASS_ID = make_pass_id("method-call-recovery-linker")

# Edge types that signal "this caller refers to this class": the call family,
# ``calls`` and ``instantiates``, of which only an edge whose dst is one of the
# run's ``class`` symbols (``class_ids``: the kind ``class`` alone; a struct or
# an enum constructed gives no hint) counts. A construction reaches the
# type as ``instantiates`` where the analyzer or the inherited-calls pass draws
# it so, and as ``calls`` where a call naming a type is not (yet) re-typed; an
# edge to an INITIALIZER (the second edge of a construction, Ruby's
# ``Klass#initialize``) names no class and supplies no hint.
_CLASS_HINT_EDGE_TYPES = call_family_edge_types()


def short_name(name: str) -> str:
    """Return the unqualified short name for a symbol.

    Delegates to ``member_names``, the single home of the owner/member
    separator vocabulary (history: INV-tihim).
    """
    return member_short_name(name)


def parse_unresolved_name(dst: str) -> str | None:
    """Extract the bare method name from an unresolved dst.

    Convention (see js_ts.py / java.py / py.py): ::

        {lang}:{module_or_package}:0-0:{name}:unresolved

    Returns None if the dst does not match this shape.
    """
    if not dst.endswith(":unresolved"):
        return None
    parts = dst.split(":")
    # Need at least lang, module, span, name, unresolved → 5 parts
    if len(parts) < 5:
        return None
    return parts[-2]


def stub_callee_name(edge: Edge) -> str | None:
    """The callee an unresolved call names, as the source wrote it.

    ``meta["callee_name"]`` is the name's lossless home (ADR-0036 ruling 1):
    an id's name slot cannot hold a colon, so an Objective-C keyword selector
    ``setX:y:`` reads ``setX.y.`` there, and no method is called that. The id's
    slot answers only for a stub written without the key.
    """
    written = (edge.meta or {}).get("callee_name")
    if isinstance(written, str) and written:
        return written
    return parse_unresolved_name(edge.dst)


# Private aliases of ``short_name`` and ``parse_unresolved_name`` (the public
# names are what inherited_calls, receiver_type_dispatch and
# single_holder_name import). Only test_method_call_recovery_linker.py
# imports these (history: WI-gifar).
_short_name = short_name
_parse_unresolved_name = parse_unresolved_name


def _declared_receiver_type(edge: Edge) -> str | None:
    """The receiver type the PRODUCER declared for this call, if it declared one.

    ``receiver_type_hint`` is the analyzer's statement about the receiver's
    type; it is stamped whenever a producer could infer one and is absent
    otherwise, so ``None`` means "no second opinion", never "any type".
    """
    value = (edge.meta or {}).get("receiver_type_hint")
    return value if isinstance(value, str) and value else None


# WI-fihun: TYPE NAMES WHOSE INSTANCES ARE NOT CALLABLE. The class objects are
# (``int()`` builds an int), but a member DECLARED as one holds an instance, and
# calling an instance of any of these is a TypeError. Deliberately the builtin
# scalars and containers only: this list is read as PERMISSION TO REFUSE, so
# anything not on it must leave the candidate standing.
_NON_CALLABLE_VALUE_TYPES = frozenset({
    "bool", "bytearray", "bytes", "complex", "dict", "float", "frozenset",
    "int", "list", "set", "str", "tuple",
})


def _annotation_bases(annotation: str) -> set[str]:
    """The unqualified head of every arm of a type annotation.

    ``str | None`` -> ``{"str"}``; ``Optional[str]`` and ``typing.Optional[str]``
    -> ``{"str"}``; ``list[str]`` -> ``{"list"}``; ``Callable[[], None]`` ->
    ``{"Callable"}``. ``None`` arms are dropped -- an optional scalar is still a
    scalar, and keeping the arm would defeat every refusal below.

    WRAPPERS IT HAS NOT BEEN TAUGHT ARE LEFT WHOLE, on purpose. ``Union[...]``
    and ``ClassVar[list[str]]`` return their own head, which is not in
    ``_NON_CALLABLE_VALUE_TYPES``, so the caller refuses nothing. Under-refusal
    is the safe direction here: a missed refusal leaves one wrong edge, while an
    over-eager one silently deletes a correct recovery.
    """
    bases: set[str] = set()
    for arm in annotation.split("|"):
        head, _, rest = arm.strip().partition("[")
        head = head.strip().rsplit(".", 1)[-1]
        if head == "Optional" and rest.endswith("]"):
            bases |= _annotation_bases(rest[:-1])
        elif head and head not in ("None", "NoneType"):
            bases.add(head)
    return bases


def _declares_non_callable_value(member: "Symbol") -> bool:
    """Does the repository state that this member holds a non-callable value?

    A POSITIVE refusal, per the polarity this linker already takes with
    ``_hint_agrees_with_declared``: the answer is True only when a declaration
    is PRESENT and every arm of it is a type we can vouch for as non-callable.
    Absent evidence is not evidence -- a member with no declared type stays a
    candidate.

    A BLANKET ``kind == "field"`` REFUSAL WOULD BE WRONG, which is why this reads
    the type instead: a JS/TS class property and a Python dataclass field can
    both hold a callable, and ``js_ts.py`` records ``property_signature`` members
    as ``field``.

    ``Symbol.signature`` HOLDS BOTH A VALUE TYPE AND A CALL SIGNATURE depending
    on the member, and the discriminator is a parenthesis: ``int`` is a type,
    ``(self) -> int`` is a signature whose RETURN type is int and whose member is
    perfectly callable. Reading the second as the first would refuse real
    methods, so a parenthesised signature is declined outright rather than
    parsed. (Branching on the value of ``Symbol.signature`` is a legacy
    reading that ADR-0058 grandfathers at this site; see INV-lotoh. It is also
    the only place a Python field's declared type is recorded.)
    """
    signature = (member.signature or "").strip()
    if not signature or "(" in signature:
        return False
    bases = _annotation_bases(signature)
    return bool(bases) and bases <= _NON_CALLABLE_VALUE_TYPES


#: Languages whose calls take no class hint (step 3v), by owner ruling. Dart:
#: its adapter (ADR-0064) reports each receiver Dart's own evidence types, so
#: a call it leaves untyped is one the class hint can only guess at, and those
#: guesses are wrong far more often than right (``Version.parse`` -> ``LockFile.parse``, a bare
#: ``dir(..)`` -> a method of a constructed class). The general fact that would
#: refuse these in every language ("the receiver is a named value") has no
#: field on the stub yet.
_LANGUAGES_OUT_OF_RECOVERY = frozenset({"dart"})


#: Languages whose member call ``o.m()`` never calls the value of a property
#: named ``m``. PHP's ``$o->m()`` calls the method ``m`` (or ``__call``);
#: calling a property's value needs ``($o->m)()``.
_MEMBER_CALL_NEVER_READS_A_PROPERTY = frozenset({"php"})


def _is_a_property_no_call_reaches(member: "Symbol") -> bool:
    """Is ``member`` a property that a call by its name cannot dispatch to?

    A positive refusal like :func:`_declares_non_callable_value`, but from the
    language's call syntax instead of a declared type: a ``field`` of a
    language in :data:`_MEMBER_CALL_NEVER_READS_A_PROPERTY`. It is read before
    the overloads are chosen, so a class declaring both a property and a
    method ``m`` offers the method. Without it, ``$this->user()`` and the
    global ``config()`` bind to the properties ``user`` and ``config`` (PHP
    promoted constructor properties) of a class the caller constructs
    (history: WI-sikih).
    """
    return member.kind == "field" and member.language in _MEMBER_CALL_NEVER_READS_A_PROPERTY


def _states_a_builtin_receiver(edge: Edge) -> bool:
    """Did the producer state that every value the receiver holds is builtin?

    ``receiver_builtin_value`` (python): the receiver is a literal, an
    f-string, a display or comprehension, or a local every one of whose
    assignments is one of those or a builtin constructor's call (``seen =
    set()``). A builtin value is an instance of no class the repository
    declares, so no class hint is its type (WI-sisam).
    """
    return (edge.meta or {}).get("receiver_builtin_value") is True


def _stated_receiver_producer(edge: Edge) -> str | None:
    """The short name of the callable whose result the receiver is, if stated.

    ``receiver_produced_by`` (python): every value the receiver can hold that
    is not builtin is the result of a call of a callable of this short name
    (``F.col(c).max()`` -> ``col``; ``t = constraint_of(m)`` -> ``constraint_of``).
    """
    value = (edge.meta or {}).get("receiver_produced_by")
    return value if isinstance(value, str) and value else None


def _declared_returns_by_name(
    symbols: "list[Symbol]",
) -> dict[tuple[str, str], set[str]]:
    """(call language, callable short name) -> the type names its
    declarations say it returns.

    Read from ``Symbol.meta["return_type"]``, the declared return type's home
    (WI-ribak), reduced to the head of each arm (``Optional[Declaration]`` ->
    ``Declaration``). A name several callables of one language share gets all
    their answers. Keyed by language: a stub's ``receiver_produced_by`` names
    a callable of its own language, and a Rust ``fn parse(..) -> Config`` or a
    C# ``Config Parse()`` beside it (a PyO3 or pythonnet binding) says nothing
    about the Python ``parse``.
    """
    returns: dict[tuple[str, str], set[str]] = defaultdict(set)
    for sym in symbols:
        declared = (sym.meta or {}).get("return_type")
        if isinstance(declared, str) and declared:
            key = (call_language(sym.language or ""), member_short_name(sym.name))
            returns[key] |= _annotation_bases(
                declared.replace('"', "").replace("'", ""),
            )
    return returns


def _ancestor_ids(class_id: str, bases: dict[str, list[str]]) -> set[str]:
    """Every class ``class_id`` extends, transitively, through the
    repository's ``extends`` edges (a base outside the repository ends the
    walk; a cycle ends it too)."""
    seen = {class_id}
    todo = list(bases.get(class_id, ()))
    while todo:
        base_id = todo.pop()
        if base_id in seen:
            continue
        seen.add(base_id)
        todo.extend(bases.get(base_id, ()))
    return seen - {class_id}


def _ancestor_names(
    class_id: str, bases: dict[str, list[str]], sym_by_id: "dict[str, Symbol]",
) -> set[str]:
    """Short names of every class ``class_id`` extends (:func:`_ancestor_ids`)."""
    return {
        member_short_name(sym_by_id[base_id].name)
        for base_id in _ancestor_ids(class_id, bases)
    }


def _hint_can_produce(
    hint_class: "Symbol", members: "dict[str, list[Symbol]]", producer: str,
    declared_returns: set[str], ancestors: set[str],
) -> bool:
    """Can a call of ``producer`` return an instance of the hinted class?

    When ``producer`` names the class itself (a construction,
    ``pkg.Box(..)``), a member the class declares (a factory or a fluent
    method, ``Box.make()``, ``Box(..).indent(..)``), or a callable of the
    repository whose declared return type names the class
    (``d = declaration_from_map(m)``, ``-> Optional[Declaration]``;
    *declared_returns*) or one of the classes it extends (*ancestors*:
    ``env = self.get()``, ``-> Env``, may be the ``VirtualEnv`` the caller
    constructs). A call of anything else returns what that callee
    returns, which the class hint says nothing about: ``F.col(c).max()`` in a
    function that constructs a ``Series`` is ``Expr.max``, not
    ``Series.max``. Members are read on the class's own body; a factory it
    inherits is not followed, so such a receiver is refused (the missed bind
    is the safe direction).
    """
    hint_name = member_short_name(hint_class.name)
    return (
        producer == hint_name or producer in members
        or not declared_returns.isdisjoint(ancestors | {hint_name})
    )


#: Types ``isinstance`` answers by structure or by registration rather than by
#: a base the class declares: the ``collections.abc``, ``numbers``, ``io`` and
#: ``contextlib`` ABCs and the runtime-checkable ``typing`` protocols. A class
#: can be an instance of one without naming it, so a test of one rules no
#: class out (step 3n).
_STRUCTURAL_ISINSTANCE_TYPES = frozenset({
    "AbstractAsyncContextManager", "AbstractContextManager", "AsyncGenerator",
    "AsyncIterable", "AsyncIterator", "Awaitable", "Buffer", "BufferedIOBase",
    "ByteString", "Callable", "Collection", "Complex", "Container", "Coroutine",
    "Generator", "Hashable", "IOBase", "Integral", "ItemsView", "Iterable",
    "Iterator", "KeysView", "Mapping", "MappingView", "MutableMapping",
    "MutableSequence", "MutableSet", "Number", "PathLike", "Rational",
    "RawIOBase", "Real", "Reversible", "Sequence", "Set", "Sized",
    "SupportsAbs", "SupportsBytes", "SupportsComplex", "SupportsFloat",
    "SupportsIndex", "SupportsInt", "SupportsRound", "TextIOBase", "ValuesView",
})

#: Bases that say nothing about which types a class is an instance of beyond
#: themselves: a lineage that leaves the repository only through these is
#: still read whole.
_LINEAGE_MARKER_BASES = frozenset({"object", "Generic", "ABC"})

#: Bases that make a class one ``isinstance`` may answer by registration
#: (``ABC.register``) or by structure (a runtime-checkable ``Protocol``).
_OPEN_ISINSTANCE_BASES = frozenset({"ABC", "Protocol"})


def _stated_instance_of(edge: Edge) -> frozenset[str] | None:
    """The short names of the types an ``isinstance`` the call sits under
    tests for (``receiver_instance_of``), if stated for the whole edge.

    ``None`` when the edge's sites differ about it, or about
    ``receiver_produced_by`` beside it (a site whose rebinding named a
    producer folded with one that named none), or when the value is not a
    non-empty list of names.
    """
    meta = edge.meta or {}
    if "receiver_instance_of_values" in meta or "receiver_produced_by_values" in meta:
        return None
    value = meta.get("receiver_instance_of")
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(name, str) and name for name in value):
        return None
    return frozenset(value)


def _lineage(
    class_id: str, bases: dict[str, list[str]], sym_by_id: "dict[str, Symbol]",
) -> tuple[set[str], set[str]]:
    """The short names of ``class_id`` and every class of the repository it
    extends, and the heads of the bases their declarations name
    (``meta["base_classes"]``: ``pkg.Frame`` -> ``Frame``, ``Generic[T]`` ->
    ``Generic``)."""
    ids = {class_id, *_ancestor_ids(class_id, bases)}
    names = {member_short_name(sym_by_id[i].name) for i in ids}
    heads: set[str] = set()
    for i in ids:
        for base in (sym_by_id[i].meta or {}).get("base_classes") or ():
            heads |= _annotation_bases(str(base))
    return names, heads


def _hint_can_be_instance(
    hint_id: str, types: frozenset[str], bases: dict[str, list[str]],
    sym_by_id: "dict[str, Symbol]", open_types: set[str],
) -> bool:
    """Can an instance of the hinted class pass ``isinstance(v, types)``?

    Yes when a type is the class, a class it extends in the repository,
    ``object``, or a marker base its lineage names; when a base of the
    lineage is neither in the repository nor a marker (``pd.DataFrame``,
    ``dict``: its ancestors are not read here, so any type may be one); or
    when a type is answered by structure or registration (*open_types*, the
    repository's ``ABC`` / ``Protocol`` classes, and
    :data:`_STRUCTURAL_ISINSTANCE_TYPES`).
    """
    if not types.isdisjoint(_STRUCTURAL_ISINSTANCE_TYPES | open_types):
        return True
    names, heads = _lineage(hint_id, bases, sym_by_id)
    if heads - names - _LINEAGE_MARKER_BASES:
        return True
    return not types.isdisjoint(names | heads | {"object"})


def _hint_agrees_with_declared(hint_class: "Symbol", declared: str) -> bool:
    """Does this class hint name the type the producer declared for the receiver?

    COMPARED ON SHORT NAMES IN BOTH DIRECTIONS. A stamped type may be qualified
    (``java.io.File``, ``com.example.Tts``) while a class symbol carries its own
    short name, and a class symbol may itself be nested (``Queue.WaitingItem``)
    while the stamp is the bare ``WaitingItem``. A stamp also keeps the type
    arguments the source wrote (``Tts<Int>``), which no class name has, so
    they are removed first. Comparing the spellings as
    given would refuse almost every recovery, which reads exactly like a working
    guard while actually disabling the linker -- so both sides are reduced and
    the reduction is pinned by a test.

    Takes a ``Symbol`` rather than an optional one, because a hint edge is
    admitted only when ``hint.dst in class_ids`` and ``class_ids`` is a subset
    of ``sym_by_id``'s keys -- so a missing-symbol branch here would be dead
    code, which the coverage gate rejects.
    """
    return member_short_name(hint_class.name) == member_short_name(
        without_type_arguments(declared),
    )


def _left_among_overloads(stub: Edge, sym_by_id: "dict[str, Symbol]") -> bool:
    """Did an earlier linker leave ``stub`` tied among the overloads of one
    callable (``meta["candidates"]``, every site's list;
    ``candidates.tied_callables``)? Its receiver was typed and the owner is
    known: a class guessed from what the caller constructs is not asked."""

    def qualified_name_of(symbol_id: str) -> str | None:
        symbol = sym_by_id.get(symbol_id)
        return symbol.qualified_name if symbol is not None else None

    return bool(tied_callables(stub.meta, qualified_name_of))


@register_linker(
    "method-call-recovery-linker",
    priority=35,  # After containment (12) + inheritance (15); before rollups.
    description=(
        "Rewrites chained calls=Class + unresolved-call(name) pairs to a "
        "direct calls=Class.method edge so forward slice can traverse the "
        "method without fanning out through siblings (WI-gigoz / Path B')."
    ),
    # CNF: class-based call patterns appear in every OO language analyzer that
    # emits class/method symbols.
    depends_on=[["python", "javascript", "ruby", "java", "csharp", "kotlin", "scala", "rust", "swift", "dart", "cpp", "php"]],
    activation=always_on_unreviewed(),
)
def link_method_call_recovery(ctx: LinkerContext) -> LinkerResult:
    """See module docstring for the algorithm."""
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    # Index symbols by ID for quick lookup; build set of class IDs.
    sym_by_id: dict[str, Symbol] = {s.id: s for s in ctx.symbols}
    class_ids: set[str] = {s.id for s in ctx.symbols if s.kind == "class"}

    # Build per-caller outgoing-edge indexes.
    class_hints: dict[NodeId, list[Edge]] = defaultdict(list)
    unresolved: dict[NodeId, list[tuple[str, Edge]]] = defaultdict(list)
    resolved_targets: dict[str, set[str]] = defaultdict(set)
    # A stub any resolved edge of the call family names, ``calls`` or
    # ``instantiates``, is answered.
    family = call_family_edge_types()
    answered = {
        stub for e in ctx.edges if e.edge_type in family and e.is_resolved
        for stub in e.derived_from or ()
    }
    for e in ctx.edges:
        if e.edge_type in _CLASS_HINT_EDGE_TYPES and e.dst in class_ids:
            class_hints[e.src].append(e)
        if (
            e.edge_type == "calls" and e.dst.endswith(":unresolved")
            and e.id not in answered and not stated_as_consumed(e)
            and not _left_among_overloads(e, sym_by_id)
        ):
            name = parse_unresolved_name(e.dst)
            if name is not None:
                unresolved[e.src].append((name, e))
        if e.edge_type == "calls" and e.dst in sym_by_id:
            resolved_targets[e.src].add(e.dst)

    # Build per-class index of contained method short-names.
    # class_id -> { short_name -> [member symbols, in edge order] }: the
    # overloads of a name are all kept, for the argument count to choose among.
    class_methods: dict[str, dict[str, list[Symbol]]] = defaultdict(dict)
    for e in ctx.edges:
        if e.edge_type != "contains":
            continue
        if e.src not in class_ids:
            continue
        target = sym_by_id.get(e.dst)
        if target is None:
            continue
        class_methods[e.src].setdefault(short_name(target.name), []).append(target)

    declared_returns = _declared_returns_by_name(ctx.symbols)
    bases: dict[str, list[str]] = defaultdict(list)
    for e in ctx.edges:
        if e.edge_type == "extends" and e.src in class_ids and e.dst in class_ids:
            bases[e.src].append(e.dst)

    # The repository's classes ``isinstance`` may answer by registration or
    # structure (step 3n), built at the first stub that states a type test.
    open_isinstance_types: set[str] | None = None

    def open_types() -> set[str]:
        nonlocal open_isinstance_types
        if open_isinstance_types is None:
            open_isinstance_types = {
                member_short_name(sym_by_id[cid].name) for cid in class_ids
                if not _lineage(cid, bases, sym_by_id)[1].isdisjoint(
                    _OPEN_ISINSTANCE_BASES,
                )
            }
        return open_isinstance_types

    # The world the arguments a stub states are judged in
    # (``inherited_calls.ArgumentTypes``), built at the first that states any.
    argument_types: ArgumentTypes | None = None

    def judge_for(caller: Symbol) -> Judge:
        nonlocal argument_types
        if argument_types is None:
            from .inherited_calls import ArgumentTypes

            argument_types = ArgumentTypes.of(ctx)
        return argument_types.judge_for(caller)

    def by_arguments(ucall: Edge, overloads: list[Symbol]) -> list[Symbol]:
        """The overloads the type arguments the stub's call writes
        (``overload_arity.by_type_arguments``) and its stated arguments
        (``overload_arity.best_by_arguments``) leave; all of them when it
        states neither or the caller is not a symbol of the run."""
        overloads = by_type_arguments(overloads, written_type_arguments(ucall.meta))
        arguments = stated_arguments(ucall.meta)
        caller = sym_by_id.get(ucall.src)
        if arguments is None or caller is None or len(overloads) < 2:
            return overloads
        return best_by_arguments(overloads, arguments, judge_for(caller))

    def by_label(ucall: Edge, members: list[Symbol]) -> list[Symbol] | None:
        """In a language whose table binds arguments by label (Swift), the
        overloads the inherited-calls pass's own screen leaves
        (``overload_arity.screened``: reachable, the labels bind, no definite
        mismatch, no disfavoured one set aside), with no preference among
        them: one is the callee, several are a tie, none is no candidate.
        ``None`` in any other language, or where the stub states no
        arguments or its caller is no symbol of the run: the argument count
        chooses instead (``best_by_arity``, then ``by_arguments``)."""
        language = call_language(ucall.dst.split(":", 1)[0])
        table = TABLES.get(language)
        arguments = stated_arguments(ucall.meta)
        caller = sym_by_id.get(ucall.src)
        if table is None or not table.binds_by_label or arguments is None or caller is None:
            return None
        meta = ucall.meta or {}
        on_type = (
            False if meta.get("receiver_type_hint")
            else True if meta.get("qualifier") else None
        )
        return by_type_arguments(screened(
            members, arguments, judge_for(caller), language=language, on_type=on_type,
            caller_path=caller.path, caller_id=caller.id,
        ), written_type_arguments(ucall.meta))

    new_edges: list[Edge] = []
    refused: list[tuple[str, list[str]]] = []
    for caller_id, hints in class_hints.items():
        unresolved_for_caller = unresolved.get(caller_id)
        if not unresolved_for_caller:
            continue
        already_resolved = resolved_targets[caller_id]
        for name, ucall in unresolved_for_caller:
            if ucall.dst.split(":", 1)[0] in _LANGUAGES_OUT_OF_RECOVERY:
                continue
            if stated_module_of(ucall) is not None:
                # A PRODUCER THAT NAMED THE MODULE IS NOT OVERRIDDEN BY A
                # NAME MATCH (WI-rulik).
                #
                # ``dst_ref`` with a module path is the COMPLETE external
                # identity key of ADR-0035, and ADR-0057 §15.1 rules that a
                # producer states it positively or abstains -- never a
                # sentinel. A complete key is a claim about WHERE the callee
                # lives, made by the pass that read the imports and the
                # scope. This linker has a short name, a class hint and a
                # line-proximity tiebreaker; it is strictly less evidence,
                # so an in-repo answer here CONTRADICTS the producer rather
                # than filling a gap. §11 settles that contest by keeping
                # both edges and §14 declines to demote -- this is the same
                # rule applied one stage earlier, at the pass that would
                # otherwise manufacture the contest. Overriding a stated
                # module binds ``tree_sitter_rust.language()`` to the
                # ``Symbol.language`` FIELD, ``builtins.id`` to ``Symbol.id``,
                # ``os.environ.get`` to ``TrackerSet.get``.
                #
                # Read from the unresolved edge THIS recovery is derived
                # from, not from the call site: ``a.b(c.d())`` puts two calls
                # on one line and one sibling's claim says nothing about the
                # other.
                continue
            if (ucall.meta or {}).get("receiver") == "field_chain":
                # THE PRODUCER SAID THE RECEIVER IS A MEMBER CHAIN (WI-sulas).
                # ``v.p.m()`` is a call on ``v.p``; a class the caller
                # instantiates is at best ``v``'s type, which is not the
                # receiver, so this linker's premise is refuted the same way a
                # contradicting receiver_type_hint refutes it below. Without
                # this, swift's ``router.middlewares.add(..)`` binds to
                # ``Router.add``. swift, go (``resp.Body.Close()``) and csharp
                # stamp the value.
                continue
            if (ucall.meta or {}).get("super_receiver"):
                # THE PRODUCER SAID THE CALL IS WRITTEN ON THE PARENT
                # (``super.m()``). Its receiver is the caller's own parent,
                # which the inherited walk answers or leaves open; a class
                # the caller constructs is not it. Without this,
                # ``super.viewDidLoad()`` binds to the ``viewDidLoad`` of a
                # sibling controller the caller constructs.
                continue
            if receiver_varies_by_site(ucall.meta):
                # THE STUB STANDS FOR SITES ON DIFFERENT RECEIVERS: no one
                # class the caller constructs is the receiver of them all,
                # and a fact missing here is missing because they differ.
                continue
            stated = stated_origin(ucall.meta)
            if stated is not None and stated["kind"] == BUILTIN_VALUE:
                # THE PRODUCER SAID THE RECEIVER IS A VALUE OF THE LANGUAGE
                # (``receiver_origin``, a literal): an instance of no class
                # the caller constructs. A receiver said to be a call's
                # result is still guessed at: the inherited-calls linker has
                # had it, and what it could not type is left as it was.
                continue
            if _states_a_builtin_receiver(ucall):
                # THE PRODUCER SAID THE RECEIVER IS A BUILTIN VALUE
                # (WI-sisam): ``f"{v:,}".replace(..)``, ``out = []; ..
                # out.append(..)``. Without this, the f-string's ``.replace``
                # binds to ``Series.replace`` when the caller constructs a
                # ``Series``.
                continue
            # A DECLARED RECEIVER TYPE IS EVIDENCE AGAINST A HINT THAT
            # DISAGREES WITH IT, not a detail to ignore (step 3a; history:
            # WI-nakut).
            #
            # This linker's premise is that the class hint IS the receiver --
            # ``CliRunner().run(args)``, where the constructor edge and the
            # unresolved call name two halves of one expression. The
            # producer's ``receiver_type_hint`` is the only second opinion on
            # that premise: ``parse_unresolved_name`` reads the id's name slot,
            # and the id says nothing about the receiver. Ignoring it, in
            #
            #   float d = audio.getSamples().length / (float) audio.getSampleRate();
            #
            # with ``audio`` stamped ``GeneratedAudio`` and the enclosing
            # ``main`` also instantiating ``OfflineTts``, the line-proximity
            # tiebreaker below binds the call to ``OfflineTts.getSampleRate``.
            #
            # REFUSING RATHER THAN RE-RANKING. A contradicting hint is dropped
            # from the candidate set, so a caller whose only hint disagrees
            # recovers NOTHING and the dangling edge stays dangling -- which is
            # the honest answer, and the same direction ``taint.py`` takes for a
            # sanitizer ("a typed receiver of the wrong type is evidence AGAINST
            # this sanitizer, not permission to assume it").
            #
            # AS WIDE AS THE EVIDENCE AND NO WIDER. With no stamp nothing
            # changes, which keeps the constructor-receiver shape this linker
            # serves (a constructor receiver has no variable to declare a type
            # for) and every language that stamps nothing. A stamp naming a type
            # the repository does not contain also recovers nothing, correctly:
            # a receiver declared as a library type is not a project class.
            declared = _declared_receiver_type(ucall)
            producer = _stated_receiver_producer(ucall)
            narrowed = _stated_instance_of(ucall)
            # Find candidate (class_hint_edge, method_symbol) pairs; a hint
            # whose overloads tie stands for them all (``tied``).
            candidates: list[tuple[Edge, Symbol]] = []
            tied: dict[str, list[str]] = {}
            for hint in hints:
                if declared is not None and not _hint_agrees_with_declared(
                    sym_by_id[hint.dst], declared,
                ):
                    continue
                # A receiver the producer says is some call's result is the
                # hinted class only if that call can make one; one an
                # ``isinstance`` narrowed, only if the class can pass the
                # test; one said to be either, if either allows (WI-sisam).
                produced_here = producer is not None and _hint_can_produce(
                    sym_by_id[hint.dst], class_methods.get(hint.dst, {}), producer,
                    declared_returns.get(
                        (call_language(ucall.dst.split(":", 1)[0]), producer), set(),
                    ),
                    _ancestor_names(hint.dst, bases, sym_by_id),
                )
                tested_here = narrowed is not None and _hint_can_be_instance(
                    hint.dst, narrowed, bases, sym_by_id, open_types(),
                )
                if (producer is not None or narrowed is not None) and not (
                    produced_here or tested_here
                ):
                    continue
                # Of several overloads, the ones that can take the arguments
                # the call writes (``overload_arity``), then the ones its
                # stated arguments leave; of those the last. None taking it: no
                # candidate.
                members = [
                    member for member in class_methods.get(hint.dst, {}).get(name, [])
                    if not _is_a_property_no_call_reaches(member)
                    and not is_initializer(member.kind, member.name, member.language or "")
                ]
                labelled = by_label(ucall, members)
                overloads = labelled if labelled is not None else by_arguments(
                    ucall, best_by_arity(members, (ucall.meta or {}).get("argument_count")),
                )
                if not overloads:
                    continue
                method = overloads[-1]
                if len(overloads) > 1 and (labelled is not None or (isinstance(
                    (ucall.meta or {}).get("argument_count"), int,
                ) and judges(call_language(ucall.dst.split(":", 1)[0])))):
                    tied[hint.id] = [m.id for m in overloads]
                # WI-fihun: a member the repository declares as a non-callable
                # value cannot be what this call dispatched to. Dropped from the
                # CANDIDATE SET rather than abandoning the site, so a sibling
                # class that really does declare the method still wins -- the
                # same shape as the declared-receiver refusal above. Without
                # it, ``m.start()`` / ``m.end()`` on a ``re.Match`` bind to
                # ``ItemIdMatch.start`` / ``.end``, both declared ``int``.
                if _declares_non_callable_value(method):
                    continue
                candidates.append((hint, method))
            if not candidates:
                continue
            # Pick the candidate whose hint is closest in line number to
            # the unresolved-call site (stable tiebreaker on edge id).
            chosen_hint, chosen_method = min(
                candidates,
                key=lambda pair: (abs(pair[0].line - ucall.line), pair[0].id),
            )
            # The caller already has an edge to the chosen method, or to
            # another overload of that name on the chosen class: the call the
            # hint stands for is answered, and this stub is some other
            # receiver's (``response.trailers()`` beside ``MockResponse
            # .Builder().trailers(h)``), not another overload's. The stub is
            # left alone: a class hinted further away is not tried instead.
            if any(
                m.id in already_resolved
                for m in class_methods.get(chosen_hint.dst, {}).get(name, [])
            ):
                continue
            if chosen_hint.id in tied:
                # The hinted class's overloads tie (ADR-0064 ruling 4): no
                # edge, and the stub keeps them as its candidates.
                refused.append((ucall.id, tied[chosen_hint.id]))
                continue
            # INV-zuhub: when multiple class hints each have a method
            # matching ``name``, the line-proximity tiebreaker is a
            # heuristic — the chosen method may not be the one the
            # runtime actually dispatches to. Mark such resolutions
            # as fallback so downstream consumers can filter the
            # heuristic population from the precision-resolved one.
            is_fallback = len(candidates) > 1
            base_confidence = min(chosen_hint.confidence, ucall.confidence)
            confidence = (
                min(base_confidence, 0.5) if is_fallback else base_confidence
            )
            edge_meta: dict[str, object] = {
                "call_construct": "method",
                "resolution_quality": "recovery",
            }
            if is_fallback:
                edge_meta["disambiguation_fallback"] = True
            new_edges.append(Edge.create(
                src=caller_id,
                dst=chosen_method.id,
                edge_type="calls",
                line=ucall.line,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type="ast_call",
                confidence=confidence,
                meta=edge_meta,
                derived_from=[ucall.id, chosen_hint.id],
                resolved_by=resolved_by.CLASS_HINT,
            ))
            # Mark resolved so a second unresolved sibling on the same
            # method doesn't double-emit.
            already_resolved.add(chosen_method.id)

    run.duration_ms = int((time.time() - start_time) * 1000)
    return LinkerResult(symbols=[], edges=new_edges, run=run, refused=refused)
