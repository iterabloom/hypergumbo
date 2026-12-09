# SPDX-License-Identifier: AGPL-3.0-or-later
"""The attributes a language defines for itself, apart from those a program adds.

An attribute on a declaration is either one of the language's own
(``@available``, ``@inlinable``, ``@objc``, ``@MainActor``) or something
the program or a library brings: a macro (``@Observable``, ``@Reducer``,
``@DependencyClient``), a property wrapper (``@Published``, ``@State``) or a
result builder (``@ViewBuilder``). The language's own attributes tell the
compiler how to compile, expose or isolate the declaration; they register it
with nothing and add no member to it. What a program brings may do either,
and the run does not know which.

Two readers need that line drawn, and draw it with this table:

* ``dead-code-maybe --exclude-annotated`` sets aside a candidate that carries
  a signal that something outside the call graph may reach it (a decorator,
  an annotation, a framework concept), on itself or on its containing type.
  A language's own attribute is no such signal (``@usableFromInline``
  makes a declaration visible to inlined code, it does not register it),
  EXCEPT the ones that hand the declaration to a caller the run does not
  see (:data:`SWIFT_RUNTIME_REACHED_ATTRIBUTES`: the Objective-C runtime,
  Interface Builder, the program's launch, a dynamic member or call
  written as plain syntax). On a callable they stay signals: no rule of
  the run reaches an ``@IBAction`` otherwise. On a TYPE, whose attributes
  are read for every member, only the one that hands EVERY member to the
  runtime signals (:data:`SWIFT_EVERY_MEMBER_ATTRIBUTES`, ``@objcMembers``):
  ``@dynamicMemberLookup`` reaches one subscript and ``@main`` one
  ``main()``, not the type's other members.
* A construction's competitor row (``construction.py``) asks whether an
  attribute on a type may add initializers the source does not write: a
  macro may; a language attribute does not.

Only Swift is tabled. Every other language answers "every decorator is a
signal", which is what the readers did before the table existed.

Where the Swift names come from. No copy of the language reference or of
the compiler's attribute definitions is on this machine, and the grammar
(``tree_sitter_swift``) parses every attribute alike; the table is WRITTEN
FROM MEMORY of The Swift Programming Language, chapter "Attributes", and of
the compiler's underscored attributes, group by group below. A name missing
here is read as a program's attribute, so a gap errs toward a signal (a
candidate kept out of the dead list, an initializer not chosen), never
toward a wrong claim. Besides the list, every name beginning with ``_`` is
the compiler's: underscored attributes are the compiler's own spellings
(``@_spi``, ``@_transparent``, ``@_disfavoredOverload``), and a program's
macro or wrapper is not spelled that way in the trees measured.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

#: Declaration attributes of the reference's "Declaration Attributes"
#: section: availability, ABI and inlining, dynamic member and call
#: forms, entry points, warnings, the Objective-C bridge, testing access.
_SWIFT_DECLARATION_ATTRIBUTES: frozenset[str] = frozenset({
    "attached", "available", "backDeployed", "discardableResult",
    "dynamicCallable", "dynamicMemberLookup", "freestanding", "frozen",
    "GKInspectable", "inlinable", "inline", "main", "nonobjc",
    "NSApplicationMain", "NSCopying", "NSManaged", "objc", "objcMembers",
    "requires_stored_property_inits", "testable", "UIApplicationMain",
    "usableFromInline", "warn_unqualified_access", "retroactive",
    "preconcurrency", "unchecked", "exclusivity", "storageRestrictions",
})

#: The markers that make a declaration a property wrapper, a result builder
#: or a global actor: they say what the declaration IS, and register it
#: with nothing.
_SWIFT_DECLARATION_ROLE_MARKERS: frozenset[str] = frozenset({
    "propertyWrapper", "resultBuilder", "globalActor",
})

#: Concurrency: the standard library's global actor and the isolation and
#: sending markers.
_SWIFT_CONCURRENCY_ATTRIBUTES: frozenset[str] = frozenset({
    "MainActor", "Sendable", "isolated", "concurrent",
})

#: The reference's "Interface Builder Attributes".
_SWIFT_INTERFACE_BUILDER_ATTRIBUTES: frozenset[str] = frozenset({
    "IBAction", "IBSegueAction", "IBOutlet", "IBDesignable", "IBInspectable",
})

#: The reference's "Type Attributes" (written on a type, they can reach a
#: declaration's text through a parameter list), and the differentiable
#: programming attributes.
_SWIFT_TYPE_ATTRIBUTES: frozenset[str] = frozenset({
    "autoclosure", "convention", "escaping", "noescape",
    "differentiable", "derivative", "transpose", "noDerivative",
})

#: Marker attributes of the standard library's own protocols
#: (``@rethrows protocol AsyncSequence``).
_SWIFT_STANDARD_LIBRARY_MARKERS: frozenset[str] = frozenset({
    "rethrows", "reasync",
})

#: Every Swift attribute the language defines, by name as the analyzer writes
#: it (``meta["decorators"][i]["name"]``: the attribute's name without its
#: argument list).
SWIFT_LANGUAGE_ATTRIBUTES: frozenset[str] = (
    _SWIFT_DECLARATION_ATTRIBUTES | _SWIFT_DECLARATION_ROLE_MARKERS
    | _SWIFT_CONCURRENCY_ATTRIBUTES | _SWIFT_INTERFACE_BUILDER_ATTRIBUTES
    | _SWIFT_TYPE_ATTRIBUTES | _SWIFT_STANDARD_LIBRARY_MARKERS
)

#: The language attributes that hand a declaration to a caller outside the
#: program's call graph: the Objective-C runtime (selectors, KVO, Core
#: Data), Interface Builder, the program's launch, and the dynamic member
#: and call forms the compiler rewrites from plain syntax.
SWIFT_RUNTIME_REACHED_ATTRIBUTES: frozenset[str] = frozenset({
    "objc", "objcMembers", "NSManaged", "GKInspectable",
    "IBAction", "IBSegueAction", "IBOutlet", "IBInspectable",
    "main", "UIApplicationMain", "NSApplicationMain",
    "dynamicCallable", "dynamicMemberLookup",
})

#: The language attributes that, written on a type, hand every member of
#: it to a runtime caller.
SWIFT_EVERY_MEMBER_ATTRIBUTES: frozenset[str] = frozenset({"objcMembers"})

_LANGUAGE_ATTRIBUTES: dict[str, frozenset[str]] = {"swift": SWIFT_LANGUAGE_ATTRIBUTES}
_RUNTIME_REACHED: dict[str, frozenset[str]] = {"swift": SWIFT_RUNTIME_REACHED_ATTRIBUTES}
_EVERY_MEMBER: dict[str, frozenset[str]] = {"swift": SWIFT_EVERY_MEMBER_ATTRIBUTES}


def is_language_attribute(language: str | None, name: str) -> bool:
    """Whether ``name`` is an attribute ``language`` defines for itself
    (never, for a language with no table)."""
    own = _LANGUAGE_ATTRIBUTES.get(language or "")
    if own is None:
        return False
    return name in own or name.startswith("_")


def signalling_decorators(
    language: str | None, decorators: Iterable[Any], *, on_type: bool = False,
) -> list[Any]:
    """The entries of a ``meta["decorators"]`` list that signal a caller
    outside the call graph, in order: every entry but the language's own
    attributes, which signal only when they hand the declaration to a
    runtime caller (:data:`SWIFT_RUNTIME_REACHED_ATTRIBUTES`), or, read
    ``on_type`` for a member of the type that carries them, every member
    (:data:`SWIFT_EVERY_MEMBER_ATTRIBUTES`). An entry is a ``{"name": ...}``
    record or a bare name; one whose name is missing is kept."""
    reached = (_EVERY_MEMBER if on_type else _RUNTIME_REACHED).get(language or "", frozenset())
    kept: list[Any] = []
    for entry in decorators:
        name = entry.get("name") if isinstance(entry, dict) else entry
        if (isinstance(name, str) and is_language_attribute(language, name)
                and name not in reached):
            continue
        kept.append(entry)
    return kept
