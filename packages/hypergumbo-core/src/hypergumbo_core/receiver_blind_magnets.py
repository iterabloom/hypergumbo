# SPDX-License-Identifier: AGPL-3.0-or-later
"""INV-fahub receiver-blind method-magnet detector (language-agnostic).

**What it detects and why.** INV-fahub's invariant is that *a call whose
receiver/target type cannot be resolved MUST emit an ambiguous/external edge,
not a high-confidence calls edge to an arbitrary same-named internal
definition.* The failure mode ("the magnet") is an untyped-receiver method call
— ``x.method()`` where ``x``'s type is unknowable — that a per-language resolver
binds by short name to the one same-named internal ``method``, so dozens of
unrelated call sites collapse onto one arbitrary ``Owner.method`` and poison its
in-degree / centrality (``.len()`` → ``GlobSet::len``; ``writeln(x)`` →
``ManWriter.writeln``).

**Why this lives in one place.** The prior INV-fahub campaign gated each
analyzer's *bare-identifier* free-call path, but the real funnel is the
*method-selector* path, which resolves through a separate ungated route — and
nothing measured the finalized graph, so the gap survived per-analyzer unit
tests. This module is the single, language-agnostic definition of "a
receiver-blind magnet edge," shared so its consumers can never drift: the
finalize demotion (``demote_harmful_magnets``, finalize step 6c), the
``spec_validator`` ``no_harmful_receiver_blind_magnets`` whole-graph check
(``find_harmful_magnets``), and a Rust analyzer test that runs the raw detector
(``find_receiver_blind_magnets``) on ``analyze_rust`` output.

**How it distinguishes a magnet from a legitimate bind.** A legitimate
resolution *knows the target type* and says so, in one of three ways: the
resolution mark (``Edge.resolved_by``) is one ``MARK_IDENTIFIES_TARGET`` places
on the identified side (``receiver_type`` / ``own_type`` / ``qualified`` /
``semantic_backend``: the typed binds and the inherited-call recoveries, which
are spelled ``ast_call`` since ADR-0064's fold of the receiver-flavoured
evidence types);
a ``meta.receiver`` value that ``RECEIVER_IDENTIFIES_TARGET`` places on the
identified side; or ``meta.resolution_quality`` other than ``"ambiguous"``. So a magnet is
precisely a **resolved** ``calls`` or ``dispatches_to`` edge to an
**internal ``method``** that carries only the bare ``ast_call`` /
``ast_call_direct`` pathway, **no** such marker, is **not a framework route
registration** (a handler bound by reference is a correct dispatch, not a
method call — see ``_is_route_dispatch``), is **cross-owner** (the caller's
class differs from the method's owner — a same-class implicit-``this`` call is
legitimate; a caller that IS a type, such as a class whose static field
initializer makes the call, is its own owner), and lands at or above ``min_confidence``. Everything the
resolver understood about the receiver is excluded by construction, so genuine
inherited-call recoveries and typed binds never trip.

**What happens to a magnet.** Only two cleanly-harmful sub-classes are acted
on (``_harmful_magnet_reason``): a production caller bound to a method that is
test code (defined in a test-support file or carrying a test annotation,
``paths.is_test_node``), and a method whose short name is in
``_STDLIB_INTERFACE_METHODS`` (PascalCase stdlib interface methods such as
``Close`` / ``Parse`` / ``Len``, matched case-sensitively so Rust snake_case
trait methods are not swept). ``demote_harmful_magnets`` runs at finalize,
before edge resolution, and rewrites each such edge's ``dst`` to
``{lang}:external:0-0:{method}:unresolved`` with
``meta.resolution_quality='ambiguous'``. ``find_harmful_magnets`` is its
non-mutating twin, which the validator runs on the finalized graph, so a
survivor means a demotion regression. Every other magnet is a
correct-but-unprovable bind that needs real type resolution (ADR-0012) and is
kept.

The reader is shape-tolerant (attribute *or* dict key) so the same function runs
on live ``Symbol``/``Edge`` dataclasses (finalize, the validator) and on
deserialized ``survey.json`` node/edge dicts.
"""
from __future__ import annotations

from typing import Any, Iterable, List, Optional

