# SPDX-License-Identifier: AGPL-3.0-or-later
"""How a change to one function reaches other code, and which test code is a test.

Two questions about one function: which tests reach it, and what it can reach.
Both are walks over the same links, and both need to know a test from the code
that serves tests. This module holds the rules those walks share;
``commands.impact_model``, behind ``hypergumbo impact``, turns the walks into
an answer.

THE LINKS (:func:`change_steps`). A link runs from the code that uses
something to the thing it uses. The kinds are the ones ``dead-code-maybe``
walks (:data:`REACHABILITY_EDGE_TYPES`: a call, a construction, a dispatch, a
wrap) and a gRPC method's implementation, plus two that hold a function
without calling it: a ``references`` or ``decorated_by`` edge onto a callable.
Imports, inheritance and containment are not links: importing a function does
not run it. Nor is a ``references`` or ``dispatches_to`` edge that leaves a file
or a type: ``module.exports = { add }`` lists ``add`` and does not run it. A
backend that reports each occurrence of a function as a call (scip-python) is
not believed where the analyzer read that line as holding the function.

A construction is one link straight to the initializer it runs, at the line
that writes it, because the map draws it onto the type and a type leads
nowhere (``construction``). Where the site does not say which of several
initializers runs, each is offered and each says how many there were
(``Step.one_of``). A Python, Ruby, PHP, JavaScript or TypeScript class with no
initializer of its own runs an ancestor's: the nearest one up each resolved
``extends`` branch. In those languages an initializer is overridden like any
method, so the map may hold a dispatch from a class's to a subclass's; it is
no link, since a construction names its class. In Java, C#, C++, Kotlin and
Swift the constructor a subclass leaves unwritten runs its parent's too; no link
is drawn here for that.

In the languages of ``_BODY_RUNS_AT_CONSTRUCTION`` the body of a type (a field's
value, Kotlin's ``init``) runs when an object is made: a walk goes on through
the type, and its constructor has a step to it (:data:`RUNS_BODY`). Elsewhere a
type, like a file, runs when it is loaded, and a walk ends there.

DECLARED OR INFERRED (``Step.declared``). A link is declared when a rule of
the language, or a compiler-grade backend, ties the call to that declaration
(:data:`MARK_TIES_CALL` over ``Edge.resolved_by``), at one call site or more.
A link made by looking a name up, by a type's dispatch, by a held function, or
among several initializers is inferred. An unresolved call is no link at all;
:func:`open_constructions` says which initializers an unresolved construction
may run, as ``dead_code_evidence.unresolved_call_edges`` does for a call.

THE ROLES (:func:`roles_of_test_code`). ``reach_by_tests.is_test_symbol`` says which
callables are test code. Of those, a test runner starts the TESTS; the
SET-UP code (fixtures, ``setUp``, ``beforeEach``) runs around them; the rest
are HELPERS that tests call. A framework mark decides where there is one, then
the name a framework reserves. What is left is a helper where other test code
calls it. Else it is taken for a test in a language family where marks are the
exception (C++), and is UNMARKED where they are the rule: a test whose mark is
not known and a helper nothing calls look the same. In JavaScript the callback
handed to ``it`` is the test, so where the survey holds one, a function with a
name of its own (a mock's method) is UNMARKED too.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, NamedTuple

from . import resolved_by
from .axis_meta_keys import call_family_edge_types
from .construction import construction_calls
from .dead_code_structure import call_family
from .edge_types import is_grpc_rpc_implementation
from .member_names import member_short_name
from .reach_by_tests import framework_test_marks, is_test_symbol
from .symbol_kinds import container_kind_names, is_initializer, type_like_kind_names

Node = Mapping[str, Any]
Edge = Mapping[str, Any]

# The edge types that make their target reachable: what ``dead-code-maybe``'s
# walk and ``change_steps`` follow. One object, imported by each reader, so no
# second copy of the literal can disagree with it.
#
# calls:          direct function/method calls (also covers FFI/IPC/RPC
#                 bridges via meta['bridge_kind']/['protocol'])
# dispatches_to:  interface/abstract method → concrete implementation
#                 (also covers HTTP routes via meta['dispatch_kind']='route')
# wraps:          middleware wrapper → inner handler
# instantiates:   object creation. Constructing an object makes its
#                 constructor reachable: without it a walk from ``main`` over
#                 ``main -[instantiates]-> init -[calls]-> polish`` reaches
#                 neither ``init`` nor ``polish``.
#
# The call family is read from the registry, not restated, so this set agrees
# with taint's and verify-claims'. The two others are added to it: they make a
# target reachable and are not call constructs.
REACHABILITY_EDGE_TYPES: Final[frozenset[str]] = call_family_edge_types() | frozenset(
    {"dispatches_to", "wraps"}
)

#: The kinds that run when called: what a test can reach and a change can hit.
CALLABLE_KINDS: Final[frozenset[str]] = frozenset({"function", "method", "constructor"})

#: Every value of ``Edge.resolved_by``, placed by one question: does it tie
#: the call to that declaration, by a rule of the language or a compiler-grade
#: backend? The others say where a name was looked up. This is not
#: ``receiver_blind_magnets.MARK_IDENTIFIES_TARGET``, which asks whether the
#: type that owns the target is known: an import ties a call to a function and
#: says nothing of a receiver. A mapping, so a value nobody placed fails a
#: test instead of reading as inferred.
MARK_TIES_CALL: Final[dict[str, bool]] = {
    resolved_by.RECEIVER_TYPE: True,
    resolved_by.OWN_TYPE: True,
    resolved_by.QUALIFIED: True,
    resolved_by.IMPORT: True,
    resolved_by.LEXICAL_SCOPE: True,
    resolved_by.SAME_MODULE: True,
    resolved_by.SEMANTIC_BACKEND: True,
    resolved_by.SAME_FILE: False,
    resolved_by.NAME: False,
    resolved_by.CLASS_HINT: False,
    resolved_by.KEY_MATCH: False,
}

#: Languages in which a class with no initializer of its own is constructed by
#: the one it inherits, called with the arguments of the construction.
_INHERITED_INITIALIZER_LANGUAGES: Final[frozenset[str]] = frozenset({
    "python", "ruby", "php", "javascript", "typescript",
})

#: Languages in which the body of a type runs each time an object is made.
_BODY_RUNS_AT_CONSTRUCTION: Final[frozenset[str]] = frozenset({
    "java", "kotlin", "csharp", "swift", "scala", "groovy", "dart", "cpp",
    "typescript", "javascript",
})

#: ``Step.relation`` from a constructor to its type. The others are edge types.
RUNS_BODY: Final = "runs_body"

TEST: Final = "test"
SETUP: Final = "setup"
HELPER: Final = "helper"
UNMARKED: Final = "unmarked"

#: The framework marks that do not say "this is one test".
_ROLE_OF_MARK: Final[dict[str, str]] = {
    "test_fixture": SETUP, "test_lifecycle": SETUP, "test_suite": HELPER,
}

#: The name of a callback the JavaScript analyzer names after the call it is
#: handed to, where that call declares one test.
_TEST_CALLBACK: Final = re.compile(r"_cb_(?:it|test|specify)")

#: The names test frameworks reserve for code run around tests: xUnit's
#: ``setUp`` family, ``beforeEach`` and its like, pytest's hooks.
_SETUP_NAME: Final = re.compile(
    r"(?:async)?(?i:set_?up|tear_?down).*"
    r"|(?:_cb_)?(?:before|after)(?:Each|All)|_cb_(?:before|after)|pytest_\w+"
)


@dataclass(frozen=True)
class Step:
    """One link: ``src`` uses ``dst``, at ``line`` of ``src``'s file."""

    src: str
    dst: str
    line: int | None
    relation: str
    declared: bool
    resolved_by: tuple[str, ...]
    edge_id: str | None
    one_of: int | None = None


