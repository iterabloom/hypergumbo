# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a call's own code states about each argument: ``meta["arguments"]``.

Among overloads of one name on one type that take a call's argument count
equally well, the shared pass could only keep one by declaration order
(INV-jutog, WI-tosut): nothing said what the call passes. This key is the
analyzer saying it, so that ``argument_fit`` can drop an overload the
arguments cannot reach and ``overload_arity`` can choose among the rest
(ADR-0064, "Step 1 after the rollout", ruling 2).

THE FACT. On an unresolved ``calls`` / ``instantiates`` edge, one list with
one entry per argument the call writes, in the order written. An entry is a
dict holding only what the caller's own code states:

* ``label``: the name the call gives the argument (Kotlin ``f(timeout =
  1)``, C# ``f(timeout: 1)``);
* ``type``: the argument's type as written in the caller's language, type
  arguments kept: a literal's type in the language's own name (Java ``"x"``
  is ``String``, ``1`` is ``int``; Kotlin ``Int``; C# ``int``), a parameter,
  local or field the analyzer has a declared type for, a construction, a
  cast. The text of a type node or the language's name for a literal, never
  parsed out of ``Symbol.signature`` (ADR-0058);
* ``shape``: ``"lambda"`` (a lambda, anonymous function or method
  reference), ``"null"`` (the null literal) or ``"key_path"`` (a Swift
  key-path literal, ``\\.path``), when no type is stated;
  a ``lambda`` may say how many parameters it declares (``arity``: C#
  ``x => ..`` 1, ``(a, b) => ..`` 2, ``() => ..`` 0), which a delegate
  type of another parameter count cannot take (``argument_fit``), and
  whether it is the call's unlabelled TRAILING closure (``trailing``:
  Swift's ``f(x) { }`` ``True``, ``f(x, { })`` ``False``), which a language
  binding a trailing closure by its own rule reads (``argument_fit.bindings``);
  a list whose closures say nothing of it is read both ways;
* ``origin``: where the value came from when it is a call's result the
  analyzer did not type: a ``call`` origin of :mod:`hypergumbo_core.
  receiver_origin`, the same nested value a receiver's origin is;
* nothing (``{}``): an argument nothing is stated about.

``type``, ``shape`` and ``origin`` exclude one another in one entry.

WHEN. Only when the call's argument count is known (no spread, no splat):
the list's length IS the count, and ``argument_count`` beside it says the
same number. ``analyze.base.make_unresolved_edge`` is the only writer and
refuses a list of another length or of a shape :func:`well_formed` does not
read.

READING IT BACK. ``meta`` is an open dict read back from artifacts, so a
reader asks :func:`stated`, which answers only a list of the shape above;
anything else is read as nothing stated. The key is per call site
(``axis_meta_keys``): where the sites one stub stands for differ, the
singular key is gone and ``arguments_values`` lists what each said, and
:func:`stated` answers ``None``, as for a stub that states nothing.
"""
from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any, Final

from .receiver_origin import CALL
from .receiver_origin import well_formed as _origin_well_formed

ARGUMENTS_KEY: Final[str] = "arguments"

#: A lambda, an anonymous function or a method reference.
LAMBDA: Final[str] = "lambda"
#: The null literal.
NULL: Final[str] = "null"
#: A key-path literal (Swift ``\.path``, ``\Root.path``).
KEY_PATH: Final[str] = "key_path"
#: The shapes an entry may state (a bounded enum).
SHAPES: Final[frozenset[str]] = frozenset({LAMBDA, NULL, KEY_PATH})

#: The keys an entry may hold. ``type``, ``shape`` and ``origin`` exclude
#: one another.
_ENTRY_KEYS: Final[frozenset[str]] = frozenset(
    {"label", "type", "shape", "origin", "arity", "trailing"},
)
_EXCLUSIVE: Final[tuple[str, ...]] = ("type", "shape", "origin")


def argument_entry(
    *,
    label: str | None = None,
    type_: str | None = None,
    shape: str | None = None,
    origin: Mapping[str, Any] | None = None,
    arity: int | None = None,
    trailing: bool | None = None,
) -> dict[str, Any]:
    """One entry of ``meta["arguments"]``. Raises ``ValueError`` for what
    :func:`well_formed` would not read back (two of ``type_``, ``shape``,
    ``origin``; an empty label or type; an undeclared shape; an origin that
    is not a ``call`` origin; an ``arity`` that is no count, or not on a
    lambda; a ``trailing`` not on a lambda)."""
    entry: dict[str, Any] = {}
    if label is not None:
        entry["label"] = label
    if type_ is not None:
        entry["type"] = type_
    if shape is not None:
        entry["shape"] = shape
    if arity is not None:
        entry["arity"] = arity
    if trailing is not None:
        entry["trailing"] = trailing
    if origin is not None:
        entry["origin"] = copy.deepcopy(dict(origin))
    if not _entry_well_formed(entry):
        raise ValueError(f"{entry!r} is not an argument entry hypergumbo_core.arguments reads")
    return entry


def stated(meta: Mapping[str, Any] | None) -> list[dict[str, Any]] | None:
    """The argument list a stub's ``meta`` states, when :func:`well_formed`
    reads it; ``None`` for no key and for any other value."""
    value = (meta or {}).get(ARGUMENTS_KEY)
    return value if well_formed(value) else None


def well_formed(value: object) -> bool:
    """Is ``value`` an argument list of the shape the module docstring gives?"""
    return isinstance(value, list) and all(_entry_well_formed(entry) for entry in value)


def _entry_well_formed(entry: object) -> bool:
    if not isinstance(entry, dict) or not entry.keys() <= _ENTRY_KEYS:
        return False
    if sum(key in entry for key in _EXCLUSIVE) > 1:
        return False
    for key in ("label", "type"):
        if key in entry and (not isinstance(entry[key], str) or not entry[key]):
            return False
    if "shape" in entry and entry["shape"] not in SHAPES:
        return False
    if "arity" in entry and not (
        entry.get("shape") == LAMBDA and isinstance(entry["arity"], int)
        and not isinstance(entry["arity"], bool) and entry["arity"] >= 0
    ):
        return False
    if "trailing" in entry and not (
        entry.get("shape") == LAMBDA and isinstance(entry["trailing"], bool)
    ):
        return False
    origin = entry.get("origin")
    return origin is None or (
        _origin_well_formed(origin) and isinstance(origin, dict) and origin["kind"] == CALL
    )