from . import resolved_by
from .evidence_types import BARE_CALL_PATHWAYS
from .member_names import member_owner, member_short_name
from .paths import is_test_node
from .symbol_kinds import type_like_kind_names

__all__ = [
    "DEFAULT_MIN_CONFIDENCE",
    "MARK_IDENTIFIES_TARGET",
    "RECEIVER_IDENTIFIES_TARGET",
    "demote_harmful_magnets",
    "find_harmful_magnets",
    "find_receiver_blind_magnets",
    "owner_of",
]

# evidence_type values that are the bare, receiver-blind resolution pathways
# (``evidence_types.BARE_CALL_PATHWAYS``, the set the confidence layer reads
# the mark on). Everything else (interface_dispatch, …) encodes that the
# receiver WAS characterised, so it is a legitimate bind and is excluded simply
# by not being in this set. A bare pathway says nothing either way: the typed
# binds and inherited-call recoveries are spelled ``ast_call`` too, and
# ``MARK_IDENTIFIES_TARGET`` is what tells them from a magnet.
_BARE_EVIDENCE = BARE_CALL_PATHWAYS

#: The confidence at or above which a bind is examined: the base the
#: confidence layer gives a bind by name alone (``confidence.MARK_BASE``), so
#: an exact name bind is examined and a graded one, already below it, is not.
DEFAULT_MIN_CONFIDENCE = 0.70

# Every value of the resolution mark (``Edge.resolved_by``), placed by the same
# question ``RECEIVER_IDENTIFIES_TARGET`` asks of ``meta.receiver``: did the
# resolver establish the TYPE that owns the target? True: the method was looked
# up on the receiver's type (``receiver_type``), on the enclosing type or its
# ancestors (``own_type``), on the owner the call site names (``qualified``), or
# a compiler-grade backend supplied it. False: the search was scoped by where
# the NAME is visible (an import, a file, a module, a lexical scope, a class the
# caller happens to construct, a linker's key) or by nothing; none of those says
# what the receiver is.
#
# A mapping for the reason given below for the receiver vocabulary: a set of
# the identified values reads a value nobody thought to add as blind.
# ``test_mark_vocabulary_partition`` fails on a declared value this does not
# place, and on a placed value that is not declared.
MARK_IDENTIFIES_TARGET: "dict[str, bool]" = {
    resolved_by.RECEIVER_TYPE: True,
    resolved_by.OWN_TYPE: True,
    resolved_by.QUALIFIED: True,
    resolved_by.SEMANTIC_BACKEND: True,
    resolved_by.IMPORT: False,
    resolved_by.LEXICAL_SCOPE: False,
    resolved_by.SAME_FILE: False,
    resolved_by.SAME_MODULE: False,
    resolved_by.NAME: False,
    resolved_by.CLASS_HINT: False,
    resolved_by.KEY_MATCH: False,
}

# Every meta.receiver value a producer writes, placed by one question: did the
# call site identify the TARGET TYPE? True means the bind is not receiver-blind:
# a typed receiver (``typed_var`` / ``typed_field`` / ``field_chain``), Ruby's
# ``self`` (bound only to the enclosing class's own method, WI-misir), an external/stdlib receiver, or an explicitly-QUALIFIED target
# (``Type::method`` / ``Type.Method`` — the scoped/static call whose type the
# call site named, which resolves to a method-kind associated-function/static
# symbol and would otherwise be a false positive). False means receiver-blind:
# ``'bare'`` (implicit-``this``/``self``) — a cross-class bind is exactly the
# magnet, and the legitimate same-class case is excluded by the owner check in
# ``find_receiver_blind_magnets`` instead — and Ruby's ``'generic'``, which
# binds ``Const.m`` but also ``Const.other(..).m``, whose receiver is
# ``other``'s unknown return.
#
# A MAPPING, not a set of the identified values (WI-sibup): the set this
# replaced named only the values someone had thought to add, so C++'s
# ``declared_type`` (a receiver whose declaration names its class, WI-lamij)
# read as blind and finalize demoted correct C++ binds. C++ reports that
# receiver's type as a call fact since ADR-0064 and no producer writes the
# value, so it is placed here no longer. A value missing here still reads as
# blind, but
# ``test_receiver_vocabulary_partition`` fails on any written value this does
# not place, and on any placed value no producer writes.
RECEIVER_IDENTIFIES_TARGET: "dict[str, bool]" = {
    "typed_var": True,
    "typed_field": True,
    "field_chain": True,
    "self": True,
    "external": True,
    "constant_external": True,
    "stdlib": True,
    "qualified": True,
    "bare": False,
    "generic": False,
}



