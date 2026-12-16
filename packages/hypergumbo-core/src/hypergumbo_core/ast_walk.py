# SPDX-License-Identifier: AGPL-3.0-or-later
"""One ``ast.walk`` of a module, kept while the module lives.

The Python analyzer walks each module's whole tree from about a dozen
helpers (symbols, imports, registrations, router prefixes, call-site types,
access modes...). Each ``ast.walk`` rebuilds the node order through
``ast.iter_child_nodes``, and that re-walking was about half of the
analyzer's time on ``hypergumbo-tracker`` (ADR-0068's profile).
:func:`walk_module` walks a module once and hands every later caller the
same nodes in the same order.

The order is ``ast.walk``'s, so a caller sees exactly what it saw before,
on one condition: nobody changes a node's child fields after the first
walk. Neither the analyzer nor the dataflow annotator does; they read the
tree and, at most, add attributes of their own, which ``ast.walk`` does not
follow.

The walk is kept in a :class:`weakref.WeakKeyDictionary` keyed by the
module, without the module itself (a value that held its key would keep
the entry alive forever), and the module is put back in front on each call;
copying a tuple is far cheaper than walking. Anything but an
``ast.Module`` (a function, a class, a statement) is walked afresh: those
walks are small, numerous, and not worth keeping.
"""
from __future__ import annotations

import ast
import weakref
from collections.abc import Iterable

_WALKS: weakref.WeakKeyDictionary[ast.AST, tuple[ast.AST, ...]] = weakref.WeakKeyDictionary()


def walk_module(node: ast.AST) -> Iterable[ast.AST]:
    """``ast.walk(node)``, from a kept walk when ``node`` is a module."""
    if not isinstance(node, ast.Module):
        return ast.walk(node)
    rest = _WALKS.get(node)
    if rest is None:
        walk = ast.walk(node)
        next(walk)  # the module itself
        rest = _WALKS[node] = tuple(walk)
    return (node, *rest)
