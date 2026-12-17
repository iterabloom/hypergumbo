# SPDX-License-Identifier: AGPL-3.0-or-later
"""Framework linker: IPDL messages to the C++ actors that send and receive them.

Gecko's processes talk through protocols declared in ``.ipdl`` files. The build
generates the C++ between the two ends: ``actor->SendBar()`` in one process
ends in ``FooParent::RecvBar()`` in the other, and no hand-written line
calls the ``Recv`` method. This linker draws what the generated code does, from
the ``ipdl`` analyzer's symbols and with no build:

    FooChild::Shutdown --calls--> PFoo::Bar --dispatches_to--> FooParent::RecvBar

How It Works
------------
**Which class is an actor.** IPDL's own rule (``ipc/ipdl``), not a guess. The
generated ``PFooParent`` calls the implementation directly:

- by default the class ``FooParent`` in the protocol's namespace, and only it:
  another class that derives from ``PFooParent`` is never the one called;
- ``[ParentImpl="ns::Name"]``: that class;
- of the classes so named, a protocol of a test file calls only those of test
  files, and any other protocol a test file's (a double) only when no other
  class has the name (``built_with``);
- ``[ParentImpl=virtual]``: through a virtual function, so every class deriving
  from ``PFooParent``, directly or through another class, that declares the
  method is a possible receiver and gets an edge.

The same holds for ``Child``. Two protocols of one name (one per platform
directory) are told apart by the directory of the C++ class (``path_affinity``);
one that stays ambiguous links nothing. A class defined once per platform under
one qualified name is one implementation per platform, each with its edge.

**Receiving** (``dispatches_to``, message to method). Only the side the message
is declared under: a message of a ``parent:`` block is received by the parent.
``Bar`` runs ``RecvBar``; a constructor message ``PBar`` runs ``AllocPBar<Side>``
and ``RecvPBarConstructor``. The method is the class's own or the nearest
ancestor's. A method of that name on the SENDING side is left alone.

**Sending** (``calls``, C++ function to message). The C++ analyzer leaves
``x->SendBar(...)`` unresolved, since ``SendBar`` exists only in generated code.
It is the message ``Bar`` when the receiver's class is known (the receiver's
type, the ``PFooParent::`` qualifier, or the class the bare call stands in) and is
an actor of the side that sends ``Bar``. A class that declares its own
``SendBar`` hides the generated one, and its callers are left to the C++
linkers. A receiver with no known type links nothing.

**Serializers** (``calls``, message to ``ParamTraits<T>::Read`` / ``Write``).
The generated code serializes each parameter through the specialization of its
exact C++ type. Only a method whose name spells that argument matches.

Confidence is the ``naming_convention`` seed: the names are the generator's
documented output, and what could be wrong is which class answers to them.
"""
from __future__ import annotations

import re
import time
from collections import defaultdict
from typing import TYPE_CHECKING, Iterator, Optional

from .. import resolved_by
from ..ir import PASS_VERSION, AnalysisRun, Edge, make_pass_id
from ..member_names import split_member_name
from ..pass_silence import silence_reason_for_candidates
from ._cpp_classes import built_with, cpp_classes, names_fit, pointed_class
from ._generated_classes import path_affinity
from .registry import LinkerActivation, LinkerContext, LinkerResult, register_linker

if TYPE_CHECKING:
    from ..ir import Symbol

PASS_ID = make_pass_id("ipdl-actor-linker")

_OTHER_SIDE = {"parent": "child", "child": "parent"}
_PARAM_TRAITS = re.compile(
    r"(?:\w+::)*ParamTraits<(?P<type>.+)>::(?:Read|Write)", re.DOTALL,
)


def _facts(symbol: "Symbol") -> dict[str, object]:
    """``meta["idl"]``, as the ``ipdl`` analyzer wrote it."""
    facts = (symbol.meta or {}).get("idl")
    return facts if isinstance(facts, dict) else {}