#: Where a walk can go from each node: ``(the node a step leads to, the step)``.
Adjacent = Mapping[str, Sequence[tuple[str, Step]]]


class Walk(NamedTuple):
    """What :func:`nearest` found: per node reached, how many steps away it is,
    the step it was reached by (none for a start) and how many steps of that
    route are inferred."""

    depth: dict[str, int]
    via: dict[str, Step]
    inferred: dict[str, int]


def _marks(edge: Edge) -> tuple[str, ...]:
    """What chose the edge's target, one value per distinct kind of call site."""
    meta = edge.get("meta") or {}
    values = meta.get(resolved_by.RESOLVED_BY_VALUES_KEY) or [meta.get(resolved_by.RESOLVED_BY_KEY)]
    return tuple(sorted(value for value in values if value))


def runs_when_constructed(node: Node) -> bool:
    """Whether ``node`` is a type whose body runs when an object is made."""
    return (
        node.get("language") in _BODY_RUNS_AT_CONSTRUCTION
        and node["kind"] in type_like_kind_names()
    )


def change_steps(nodes: Sequence[Node], edges: Sequence[Edge]) -> list[Step]:
    """Every link of the map (module docstring), one per pair of nodes: a
    declared one before an inferred one, then the first by line and edge id."""
    by_id = {node["id"]: node for node in nodes}
    containers = container_kind_names()
    family = call_family_edge_types()
    best: dict[tuple[str, str], Step] = {}

    def offer(
        edge: Edge, dst: str, line: int | None, *,
        chosen: bool = True, one_of: int | None = None,
    ) -> None:
        src, marks = edge["src"], _marks(edge)
        if src == dst or src not in by_id or dst not in by_id:
            return
        tied = chosen and edge["type"] in family and any(
            MARK_TIES_CALL.get(mark, False) for mark in marks
        )
        step = Step(src, dst, line, edge["type"], tied, marks, edge.get("id"), one_of)
        held = best.get((src, dst))
        if held is None or _step_order(step) < _step_order(held):
            best[src, dst] = step

    def between_initializers(edge: Edge) -> bool:
        return all(
            (node := by_id.get(edge[end])) is not None
            and node.get("language") in _INHERITED_INITIALIZER_LANGUAGES
            and is_initializer(node["kind"], node["name"], node["language"])
            for end in ("src", "dst")
        )

    resolved = [edge for edge in edges if edge.get("is_resolved") is not False]
    holds = {
        (edge["src"], edge["dst"], edge.get("line")) for edge in resolved
        if edge["type"] in ("references", "decorated_by")
    }
    for edge in resolved:
        relation = edge["type"]
        if relation == "dispatches_to" and (
            by_id.get(edge["src"], {}).get("kind") in containers or between_initializers(edge)
        ):
            continue
        meta = edge.get("meta") or {}
        if relation == "calls" and meta.get("evidence_type") == "scip_occurrence_ref":
            for line in meta.get("call_lines") or [edge.get("line")]:
                if (edge["src"], edge["dst"], line) not in holds:
                    offer(edge, edge["dst"], line)
            continue
        if relation in REACHABILITY_EDGE_TYPES or is_grpc_rpc_implementation(
            relation, edge.get("meta"),
        ):
            offer(edge, edge["dst"], edge.get("line"))
        elif relation in ("references", "decorated_by"):
            holder, held = by_id.get(edge["src"], {}), by_id.get(edge["dst"], {})
            if held.get("kind") in CALLABLE_KINDS and not (
                relation == "references" and holder.get("kind") in containers
            ):
                offer(edge, edge["dst"], edge.get("line"))

    declared_by_type, inherited = _initializers(by_id, resolved)
    runs = set(construction_calls(nodes, list(edges)))
    for edge in resolved:
        if edge["type"] != "instantiates":
            continue
        own = declared_by_type.get(edge["dst"], [])
        for line in (edge.get("meta") or {}).get("call_lines") or [edge.get("line")]:
            taken = [i for i in own if (edge["src"], i, line) in runs]
            several = len(taken) if len(taken) > 1 else None
            for initializer in taken:
                offer(edge, initializer, line, chosen=several is None, one_of=several)
        if not own:
            above = inherited(edge["dst"])
            for initializer in above:
                offer(
                    edge, initializer, edge.get("line"), chosen=False,
                    one_of=len(above) if len(above) > 1 else None,
                )
    bodies = {src for src, _dst in best if runs_when_constructed(by_id[src])}
    for made in bodies & declared_by_type.keys():
        for initializer in declared_by_type[made]:
            best[initializer, made] = Step(initializer, made, None, RUNS_BODY, True, (), None)
    return list(best.values())


