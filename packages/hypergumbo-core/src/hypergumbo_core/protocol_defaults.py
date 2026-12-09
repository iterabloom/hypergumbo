# SPDX-License-Identifier: AGPL-3.0-or-later
"""A protocol requirement and the default implementations its extensions supply (Swift).

THE SHAPE. ``protocol P { func f() }`` and ``extension P { func f() { .. } }``
are two declarations of one name and one signature: the first a REQUIREMENT
(a member written in the protocol's body, which has no body of its own), the
second its DEFAULT IMPLEMENTATION (a member an extension of the protocol
writes, which a conforming type that declares no ``f`` of its own runs). The
map names both ``P.f``, so the shared call pass, which screens a call's
candidates by labels, count and static-ness, finds the two alike and leaves a
call ``p.f()`` tied between them; and no edge says that the requirement may
run the default, so a default reached only through its requirement is listed
as dead code.

THE RULE. A call on a value whose static type is
a protocol binds the REQUIREMENT, the declaration on the receiver's static
type, as an interface call does in Java and Kotlin; the requirement has a
``dispatches_to`` edge to each of its default implementations, the kind of
edge that links it to each conforming type's own implementation. Two readers
ask this module: the inherited-calls pass, for which of a tie stands
(:func:`requirement_standing_for`), and the type-hierarchy linker, for the
dispatch edges (:func:`default_implementations`).

WHICH PAIRS. A member is a default implementation of a requirement when:

* it is written in no body of a type of the protocol's chain (an extension's
  member is written at file scope, in the extension);
* it belongs to THIS protocol: its chain less its last segment is the
  protocol's chain (``ConstructionWorld.chain``: the qualified name without
  the module its file is named under), and where several types share that
  chain (one protocol declared in two modules), the one the chain names in
  the member's own file (``construction._named_in``: its own module's first,
  else the one module it imports). That is the rule that places an
  extension's initializer under its type for a construction
  (``construction.initializers_by_name``), so the two readers agree with it;
* it has the requirement's signature: one kind, one short name, the same
  argument labels (``meta["arg_labels"]``), the same static-ness
  (``meta["static"]``), the same parameter types AS WRITTEN (whitespace
  aside, ``meta["parameters"]``) and the same RETURN TYPE as written
  (``meta["return_type"]``, whitespace and a leading ``Self.`` aside;
  ``Void``, ``()`` and no arrow are one type, returning nothing). A
  member of another return type cannot witness the requirement
  (``func value() -> String`` beside ``func value() -> Int``): it is an
  overload a call binds statically. Labels alone are not enough: a protocol may
  declare overloads of one name and labels for different types (Alamofire's
  ``EventMonitor.request(_:didParseResponse:)`` for a ``DataRequest`` and for
  a ``DownloadRequest``), and its extension gives each a default; pairing by
  labels would draw a dispatch from each requirement to every one of them.
  The cost runs the other way: a default that spells a type differently
  (``Body.State`` for ``State`` under ``where Body: Reducer<State, Action>``,
  a typealias, a renamed generic parameter; as a return type also ``[Int]``
  for ``Array<Int>`` and ``Int?`` for ``Optional<Int>``) is not paired, and
  a call between the two stays a tie, the tie the call had with no pairing.

EFFECTS. An ``async`` member (``async`` in ``Symbol.modifiers``) is no
default of a synchronous requirement: it cannot witness it (swift-nio's
``Channel.writeAndFlush`` and its ``async`` overload in an extension of
``Channel``), and a call between the two stays a tie. A synchronous member
is paired with an ``async`` requirement, which it may witness.

NOT TOLD APART: ``throws``. A throwing member cannot witness a non-throwing
requirement (a non-throwing one may witness a throwing requirement). No
analyzer records a callable's ``throws`` where a reader can see it, the
Swift analyzer included, so the pairing cannot tell: a member that differs
from a requirement by throwing alone is paired with it, and for a throwing
member of a non-throwing requirement that dispatch edge is wrong.

A member of a protocol's extension that matches no requirement is no default
implementation: Swift dispatches it statically, and a call binds it directly.
A conditional extension (``extension P where Self: Equatable``) supplies a
default for some conformers only; it is paired like any other, since for those
it runs. An extension of a REFINING protocol (``protocol Q: P`` with
``extension Q { func f() }``) supplies a default of ``P``'s requirement to the
conformers of ``Q`` only; it is not paired here (its member is ``Q.f``, of
another chain). Only methods are paired: an initializer requirement, a
property requirement and a subscript are not methods of the index the two
readers walk.

WHICH CALLS. Only a call whose walk STARTS at a protocol (the receiver's
static type, or the type a bare call is written in, is a protocol) is bound
to the requirement. A call on a value of a concrete type that declares no
``f`` (``s.f()`` with ``s: S``, ``S: P``) runs the default in Swift, not the
requirement; the pass leaves it as it was (a tie between the two), since the
default an unconditional and a conditional extension each give, or a
superclass's ``f``, are not told apart here.

Languages: Swift (:data:`_DEFAULTS_IN_EXTENSIONS`). Kotlin interface defaults
and Java default methods are one declaration, the requirement with a body,
and have no such pair.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any, Optional

from .construction import ConstructionWorld, _inside, _last, _named_in

if TYPE_CHECKING:
    from .ir import Symbol

#: Languages whose protocol extensions supply default implementations of the
#: protocol's requirements as separate declarations of the requirement's name.
_DEFAULTS_IN_EXTENSIONS: frozenset[str] = frozenset({"swift"})

#: The kind of a type whose members written in its body are requirements.
_PROTOCOL_KIND = "protocol"


def supplies_defaults_in_extensions(language: str) -> bool:
    """Whether ``language``'s protocol extensions supply default
    implementations of the protocol's requirements
    (:data:`_DEFAULTS_IN_EXTENSIONS`)."""
    return language in _DEFAULTS_IN_EXTENSIONS


def is_protocol(symbol: Optional["Symbol"]) -> bool:
    """Whether ``symbol`` is a protocol of a language this module reads."""
    return (
        symbol is not None and symbol.kind == _PROTOCOL_KIND
        and supplies_defaults_in_extensions(symbol.language or "")
    )


def is_requirement(member: "Symbol", protocol: "Symbol") -> bool:
    """Whether ``member`` is a requirement of ``protocol``: written in its body."""
    return is_protocol(protocol) and _inside(member, protocol)


def _written(text: str) -> str:
    """A type as written, whitespace dropped."""
    return re.sub(r"\s+", "", text)


#: The spellings of "returns nothing" besides writing no arrow.
_NOTHING = frozenset({"Void", "()"})


def return_type_written(member: "Symbol") -> str:
    """The return type ``member`` declares, as written
    (``meta["return_type"]``, ADR-0058's home of the fact), whitespace and a
    leading ``Self.`` dropped; ``""`` for none, ``Void`` and ``()``."""
    declared = (member.meta or {}).get("return_type")
    written = _written(declared) if isinstance(declared, str) else ""
    written = written[len("Self."):] if written.startswith("Self.") else written
    return "" if written in _NOTHING else written


def _signature(member: "Symbol") -> tuple[Any, ...]:
    """What a requirement and its default share: kind, short name, labels,
    static-ness, the parameter types and the return type as written
    (whitespace dropped)."""
    meta = member.meta or {}
    parameters = meta.get("parameters") or ()
    return (
        member.kind, _last(member.name), tuple(meta.get("arg_labels") or ()),
        bool(meta.get("static")),
        tuple(
            _written(str(p.get("type") or "")) if isinstance(p, dict) else None
            for p in parameters
        ),
        return_type_written(member),
    )


def default_implementations(
    requirement: "Symbol", protocol: "Symbol", members: Iterable["Symbol"],
    world: ConstructionWorld,
) -> list["Symbol"]:
    """Of ``members``, the default implementations of ``requirement``, a
    requirement of ``protocol`` (module docstring, "Which pairs"): each
    written outside every body of a type of the protocol's chain, in an
    extension of ``protocol`` itself, with the requirement's signature, and
    not ``async`` where the requirement is synchronous."""
    if not is_requirement(requirement, protocol):
        return []
    own_chain = world.chain(protocol)
    namesakes = [t for t in world.types_named(_last(protocol.name)) if world.chain(t) == own_chain]
    signature = _signature(requirement)
    found: list["Symbol"] = []
    for member in members:
        if member is requirement or _signature(member) != signature:
            continue
        if "async" in member.modifiers and "async" not in requirement.modifiers:
            continue
        if any(_inside(member, t) for t in namesakes):
            continue
        if world.chain(member).rsplit(".", 1)[0] != own_chain:
            continue
        if len(namesakes) != 1 and _named_in(member.path, namesakes, world) is not protocol:
            continue
        found.append(member)
    return found


def requirement_standing_for(
    tied: Sequence["Symbol"], protocol: "Symbol", world: ConstructionWorld,
) -> Optional["Symbol"]:
    """The requirement that stands for a call a walk from a protocol left
    among ``tied``, the overloads of ``protocol`` the call can take: exactly
    one of them is a requirement of ``protocol`` and every other is a default
    implementation of it. ``None`` otherwise (two requirements, a member that
    is no default of the one requirement, no requirement): the tie stays."""
    requirements = [member for member in tied if is_requirement(member, protocol)]
    if len(requirements) != 1:
        return None
    requirement = requirements[0]
    rest = [member for member in tied if member is not requirement]
    if not rest or len(default_implementations(requirement, protocol, rest, world)) != len(rest):
        return None
    return requirement