def _get(obj: Any, key: str, default: Any = None) -> Any:
    """Read ``key`` from a dataclass-like object or a dict, whichever it is."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _set(obj: Any, key: str, value: Any) -> None:
    """Write ``key`` on a dataclass-like object or a dict, whichever it is —
    the write-side twin of ``_get``, so ``demote_harmful_magnets`` mutates live
    ``Edge`` dataclasses (the finalize call) and deserialized survey-JSON dicts
    (the real-repro survey harness) with the same code."""
    if isinstance(obj, dict):
        obj[key] = value
    else:
        setattr(obj, key, value)


def _strip_generics(name: str) -> str:
    """Remove balanced ``<...>`` generic/template-parameter groups from a name.

    A ``this``/``self`` call inside a generic class surfaces as
    ``AP4_Array<T>::method`` on the caller but ``AP4_Array::method`` on the
    callee — the SAME class, differing only by the instantiation notation. Left
    unnormalized, the owner comparison reads them as cross-class and the call is
    a false-positive magnet (bento4 C++ produced ~hundreds of these). Stripping
    balanced ``<...>`` groups (Rust ``Vec<T>``, C++ ``Array<T>``, C#/Java
    ``List<T>``) folds both spellings to the same owner. Unbalanced ``<`` (a
    C++ ``operator<`` / ``operator<<`` tail) simply drops the remainder, which is
    harmless for owner extraction — the class prefix precedes the operator name.
    """
    out = []
    depth = 0
    for ch in name:
        if ch == "<":
            depth += 1
        elif ch == ">":
            if depth > 0:
                depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def owner_of(name: Optional[str]) -> Optional[str]:
    """Return the owning-type prefix of a qualified symbol name, or None.

    ``"GlobSet::len"`` → ``"GlobSet"``; ``"Json.to"`` → ``"Json"``;
    ``"AP4_Array<T>::method"`` → ``"AP4_Array"`` (generics normalized so
    same-class template calls don't read as cross-class); a bare ``"helper"``
    (a free function, no separator) → ``None``.
    """
    if not name:
        return None
    name = _strip_generics(name)
    return member_owner(name)


def _caller_owner(src: Any) -> Optional[str]:
    """The type a call's caller belongs to, for the same-owner exemption.

    A member's owner is its name's prefix (``owner_of``). A caller that is
    itself a TYPE — the class whose static field initializer makes the call,
    ``class P { static int X = Parse("1"); }`` — owns itself, so its owner is
    its whole name (WI-nafif). ``owner_of`` would give ``None`` for ``P`` and
    ``Outer`` for the nested ``Outer.Inner``, and the call to the class's own
    method then read as cross-owner. The kind is read off the node, per the
    ADR-0023 contract that a consumer branches on ``kind``, never on name shape.
    """
    name = _get(src, "name", None) or _get(src, "qualified_name", None)
    if name and _get(src, "kind", None) in type_like_kind_names():
        return _strip_generics(name)
    return owner_of(name)


def _evidence_type(edge: Any, meta: "dict[str, Any]") -> Optional[str]:
    """evidence_type is a top-level field on the Edge dataclass but nests under
    ``meta`` in serialized survey JSON — read whichever is present."""
    ev = _get(edge, "evidence_type", None)
    if ev is None:
        ev = meta.get("evidence_type")
    return ev


def _marks(edge: Any, meta: "dict[str, Any]") -> "list[Any]":
    """The resolution mark of each call site the edge stands for.

    One value on most edges: the ``resolved_by`` field of an ``Edge``, the
    ``meta`` key of the same name in the JSON form. Where the collapsed call
    sites disagreed the field is empty and ``meta.resolved_by_values`` lists
    what each site had (``ir._absorb_call_site``)."""
    mark = _get(edge, resolved_by.RESOLVED_BY_KEY, None)
    if mark is None:
        mark = meta.get(resolved_by.RESOLVED_BY_KEY)
    if mark is not None:
        return [mark]
    return list(meta.get(resolved_by.RESOLVED_BY_VALUES_KEY) or [])


def _receiver_was_identified(edge: Any, meta: "dict[str, Any]") -> bool:
    """True iff the edge carries any marker that the receiver was characterised
    (so it is a legitimate typed/recovered bind, not a receiver-blind magnet).

    The mark is read first. One call site whose target type was established
    makes the relationship a real one, so an edge that stands for several
    sites is identified when any of them is."""
    if any(MARK_IDENTIFIES_TARGET.get(mark, False) for mark in _marks(edge, meta)):
        return True
    rq = meta.get("resolution_quality")
    if rq is not None and rq != "ambiguous":
        return True
    # Per call site, like the mark: any site whose receiver identifies the target.
    classes = meta.get("receiver_values")
    if not isinstance(classes, list):
        classes = [meta.get("receiver")]
    return any(isinstance(receiver, str) and RECEIVER_IDENTIFIES_TARGET.get(receiver, False)
               for receiver in classes)


def _is_route_dispatch(meta: "dict[str, Any]") -> bool:
    """True iff the edge is a framework ROUTE REGISTRATION, not a method call.

    A route registration (``mux.HandleFunc("/x", dr.deprecationHandler)``,
    ``@app.get("/y") def h(): ...``) binds a handler BY REFERENCE to the real
    handler method — a correctly-resolved dispatch, not a receiver-blind
    method-CALL magnet. It trips the cross-owner check only incidentally: the
    call-site receiver token (``dr``) reads as an "owner" that differs from the
    handler method's class. ``meta.dispatch_kind == "route"`` (and the
    ``handler_name`` marker some route linkers stamp instead) puts these edges
    out of the magnet detector's scope. (Real repro: Go alertmanager's 8
    ``dr.deprecationHandler`` route edges — all correct, none a misbind.)
    """
    return meta.get("dispatch_kind") == "route" or "handler_name" in meta


def find_receiver_blind_magnets(
    nodes: Iterable[Any],
    edges: Iterable[Any],
    *,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
) -> List[Any]:
    """Return the edges that are receiver-blind cross-class internal-method magnets.

    An edge qualifies iff all hold:

    * ``edge_type`` (dataclass) / ``type`` (JSON) is ``calls`` or ``dispatches_to``;
    * ``is_resolved`` is true;
    * ``evidence_type`` is a bare pathway (``ast_call`` / ``ast_call_direct``);
    * no marker that the target's type was established (``MARK_IDENTIFIES_TARGET``
      does not place the resolution mark as identified, ``meta.resolution_quality``
      is absent/``"ambiguous"`` and ``RECEIVER_IDENTIFIES_TARGET`` does not place
      ``meta.receiver`` as identified);
    * ``confidence`` >= ``min_confidence``;
    * ``dst`` resolves to an in-set node whose ``kind`` is ``method``;
    * cross-owner: the ``src`` node's owner differs from the ``dst`` method's owner
      (a same-class implicit-``this`` call is legitimate and excluded, and a
      ``src`` of a type-like kind is its own owner — ``_caller_owner``).

    Returns the offending edge objects (per-edge, ungrouped) in input order; the
    caller may group by ``dst`` to rank magnets. Confidence defaults to the
    base of an exact bind by name (``DEFAULT_MIN_CONFIDENCE``); pass ``min_confidence=0.0``
    to assert a controlled fixture is clean at any confidence.
    """
    by_id = {}
    for n in nodes:
        nid = _get(n, "id", None)
        if nid is not None:
            by_id[nid] = n

    out: List[Any] = []
    for edge in edges:
        etype = _get(edge, "edge_type", None) or _get(edge, "type", None)
        if etype not in ("calls", "dispatches_to"):
            continue
        if not _get(edge, "is_resolved", False):
            continue
        meta = _get(edge, "meta", None) or {}
        if _evidence_type(edge, meta) not in _BARE_EVIDENCE:
            continue
        if _receiver_was_identified(edge, meta):
            continue
        if _is_route_dispatch(meta):
            continue
        conf = _get(edge, "confidence", 0.0)
        if conf is None or conf < min_confidence:
            continue
        dst = by_id.get(_get(edge, "dst", None))
        if dst is None or _get(dst, "kind", None) != "method":
            continue
        dst_owner = owner_of(_get(dst, "name", None) or _get(dst, "qualified_name", None))
        src_owner = _caller_owner(by_id.get(_get(edge, "src", None)))
        if src_owner is not None and src_owner == dst_owner:
            continue  # same-class implicit-this/self, or a type's own anchor
        out.append(edge)
    return out


# Well-known standard-library / core-interface method names. An untyped-receiver
# call to one of these overwhelmingly targets the stdlib type, not the arbitrary
# internal same-named method it bound to (``tmpl.Parse()`` → text/template, not a
# local ``Template.Parse``; ``x.Close()`` → io.Closer, not a repo ``Foo.Close``).
# These are the PascalCase (Go / Java / C#) interface-method names — DELIBERATELY
# case-sensitive so the snake_case trait methods that dominate Rust
# (``next`` / ``len`` / ``clone`` / ``into`` / ``channels``) are NOT swept: those
# are the correct-but-unprovable trait-dispatch binds INV-fahub's owner ruling
# KEEPS as ADR-0012 (real-type-resolution) scope, not the stdlib shadow this gate
# demotes. Mirrors ``go.py::_GO_STDLIB_INTERFACE_METHODS`` (a separate emit-time
# guard) but lives here as the finalize-stage, all-language demotion vocabulary.
_STDLIB_INTERFACE_METHODS = frozenset({
    # sync.Locker
    "Lock", "Unlock", "RLock", "RUnlock",
    # io: Reader / Writer / Closer / Seeker
    "Read", "Write", "Close", "Seek", "ReadAt", "WriteAt",
    # fmt.Stringer / error
    "String", "Error",
    # sort.Interface
    "Len", "Less", "Swap",
    # encoding.*Marshaler
    "MarshalJSON", "UnmarshalJSON", "MarshalText", "UnmarshalText",
    # context.Context
    "Deadline", "Done", "Value",
    # net/http Handler / ResponseWriter
    "ServeHTTP", "Header", "WriteHeader",
    # text/template, encoding, flag — Parse is a canonical concrete-type method
    # whose untyped-receiver call overwhelmingly hits the stdlib type.
    "Parse",
})


def _method_short_name(name: Optional[str]) -> Optional[str]:
    """The method segment of a qualified name — the inverse of ``owner_of``.

    ``"GlobSet::len"`` → ``"len"``; ``"Json.to"`` → ``"to"``; a bare ``"helper"``
    (no separator) → ``"helper"``.
    """
    if not name:
        return None
    return member_short_name(name)


def _harmful_magnet_reason(edge: Any, by_id: "dict[Any, Any]") -> Optional[str]:
    """Which cleanly-harmful sub-class a receiver-blind magnet ``edge`` is, or None.

    The single shared predicate behind ``find_harmful_magnets`` (the durable
    validator gate) and ``demote_harmful_magnets`` (the finalize action) so they
    can never diverge: ``"test_helper"`` (production→test-support misbind),
    ``"stdlib_interface"`` (stdlib-interface method shadow), or ``None`` (a
    correct-but-unprovable bind that both KEEP — ADR-0012 scope).
    """
    dst = by_id.get(_get(edge, "dst", None))
    src = by_id.get(_get(edge, "src", None))
    method = _method_short_name(
        _get(dst, "name", None) or _get(dst, "qualified_name", None)
    )
    dst_is_helper = is_test_node(_get(dst, "path", "") or "", _get(dst, "meta", None))
    src_is_helper = (
        is_test_node(_get(src, "path", "") or "", _get(src, "meta", None)) if src is not None else False
    )
    if dst_is_helper and not src_is_helper:
        return "test_helper"
    if method in _STDLIB_INTERFACE_METHODS:
        return "stdlib_interface"
    return None


def _by_id(nodes: Iterable[Any]) -> "dict[Any, Any]":
    out: "dict[Any, Any]" = {}
    for n in nodes:
        nid = _get(n, "id", None)
        if nid is not None:
            out[nid] = n
    return out


def find_harmful_magnets(
    nodes: Iterable[Any],
    edges: Iterable[Any],
    *,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
) -> List[Any]:
    """The receiver-blind magnets that are CLEANLY harmful — a production→
    test-helper misbind or a stdlib-interface-method shadow (see
    ``demote_harmful_magnets`` for the rationale). NON-mutating: the durable
    ``spec_validator`` gate calls this on the FINALIZED graph to assert none
    survived un-demoted (finalize's demotion should have redirected every one to
    external, so a survivor means a demotion-ordering regression, a new
    magnet-producing path, or a detector gap). Returns the offending edge objects
    in input order (empty list if none)."""
    nodes = list(nodes)
    by_id = _by_id(nodes)
    return [
        edge
        for edge in find_receiver_blind_magnets(
            nodes, edges, min_confidence=min_confidence
        )
        if _harmful_magnet_reason(edge, by_id) is not None
    ]


def demote_harmful_magnets(
    nodes: Iterable[Any],
    edges: Iterable[Any],
    *,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
) -> List[Any]:
    """Demote the CLEANLY-harmful receiver-blind magnets to unresolved-external.

    INV-fahub's letter says an unresolvable-receiver call must emit an
    ambiguous/external edge, not a high-confidence bind to an arbitrary internal
    def. Its owner ruling refines *which* magnets to act on: only the two
    sub-classes where the bound internal target is almost-certainly WRONG —

    * **production → test-helper**: the ``dst`` def is test code
      (``paths.is_test_node`` — the broad path heuristic that flags
      ``testutils/`` / ``fixtures/`` / ``mocks/`` / ``benches/`` …, plus test
      annotations such as Rust ``#[test]``) while the ``src`` caller is not.
      Production code binding ``.Add()`` to a *test* ``Collector.Add`` is a
      misbind; the real target is elsewhere/external.
    * **stdlib-interface shadow**: the method's short name is a well-known
      standard-library interface method (``Close`` / ``Parse`` / ``Len`` …), which
      on an untyped receiver overwhelmingly targets the stdlib type, not the
      arbitrary internal same-named method.

    Everything else stays: the snake_case trait-method funnel (Rust ``x.next()``
    → ``Red::next``) is a correct-but-unprovable bind that needs real type
    resolution (ADR-0012), and the owner ruling KEEPS it rather than pay the
    recall cost of a blanket gate. Same-module builder binds (``Args.append``)
    and test→test-helper calls are likewise untouched.

    Each demoted edge has its ``dst`` **redirected** to an
    ``{lang}:external:0-0:{method}:unresolved`` id (so ``finalize``'s ADR-0037
    edge-resolution verdict derives ``is_resolved=False`` — this function never
    hand-sets the flag) and ``meta.resolution_quality='ambiguous'`` stamped to
    record that the receiver was unresolvable. Mutates the offending edge objects
    in place and returns them (empty list if none). Intended to run at the
    finalize chokepoint BEFORE the edge-resolution sub-step, over the whole
    reconciled graph, so it is a single all-language gate rather than a per-analyzer
    sweep.
    """
    nodes = list(nodes)
    by_id = _by_id(nodes)
    demoted: List[Any] = []
    for edge in find_receiver_blind_magnets(
        nodes, edges, min_confidence=min_confidence
    ):
        if _harmful_magnet_reason(edge, by_id) is None:
            continue
        dst = by_id.get(_get(edge, "dst", None))
        src = by_id.get(_get(edge, "src", None))
        method = _method_short_name(
            _get(dst, "name", None) or _get(dst, "qualified_name", None)
        )
        lang = (
            _get(src, "language", None) or _get(dst, "language", None) or "unknown"
        )
        _set(edge, "dst", f"{lang}:external:0-0:{method}:unresolved")
        meta = dict(_get(edge, "meta", None) or {})
        meta["resolution_quality"] = "ambiguous"
        _set(edge, "meta", meta)
        demoted.append(edge)
    return demoted
