# SPDX-License-Identifier: AGPL-3.0-or-later
"""Choosing among the nodes that stand for a class an interface definition generates.

``class PCacheParent`` is C++ no checkout holds: the build writes it from
``PCache.ipdl``. The IDL analyzers mint it at the definition's line
(``meta["generated_from"]``), and the C++ analyzer may keep a node for a forward
declaration of it as well (``class PCacheParent;`` in some header). Linkers that
bind a class by name meet both, and all must choose the same one: the
inheritance linker ends ``extends`` edges on it, and the method index files
``nsIWeakReference::QueryReferent`` under it. This module is that one choice.

It imports no linker, so every linker can read it.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..ir import Symbol

#: The languages whose declarations a build turns into C++.
INTERFACE_DEFINITION_LANGUAGES = frozenset({"ipdl", "webidl", "xpidl"})


def path_affinity(candidates: Iterable["Symbol"], path: str) -> list["Symbol"]:
    """Of ``candidates``, those sharing the most leading directories with ``path``.

    The rule for a definition that exists once per platform
    (``widget/cocoa/PCompositorWidget.ipdl`` beside ``widget/gtk/...``).
    """
    here = path.split("/")[:-1]

    def shared(symbol: "Symbol") -> int:
        count = 0
        for ours, theirs in zip(here, symbol.path.split("/")[:-1], strict=False):
            if ours != theirs:
                break
            count += 1
        return count

    ranked = [(shared(symbol), symbol) for symbol in candidates]
    best = max((count for count, _symbol in ranked), default=0)
    return [symbol for count, symbol in ranked if count == best]


def generated_class_first(candidates: list["Symbol"], path: str) -> list["Symbol"]:
    """``candidates`` with each generated class standing for its forward
    declaration, as the file ``path`` sees it.

    A class the tree DEFINES under that qualified name (a checked-in generated
    header: a body over several lines) wins over both nodes; the IDL interface it
    is generated from has the same name and is no such definition. Of several
    generated classes of one name, the nearest (:func:`path_affinity`).
    """
    generated = [c for c in candidates if "generated_from" in (c.meta or {})]
    if not generated:
        return candidates
    written = [c for c in candidates if "generated_from" not in (c.meta or {})]
    language = generated[0].language
    defined = {
        c.qualified_name for c in written
        if c.language == language and c.span is not None and c.span.end_line > c.span.start_line
    }
    kept = [
        nearest
        for name in dict.fromkeys(g.qualified_name for g in generated)
        if name not in defined
        for nearest in path_affinity([g for g in generated if g.qualified_name == name], path)
    ]
    names = {g.qualified_name for g in kept}
    return [*kept, *(c for c in written if c.qualified_name not in names)]