class _Actors:
    """The protocols of a run and the C++ classes implementing each side."""

    def __init__(self, ctx: LinkerContext) -> None:
        self.cpp = cpp_classes(ctx)
        self.protocols: dict[str, list[Symbol]] = defaultdict(list)
        self.messages: dict[str, list[Symbol]] = defaultdict(list)
        by_place: dict[tuple[str, str], Symbol] = {}
        declared = [s for s in ctx.symbols if s.language == "ipdl"]
        for symbol in declared:
            if symbol.kind == "protocol":
                self.protocols[symbol.name].append(symbol)
                by_place[symbol.path, symbol.name] = symbol
        for symbol in declared:
            if symbol.kind == "method":
                owner = by_place[symbol.path, split_member_name(symbol.name)[0] or ""]
                self.messages[owner.id].append(symbol)
        #: ``(protocol id, side)`` -> the classes deriving from that base.
        self._deriving = self.cpp.deriving(self._base_key)

    def side_named(
        self, written: str, path: str,
    ) -> Optional[tuple["Symbol", str]]:
        """The protocol and side a name like ``dom::PFooParent`` means to the
        C++ file ``path``, or ``None``."""
        name = pointed_class(written)
        for suffix, side in (("Parent", "parent"), ("Child", "child")):
            if name.endswith(suffix):
                protocol = name.removesuffix(suffix)
                fits = path_affinity([
                    p for p in self.protocols.get(split_member_name(protocol)[1], ())
                    if names_fit(p.qualified_name or "", protocol)
                ], path)
                return (fits[0], side) if len(fits) == 1 else None
        return None

    def _base_key(self, written: str, cls: "Symbol") -> Optional[str]:
        found = self.side_named(written, cls.path)
        return None if found is None else f"{found[0].id}|{found[1]}"

    def implementers(
        self, protocol: "Symbol", side: str,
    ) -> list[tuple["Symbol", tuple[str, ...]]]:
        """The classes the generated ``side`` of ``protocol`` may call, each
        with the records that say so (module docstring)."""
        deriving = self._deriving.get(f"{protocol.id}|{side}", [])
        impl = str(_facts(protocol).get(f"{side}_impl", ""))
        if impl == "virtual":
            return deriving
        generated = f"{protocol.qualified_name}{side.capitalize()}"
        scope, _, name = generated.rpartition("::")
        named = impl.removeprefix("::") or name.removeprefix("P")
        wanted = {f"{scope}::{named}" if scope else named} | ({named} if impl else set())
        via_of = {cls.id: via for cls, via in deriving}
        return [
            (cls, via_of.get(cls.id, ()))
            for cls in built_with([
                cls for cls in self.cpp.named(named)
                if cls.qualified_name in wanted
                and self.side_named(generated, cls.path) == (protocol, side)
            ], protocol)
        ]

    def sent_by(
        self, cls_name: str, caller: "Symbol",
    ) -> tuple[list["Symbol"], list[tuple["Symbol", str]]]:
        """The class ``cls_name`` means to ``caller`` and the protocol sides it
        is: itself a generated base, or a class deriving from one."""
        generated = self.side_named(cls_name, caller.path)
        if generated is not None:
            return [], [generated]
        classes = self.cpp.named(cls_name, within=caller.qualified_name or "")
        if len({c.qualified_name for c in classes}) != 1:
            return [], []
        # One qualified name in several directories is one class per platform.
        classes = path_affinity(classes, caller.path)
        sides = [
            found for cls in classes for written, _via in self.cpp.bases(cls)
            if (found := self.side_named(written, cls.path)) is not None
        ]
        return classes, list({(p.id, side): (p, side) for p, side in sides}.values())


def _received_by(message: "Symbol") -> list[str]:
    """The sides whose ``Recv`` runs for ``message``."""
    sides = _facts(message).get("received_by")
    return sides if isinstance(sides, list) else []


def _cpp_types(message: "Symbol") -> list[str]:
    """The C++ types of ``message``'s parameters and return values."""
    types = _facts(message).get("cpp_types")
    return types if isinstance(types, list) else []


def _send_name(message: "Symbol") -> str:
    """What follows ``Send`` in the name of the method that sends ``message``."""
    name = split_member_name(message.name)[1]
    return f"{name}Constructor" if _facts(message).get("constructs") else name


def _receiving_methods(message: "Symbol", side: str) -> Iterator[tuple[str, int]]:
    """The method names the generated code calls for ``message`` on ``side``,
    with how many arguments each call passes."""
    name = split_member_name(message.name)[1]
    facts = _facts(message)
    parameters = len((message.meta or {}).get("parameters") or ())
    if facts.get("constructs"):
        yield f"Alloc{name}{side.capitalize()}", parameters
        yield f"Recv{name}Constructor", parameters + 1
    else:
        returns = facts.get("returns")
        answers = len(returns) if isinstance(returns, list) else 0
        # An async message answers through one resolver, a sync one through an
        # out parameter per value.
        yield f"Recv{name}", parameters + (
            min(answers, 1) if facts.get("sync") == "async" else answers
        )


def _receiving_edges(actors: _Actors, run: AnalysisRun) -> list[Edge]:
    """Message to ``Recv`` method, on the receiving side's classes."""
    edges: dict[tuple[str, str], Edge] = {}
    for protocols in actors.protocols.values():
        for protocol in protocols:
            for message in actors.messages[protocol.id]:
                for side in _received_by(message):
                    virtual = _facts(protocol).get(f"{side}_impl") == "virtual"
                    for cls, via in actors.implementers(protocol, side):
                        for name, arguments in _receiving_methods(message, side):
                            for method in actors.cpp.method(
                                cls, name, arguments, virtual=virtual,
                            ):
                                edges.setdefault((message.id, method.id), Edge.create(
                                    src=message.id,
                                    dst=method.id,
                                    edge_type="dispatches_to",
                                    evidence_type="naming_convention",
                                    line=message.span.start_line if message.span else 0,
                                    origin=PASS_ID,
                                    origin_run_id=run.execution_id,
                                    meta={"framework_dispatch": "ipdl"},
                                    derived_from=[message.id, method.id, cls.id, *via],
                                ))
    return list(edges.values())


