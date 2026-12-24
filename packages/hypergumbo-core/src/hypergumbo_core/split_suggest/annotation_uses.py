# SPDX-License-Identifier: AGPL-3.0-or-later
"""Python annotations: which uses of a name are only an annotation, and when Python reads one.

WHY THE COMMAND NEEDS TO KNOW. What a cycle between two parts costs depends on
when each closing link binds (:mod:`.cycles`), and :func:`..graph.binds_at`
reads that off the edge's type and its source's kind. For an annotation both
are the wrong evidence, and the two backends err in opposite directions:

* the scip-python map records ``uses: tuple[Use, ...]`` in a class body as a
  ``references`` edge from the class, which reads as a load-time link, though
  under ``from __future__ import annotations`` nothing evaluates it
  (``cxx_value_flow.py`` read ``load_failure`` on two such links);
* the tree-sitter analyzer records some annotations and not others, so
  ``data: MessageData`` in a file with no future import, which Python does
  evaluate while the class body runs, is no link at all (mitmproxy
  ``http.py`` read ``lazy_import_fixes`` on a cycle that binds at load both
  ways).

No edge says "this is an annotation", so the file's own text is parsed with
:mod:`ast`. Nothing here makes a link: an annotation with no edge is listed
(:func:`without_link`), by name, as the mentions of :mod:`.unseen` are.

WHEN PYTHON READS AN ANNOTATION (up to 3.13; 3.14 evaluates all of them
lazily, and the survey does not say which Python the code is for):

* never, under ``from __future__ import annotations``;
* never, for an annotated assignment inside a function body;
* never, for a name inside quotes (``x: "Use"``, ``list["Use"]``): the
  interpreter keeps the text, and only a type checker reads it;
* when the enclosing function runs, for the signature of a nested function;
* otherwise while the module loads: a module-level or class-level annotated
  assignment, and the signature of a function or method defined there.

A name that is also used as a value on the same line (``x: Foo = Foo()``) is
not "only an annotation": the edge on that line may be the value's.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .graph import Link
from .units import FileUnits

LOAD, CALL, NEVER = "load", "call", "never"
#: A name written twice in annotations on one line is read at the sooner time.
_SOONEST = (LOAD, CALL, NEVER)


def _quoted_names(text: str) -> list[str]:
    """The names in a quoted annotation, or none when it is no expression."""
    try:
        tree = ast.parse(text.strip(), mode="eval")
    except (SyntaxError, ValueError):
        return []
    return [sub.id for sub in ast.walk(tree) if isinstance(sub, ast.Name)]


@dataclass(frozen=True)
class Use:
    """One name inside an annotation."""

    line: int
    name: str  # axis: free-text — the identifier as written
    when: str  # axis: bounded-enum — "load", "call" or "never" (module docstring)


@dataclass(frozen=True)
class Annotations:
    """The annotation uses of one Python file."""

    deferred: bool
    uses: tuple[Use, ...]
    #: (line, name) of every name used outside an annotation.
    values: frozenset[tuple[int, str]]

    def only(self, line: int, name: str) -> Use | None:
        """The annotation use of ``name`` on ``line``, when it has no other use there."""
        if (line, name) in self.values:
            return None
        found = [u for u in self.uses if u.line == line and u.name == name]
        return min(found, key=lambda u: _SOONEST.index(u.when), default=None)


class _Walk(ast.NodeVisitor):
    def __init__(self, deferred: bool) -> None:
        self.deferred = deferred
        self.depth = 0
        self.uses: list[Use] = []
        self.values: set[tuple[int, str]] = set()

    def _annotation(self, node: ast.expr | None, when: str) -> None:
        if node is None:
            return
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name):
                self.uses.append(Use(sub.lineno, sub.id, NEVER if self.deferred else when))
            elif isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                self.uses += [Use(sub.lineno, name, NEVER) for name in _quoted_names(sub.value)]

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        when = LOAD if self.depth == 0 else CALL
        args = node.args
        for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg):
            if arg is not None:
                self._annotation(arg.annotation, when)
        self._annotation(node.returns, when)
        for value in (*node.decorator_list, *args.defaults, *args.kw_defaults):
            if value is not None:
                self.visit(value)
        self.depth += 1
        for statement in node.body:
            self.visit(statement)
        self.depth -= 1

    visit_FunctionDef = _function
    visit_AsyncFunctionDef = _function

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._annotation(node.annotation, LOAD if self.depth == 0 else NEVER)
        self.visit(node.target)
        if node.value is not None:
            self.visit(node.value)

    def visit_Name(self, node: ast.Name) -> None:
        self.values.add((node.lineno, node.id))


def read(source: str | None) -> Annotations | None:
    """The annotation uses of a Python file's text; None when it cannot be parsed."""
    if source is None:
        return None
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return None
    deferred = any(
        isinstance(node, ast.ImportFrom) and node.module == "__future__"
        and any(alias.name == "annotations" for alias in node.names)
        for node in tree.body)
    walk = _Walk(deferred)
    walk.visit(tree)
    return Annotations(deferred=deferred, uses=tuple(walk.uses), values=frozenset(walk.values))


def without_link(
    annotations: Annotations, fu: FileUnits, links: Sequence[Link], part_of: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Annotations Python reads while the module loads that name another
    definition of the file and have no link beside them (module docstring).

    The definition is found by its name alone, as a mention is: a local of the
    same name would be listed too.
    """
    named: dict[str, list[str]] = {}
    for unit in fu.units:
        named.setdefault(unit.name, []).append(unit.id)
    linked = {(link.src_unit, link.dst_unit) for link in links}
    found: list[dict[str, Any]] = []
    for use in annotations.uses:
        if use.when != LOAD or use.name not in named:
            continue
        holders = [u for u in fu.units if u.start_line <= use.line <= u.end_line]
        if not holders:
            continue
        src = min(holders, key=lambda u: (u.end_line - u.start_line, u.id)).id
        for dst in named[use.name]:
            if dst != src and (src, dst) not in linked:
                found.append({"unit": src, "line": use.line, "name": use.name, "names_unit": dst,
                              "crosses": part_of[src] != part_of[dst]})
    found.sort(key=lambda f: (f["line"], f["name"], f["names_unit"]))
    return found