def open_constructions(
    nodes: Sequence[Node], edges: Sequence[Edge],
) -> Iterator[tuple[Edge, str]]:
    """``(edge, id)`` for each construction tied to no type (``httpx.Client()``,
    where the package offers a class of one of its modules) and each initializer
    it may run: those of the types of that name in its language family, or the
    type itself where it runs none."""
    by_id = {node["id"]: node for node in nodes}
    kinds = type_like_kind_names()
    types: dict[tuple[str, str], list[str]] = {}
    for node in nodes:
        if node["kind"] in kinds and not node.get("protocol_origin"):
            key = call_family(node.get("language")), member_short_name(node["name"])
            types.setdefault(key, []).append(node["id"])
    declared, inherited = _initializers(
        by_id, (edge for edge in edges if edge.get("is_resolved") is not False),
    )
    for edge in edges:
        if edge["type"] != "instantiates" or edge.get("is_resolved") is not False:
            continue
        meta = edge.get("meta") or {}
        family = call_family(
            meta.get("evidence_lang") or by_id.get(edge["src"], {}).get("language"))
        for made in types.get((family, member_short_name(meta.get("callee_name") or "")), ()):
            for i in declared.get(made) or inherited(made) or [made]:
                yield edge, i


def _step_order(step: Step) -> tuple[bool, int, str]:
    return (not step.declared, step.line or 0, step.edge_id or "")


