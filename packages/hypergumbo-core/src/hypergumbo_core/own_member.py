# SPDX-License-Identifier: AGPL-3.0-or-later
"""The members a type declares, as a call in the type's body sees them (ADR-0064).

A bare call or a ``this.`` call inside a class names, first, a member the
class itself declares; that is the language's own evidence, in hand in the
caller's file, and an analyzer binds it without asking any run-wide table.
Seven analyzers wrote this rule each for itself (Java, Kotlin, Groovy, PHP,
Scala, Objective-C, C++: the call-graph plan's section 3.5). This is the one
shared copy; the Dart analyzer is its first user, and folding the seven into
it is plan 2's work, not done here.

HOW IT WORKS. The type is found by POSITION: the nearest ancestor of the
call of one of the analyzer's type-declaration node types that has a symbol
(``analyze.base.enclosing_declared_symbol``), never by name, so two
same-named types of one file (a local class, an extension of each) are not
confused. Its members are the analyzer's symbols named ``<type>.<member>``
whose declaration lies inside the type's span: the analyzer supplies them by
that name (``members_named``), already narrowed to what its language calls a
member (Dart leaves out a local function, which it names like a method).
What the member is (a method to bind, a field or getter whose value is
called) is the caller's to read from the kinds; an inherited member is the
inherited-calls linker's walk, not this. Where the language dispatches such a
call on the object at run time (Dart reads an instance member found by the
lexical lookup as ``this.m()``), the member found here is the STATIC target,
an approximation: a subclass's override may be what runs.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, AbstractSet, Any, Mapping, Sequence

from .analyze.base import SymbolsAt, enclosing_declared_symbol

if TYPE_CHECKING:
    from .ir import Symbol


def own_members(
    node: Any,
    name: str,
    index: SymbolsAt,
    type_nodes: AbstractSet[str],
    members_named: Mapping[str, Sequence["Symbol"]],
) -> list["Symbol"]:
    """The members ``name`` of the type whose body holds ``node``, in
    declaration order: none when no declared type holds it or the type
    declares no member of the name.

    ``index``: the file's symbols by position (``analyze.base.symbols_at``);
    ``type_nodes``: the node types that declare a type; ``members_named``:
    the file's members by their owner-qualified name.
    """
    owner = enclosing_declared_symbol(node, index, type_nodes)
    span = owner.span if owner is not None else None
    if owner is None or span is None:
        return []
    return [
        member for member in members_named.get(f"{owner.name}.{name}", ())
        if member.path == owner.path and member.span is not None
        and span.start_line <= member.span.start_line <= span.end_line
    ]