def _receiver_classes(edge: Edge) -> list[tuple[str, str]]:
    """The class names a ``Send`` call site gives for its receiver, each with
    its ``resolved_by`` mark: the receiver's type, the written qualifiers, or
    the enclosing class."""
    meta = edge.meta or {}
    for key, mark in (
        ("receiver_type_hint", resolved_by.RECEIVER_TYPE),
        ("qualifier", resolved_by.QUALIFIED),
        ("enclosing_class", resolved_by.OWN_TYPE),
    ):
        # ``<key>_values``: the calls of several lines, merged into one edge.
        written = meta.get(f"{key}_values") or [meta.get(key)]
        names = dict.fromkeys(pointed_class(w) for w in written if isinstance(w, str))
        if names:
            return [(name, mark) for name in names]
    return []


def _call_lines(edge: Edge) -> list[int]:
    """Every line the stub's call is written on."""
    lines = (edge.meta or {}).get("call_lines")
    return lines if isinstance(lines, list) else [edge.line]


def _sent_message(
    actors: _Actors, name: str, receiver: str, caller: "Symbol",
) -> Optional["Symbol"]:
    """The message ``receiver.Send<name>()`` sends, or ``None``."""
    classes, sides = actors.sent_by(receiver, caller)
    if any(actors.cpp.lookup(cls, f"Send{name}") is not None for cls in classes):
        return None
    found = {
        message.id: message
        for protocol, side in sides
        for message in actors.messages[protocol.id]
        if _send_name(message) == name and _OTHER_SIDE[side] in _received_by(message)
    }
    return next(iter(found.values())) if len(found) == 1 else None


def _sending_edges(actors: _Actors, ctx: LinkerContext, run: AnalysisRun) -> list[Edge]:
    """C++ caller to message, one edge per call line (edge dedup folds them)."""
    edges: list[Edge] = []
    for edge in ctx.edges:
        if edge.edge_type != "calls" or edge.is_resolved:
            continue
        callee = str((edge.meta or {}).get("callee_name") or "")
        caller = actors.cpp.by_id.get(edge.src)
        if not callee.startswith("Send") or caller is None or caller.language != "cpp":
            continue
        receivers = _receiver_classes(edge)
        # Which of several qualifiers stands on which line is not recorded.
        lines = _call_lines(edge) if len(receivers) == 1 else [edge.line]
        for receiver, mark in receivers:
            message = _sent_message(actors, callee.removeprefix("Send"), receiver, caller)
            if message is None:
                continue
            edges.extend(Edge.create(
                src=caller.id,
                dst=message.id,
                edge_type="calls",
                evidence_type="naming_convention",
                line=line,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                resolved_by=mark,
                meta={"protocol": "ipc"},
                derived_from=[edge.id, message.id],
            ) for line in lines)
    return edges


def _serializer_edges(actors: _Actors, ctx: LinkerContext, run: AnalysisRun) -> list[Edge]:
    """Message to the ``ParamTraits`` specialization of each parameter type."""
    serializers: dict[str, list[Symbol]] = defaultdict(list)
    for symbol in ctx.symbols:
        if symbol.language == "cpp" and symbol.kind == "method":
            match = _PARAM_TRAITS.fullmatch(symbol.name)
            if match is not None:
                serializers["".join(match["type"].split()).removeprefix("::")].append(symbol)
    return [
        Edge.create(
            src=message.id,
            dst=serializer.id,
            edge_type="calls",
            evidence_type="naming_convention",
            line=message.span.start_line if message.span else 0,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            resolved_by=resolved_by.KEY_MATCH,
            meta={"protocol": "ipc"},
            # derived-from endpoints: the message's own meta spells the type
            #   the serializer's own name specializes
            derived_from=[message.id, serializer.id],
        )
        for messages in actors.messages.values()
        for message in messages
        for cpp_type in _cpp_types(message)
        for serializer in serializers.get(cpp_type, ())
    ]


@register_linker(
    "ipdl-actor-linker",
    # After inheritance (15), whose edges say which class derives from a
    # generated base, and after inherited-calls (18), which resolves a Send
    # method the class itself declares.
    priority=20,
    description="Gecko IPDL messages to the C++ Recv methods and Send call sites",
    activation=LinkerActivation(language_pairs=[("ipdl", "cpp")]),
    depends_on=[["ipdl"], ["cpp"]],
    # ADR-0057 §14.1: the ``SendBar`` stub is the message itself; nothing else
    # defines the method.
    supersedes_consumed_stub=True,
)
def link_ipdl_actors(ctx: LinkerContext) -> LinkerResult:
    """See module docstring for the algorithm."""
    started = time.monotonic()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)
    actors = _Actors(ctx)
    edges = [
        *_receiving_edges(actors, run),
        *_sending_edges(actors, ctx, run),
        *_serializer_edges(actors, ctx, run),
    ]
    run.duration_ms = int((time.monotonic() - started) * 1000)
    if not edges:
        run.silence_reason = silence_reason_for_candidates(actors.messages)
    return LinkerResult(symbols=[], edges=edges, run=run)
