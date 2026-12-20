# SPDX-License-Identifier: AGPL-3.0-or-later
"""Walks over a tree-sitter tree: every node, in source order, without recursion.

How it works
------------
``iter_tree`` and ``iter_tree_with_context`` step a ``TreeCursor`` from the
node they are given: down to the first child, across to the next sibling,
and back up when a node has no sibling left. A cursor made from a node is
bounded by it, so a walk from a subtree never leaves the subtree. The order
is pre-order, leftmost child first, anonymous nodes included: the order of a
stack walk over ``node.children``. The first node yielded is the node given,
the same object (the cursor's ``Node`` for it is a new one), so a caller that
skips the start by identity (``n is not root``) skips it.

Why a cursor
------------
``node.children`` builds a new Python list of new ``Node`` objects at every
call, and the analyzers walk every file several times over (symbols, edges,
guards, scopes, dataflow, complexity). The cursor makes the same steps in C
and builds one ``Node`` per node visited, so a full walk costs about half of
what the list walk costs, and the walk is one of the largest costs of the
analyzers on a large repository. Neither walk recurses, so a deeply nested
source (generated or framework code nests past Python's 1000-frame limit)
cannot raise ``RecursionError``.

The module imports nothing from the rest of hypergumbo, so ``dataflow``,
``analyze.cyclomatic`` and ``analyze.base`` (which re-exports both walkers
for the analyzers that import them from there) can all use it without an
import cycle.

A stand-in that is not a ``tree_sitter.Node`` (a test's ``MagicMock`` answers
every attribute, ``walk`` included, and its cursor never runs out of
children) is walked through its ``children`` lists instead, in the same
order.
"""
from __future__ import annotations

import functools
from collections.abc import Container
from typing import TYPE_CHECKING, Iterator, Optional

if TYPE_CHECKING:
    import tree_sitter


@functools.cache
def _tree_sitter_node_type() -> Optional[type]:
    """``tree_sitter.Node``, or ``None`` where the library is not installed."""
    try:
        import tree_sitter
    except ImportError:  # pragma: no cover - every analyzer needs tree_sitter
        return None
    return tree_sitter.Node


def _is_tree_sitter_node(node: object) -> bool:
    """True for a real ``tree_sitter.Node``, the only kind a cursor can walk.

    A test's ``MagicMock`` answers every attribute, ``walk`` included, and its
    cursor's ``goto_first_child`` is always truthy, so the walkers ask for the
    type rather than for the method."""
    node_type = _tree_sitter_node_type()
    return node_type is not None and type(node) is node_type


def iter_tree(root: "tree_sitter.Node") -> Iterator["tree_sitter.Node"]:
    """Iterate over all nodes in a tree-sitter tree without recursion.

    Steps a ``TreeCursor`` from ``root`` (see the module docstring for why),
    so a walk from a subtree stays inside it. The order is pre-order, leftmost
    child first, anonymous nodes included. Anything that is not a
    ``tree_sitter.Node`` is walked through its ``children`` lists instead, in
    the same order.

    Args:
        root: The root node of the tree to traverse

    Yields:
        Each node in depth-first order.

    Example:
        for node in iter_tree(tree.root_node):
            if node.type == "function_definition":
                # process function...
    """
    if not _is_tree_sitter_node(root):
        stack: list["tree_sitter.Node"] = [root]
        while stack:
            node = stack.pop()
            yield node
            # Add children in reverse order so leftmost is processed first
            stack.extend(reversed(node.children))
        return
    cursor = root.walk()
    first_child = cursor.goto_first_child
    next_sibling = cursor.goto_next_sibling
    parent = cursor.goto_parent
    # The first node yielded is ``root`` itself, the object the caller holds,
    # as the ``children`` walk yielded it: a caller may skip it by identity
    # (``n is not root``), and the cursor's own ``Node`` for it never is.
    node = root
    while True:
        yield node
        if first_child():
            # ``cursor.node`` is typed Optional for an empty cursor; one made
            # from a node always stands on a node. Not ``cast``: a call per
            # node visited.
            node = cursor.node  # type: ignore[assignment]
            continue
        while not next_sibling():
            if not parent():
                return
        node = cursor.node  # type: ignore[assignment]


def iter_tree_with_context(
    root: "tree_sitter.Node",
    context_types: Container[str],
) -> Iterator[tuple["tree_sitter.Node", Optional["tree_sitter.Node"]]]:
    """Iterate over nodes with parent context tracking.

    Useful for edge extraction where we need to know the enclosing
    function/method when processing call expressions.

    Args:
        root: The root node of the tree to traverse
        context_types: Node types that establish context (e.g., {"function_definition"})

    Yields:
        Tuples of (node, context_node) where context_node is the nearest
        ancestor matching one of context_types, or None if outside any context.

    Example:
        for node, func_ctx in iter_tree_with_context(tree.root_node, {"function_definition"}):
            if node.type == "call_expression" and func_ctx:
                # We know which function contains this call
    """
    # The same cursor walk as ``iter_tree``, with the
    # context of each depth kept on a stack beside the cursor: the children
    # of a node share one context, so it is pushed on the way down and popped
    # on the way back up.
    if not _is_tree_sitter_node(root):
        # Stack entries: (node, current_context)
        stack: list[tuple["tree_sitter.Node", Optional["tree_sitter.Node"]]] = [
            (root, None)
        ]
        while stack:
            node, context = stack.pop()

            # Update context if this node is a context type
            new_context = node if node.type in context_types else context

            yield node, context

            # Add children with updated context
            for child in reversed(node.children):
                stack.append((child, new_context))
        return
    cursor = root.walk()
    contexts: list[Optional["tree_sitter.Node"]] = [None]
    node = root  # ``root`` itself first, as in iter_tree
    while True:
        context = contexts[-1]
        yield node, context
        if cursor.goto_first_child():
            contexts.append(node if node.type in context_types else context)
            node = cursor.node  # type: ignore[assignment]  # see iter_tree
            continue
        while not cursor.goto_next_sibling():
            if not cursor.goto_parent():
                return
            contexts.pop()
        node = cursor.node  # type: ignore[assignment]  # see iter_tree