def _initializers(
    by_id: Mapping[str, Node], edges: Iterable[Edge],
) -> tuple[dict[str, list[str]], Callable[[str], list[str]]]:
    """The initializers each type declares, and a function from a type that
    declares none to the ones it inherits: the nearest up each ``extends``
    branch, in the languages that inherit them."""
    declared: dict[str, list[str]] = {}
    bases: dict[str, list[str]] = {}
    for edge in edges:
        src, dst = by_id.get(edge["src"]), by_id.get(edge["dst"])
        if src is None or dst is None:
            continue
        language = dst.get("language") or ""
        if edge["type"] == "contains" and is_initializer(dst["kind"], dst["name"], language):
            declared.setdefault(src["id"], []).append(dst["id"])
        elif edge["type"] == "extends" and language in _INHERITED_INITIALIZER_LANGUAGES:
            bases.setdefault(src["id"], []).append(dst["id"])

    def inherited(type_id: str) -> list[str]:
        found: set[str] = set()
        seen, pending = {type_id}, list(bases.get(type_id, ()))
        while pending:
            base = pending.pop()
            if base in seen:
                continue
            seen.add(base)
            if base in declared:
                found.update(declared[base])
            else:
                pending.extend(bases.get(base, ()))
        return sorted(found)

    return declared, inherited


def _named_role(node: Node) -> str | None:
    """The role a framework mark gives the callable, else its reserved name."""
    marks, name = framework_test_marks(node), member_short_name(node["name"])
    if name == "TestMain" and node.get("language") == "go":
        return SETUP
    if marks:
        roles = {_ROLE_OF_MARK.get(mark, TEST) for mark in marks}
        return next(role for role in (SETUP, TEST, HELPER) if role in roles)
    if _TEST_CALLBACK.fullmatch(name):
        return TEST
    return SETUP if _SETUP_NAME.fullmatch(name) else None


def roles_of_test_code(nodes: Iterable[Node], edges: Iterable[Edge]) -> dict[str, str]:
    """The role of every callable of the test code (module docstring). A
    linker's stand-in (``protocol_origin``) has none.

    A callable with neither mark nor reserved name is a helper when it holds
    test code (a ``describe`` callback), a named test or set-up holds it, or
    test code calls it. Any other is ``UNMARKED`` in a language family where the
    marked tests are at least half of the tests and unmarked callables, or, when
    it has a name, where a callback is a test."""
    tests = {
        node["id"]: node for node in nodes
        if node.get("kind") in CALLABLE_KINDS and not node.get("protocol_origin")
        and is_test_symbol(node)
    }
    roles = {i: role for i, node in tests.items() if (role := _named_role(node))}

    marked: Counter[str] = Counter()
    called_back: set[str] = set()
    unmarked: Counter[str] = Counter()
    for i, node in tests.items():
        family = call_family(node.get("language"))
        if i not in roles:
            unmarked[family] += 1
        elif _TEST_CALLBACK.fullmatch(member_short_name(node["name"])):
            called_back.add(family)
        elif roles[i] == TEST:
            marked[family] += 1

    helped: set[str] = set()
    call_types = call_family_edge_types()
    for edge in edges:
        src, dst = edge["src"], edge["dst"]
        if src not in tests or dst not in tests or src == dst:
            continue
        if edge["type"] in call_types:
            helped.add(dst)
        elif edge["type"] == "references":
            helped.add(src)
            if src in roles:
                helped.add(dst)

    for i, node in tests.items():
        if i not in roles:
            family = call_family(node.get("language"))
            named = not member_short_name(node["name"]).startswith("_cb_")
            by_mark = 0 < marked[family] >= unmarked[family] or (named and family in called_back)
            roles[i] = HELPER if i in helped else UNMARKED if by_mark else TEST
    return roles


def place(node: Node) -> tuple[str, int, str]:
    """Where a node is, for an order that does not depend on the map's."""
    return node.get("path") or "", (node.get("span") or {}).get("start_line") or 0, node["id"]


def nearest(
    start: Iterable[str], adjacent: Adjacent, by_id: Mapping[str, Node], *,
    stop: Callable[[str], bool], skip: Collection[str] = (), within: int | None = None,
) -> Walk:
    """Breadth first from ``start``. A node ``stop`` accepts is reached and not
    walked on from, unless it is a start; one in ``skip`` is never reached; no
    node is farther than ``within`` steps. Of its shortest routes a node keeps
    the one with fewest inferred steps, then the one through the first place."""
    depth = dict.fromkeys(start, 0)
    inferred = dict.fromkeys(depth, 0)
    via: dict[str, Step] = {}
    level, distance = list(depth), 0
    while level and (within is None or distance < within):
        distance += 1
        best: dict[str, tuple[tuple[int, tuple[str, int, str]], Step]] = {}
        for near in level:
            if depth[near] and stop(near):
                continue
            for far, step in adjacent.get(near, ()):
                if far in depth or far in skip:
                    continue
                key = (inferred[near] + (not step.declared), place(by_id[near]))
                if far not in best or key < best[far][0]:
                    best[far] = key, step
        for far, (key, step) in best.items():
            depth[far], inferred[far], via[far] = distance, key[0], step
        level = list(best)
    return Walk(depth, via, inferred)
