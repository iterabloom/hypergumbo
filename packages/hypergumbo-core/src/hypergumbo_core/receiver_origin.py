# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where a receiver nobody could type came from: ``meta["receiver_origin"]``.

An analyzer types a call's result only when it resolved the call itself.
Since the shared pass resolves most calls after the analyzers (ADR-0064),
``val call = client.newCall(r); call.execute()`` leaves ``call`` untyped, and
the stub for ``execute`` said nothing about its receiver. This key is the
analyzer saying where the receiver CAME FROM, so that the pass can resolve
that call itself and read the type its callee declares it returns
(``linkers.inherited_calls``; ADR-0064, "Step 1 after the rollout").

THE FACT. On an unresolved call-family edge, one nested JSON value of one of
two kinds:

* ``{"kind": "call", "callee": .., ...}``: the receiver is the result of a
  call. The producing call is stated as a stub of it would state it: its
  ``callee`` as written, and, where the analyzer has them, its
  ``argument_count``, ``qualifier`` (the owner it names), its own
  ``receiver_type_hint``, ``enclosing_class`` (a bare or ``this`` call
  written in that type), ``super_receiver`` (only when true) and
  ``call_construct``. When the producing call's own receiver is itself
  untyped, ``receiver`` holds that receiver's origin, of either kind:
  another call (a chain: ``f().g().h()``) or a builtin value
  (``"x".trim().length()``). The three ways a call result reaches a
  receiver (inline, a local bound to it, a field of the file whose
  initializer is it) are all this kind; nothing says which, because no
  reader needs it.
* ``{"kind": "builtin_value"}``: the receiver is a literal or another value
  of the language itself (``"x".trim()``), an instance of no type the
  repository declares.

WHAT IT CLAIMS. Only where the value came from, as the caller's code writes
it. Not its type: the pass decides that, or leaves the call open. Not that
the producing call resolves: it may be a library's. A stub carries the key
only when it carries none of ``receiver_type_hint``, ``qualifier``,
``super_receiver`` and ``inherited_field_receiver`` (audit 0031, pair 7):
those say what the receiver IS, and an origin beside them would be a second
answer. ``analyze.base.make_unresolved_edge`` is the only writer and enforces
it.

DEPTH. At most ``DEPTH_CAP`` nested ``call`` links, the stub's own origin
counting as one. A deeper chain states no origin at all: a chain cut short
would read its last link as a call with no receiver, and type the wrong
call. :func:`call_origin` answers ``None`` for one; a producer that gets
``None`` for a receiver's origin states no origin for the calls on it
either, since the builder cannot tell "no receiver" from "too deep".

READING IT BACK. ``meta`` is an open dict read back from artifacts, so a
reader asks :func:`stated`, which answers only a value of the shape above
(every key known, every value of its type, within the cap); anything else
is read as no origin. The key is per call site (``axis_meta_keys``): where
the sites of one stub differ, ``receiver_origin_values`` lists them and the
singular key is gone (``ir.receiver_varies_by_site``).
"""
from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any, Final

from .call_constructs import all_call_construct_values

RECEIVER_ORIGIN_KEY: Final[str] = "receiver_origin"

#: The receiver is the result of a call.
CALL: Final[str] = "call"
#: The receiver is a literal or another value of the language itself.
BUILTIN_VALUE: Final[str] = "builtin_value"

#: The most nested ``call`` links one origin holds, its own included.
DEPTH_CAP: Final[int] = 8

#: The keys a ``call`` origin may hold besides ``kind`` and ``callee``, with
#: the type each value has.
_CALL_FACTS: Final[dict[str, type]] = {
    "argument_count": int, "qualifier": str, "receiver_type_hint": str,
    "enclosing_class": str, "super_receiver": bool, "call_construct": str,
    "receiver": dict,
}

#: Facts that say what the producing call's receiver is; a stated
#: ``receiver`` origin is one more, and excludes them.
_RECEIVER_NAMED_BY: Final[tuple[str, ...]] = (
    "receiver_type_hint", "qualifier", "enclosing_class", "super_receiver",
)


def call_origin(
    callee: str,
    *,
    argument_count: int | None = None,
    qualifier: str | None = None,
    receiver_type_hint: str | None = None,
    enclosing_class: str | None = None,
    super_receiver: bool = False,
    call_construct: str | None = None,
    receiver: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """The origin of a receiver that is the result of the call ``callee``,
    as the plain value the stub carries; ``None`` when the chain it ends
    would hold more than ``DEPTH_CAP`` calls, or when what is given is not
    an origin :func:`stated` would read back (an empty callee, a ``receiver``
    beside a fact that already names the producing call's receiver).

    ``receiver``: the origin of the producing call's OWN receiver, when that
    receiver is itself an untyped value (a call's result, a literal). Left
    out when the producing call's receiver is typed, named, ``this`` or
    absent; those are the other arguments."""
    value: dict[str, Any] = {"kind": CALL, "callee": callee}
    if argument_count is not None:
        value["argument_count"] = argument_count
    if qualifier is not None:
        value["qualifier"] = qualifier
    if receiver_type_hint is not None:
        value["receiver_type_hint"] = receiver_type_hint
    if enclosing_class is not None:
        value["enclosing_class"] = enclosing_class
    if super_receiver:
        value["super_receiver"] = True
    if call_construct is not None:
        value["call_construct"] = call_construct
    if receiver is not None:
        value["receiver"] = copy.deepcopy(dict(receiver))
    return value if well_formed(value) else None


def builtin_value_origin() -> dict[str, Any]:
    """The origin of a receiver that is a value of the language itself."""
    return {"kind": BUILTIN_VALUE}


def stated(meta: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The origin a stub's ``meta`` states, when it is one :func:`well_formed`
    reads; ``None`` for no key and for any other value."""
    value = (meta or {}).get(RECEIVER_ORIGIN_KEY)
    return value if well_formed(value) else None


def well_formed(value: object) -> bool:
    """Is ``value`` an origin of the shape the module docstring gives, within
    ``DEPTH_CAP``? Unknown keys, a value of the wrong type (a count that is
    a bool or negative, an empty string, a ``super_receiver`` that is not
    true, an undeclared ``call_construct``) and a ``receiver`` beside a fact
    that already names the producing call's receiver are not."""
    return _depth(value) is not None


def _depth(value: object) -> int | None:
    """How many ``call`` links ``value`` holds (0 for a builtin value), or
    ``None`` when it is not a well-formed origin."""
    if not isinstance(value, dict):
        return None
    if value.get("kind") == BUILTIN_VALUE:
        return 0 if value.keys() == {"kind"} else None
    if value.get("kind") != CALL:
        return None
    callee = value.get("callee")
    if not isinstance(callee, str) or not callee:
        return None
    facts = {key: fact for key, fact in value.items() if key not in ("kind", "callee")}
    for key, fact in facts.items():
        wanted = _CALL_FACTS.get(key)
        if wanted is None or type(fact) is not wanted:
            return None
        if (wanted is str and not fact) or (key == "super_receiver" and fact is not True):
            return None
    if facts.get("argument_count", 0) < 0:
        return None
    if "call_construct" in facts and facts["call_construct"] not in all_call_construct_values():
        return None
    inner = 0
    if "receiver" in facts:
        if any(key in facts for key in _RECEIVER_NAMED_BY):
            return None
        nested = _depth(facts["receiver"])
        if nested is None:
            return None
        inner = nested
    depth = inner + 1
    return depth if depth <= DEPTH_CAP else None
