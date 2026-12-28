# SPDX-License-Identifier: AGPL-3.0-or-later
"""Framework linker: controller → route methods containment.

Creates ``contains`` edges (tagged ``meta.framework_dispatch:
"controller_routes"``) from symbols tagged ``concept: controller``
(class groupings per framework YAML) to the route-handler method symbols
whose spans nest within the controller's span in the same file.

Scope of Coverage (Honest Enumeration)
--------------------------------------
The linker is effective for decorator-based controller families where the
*handler method itself* carries a ``concept: route`` tag AND the controller
class body encloses the method's span in the same source file. Explicitly:

- **Works**: NestJS (``@Controller`` + ``@Get``/``@Post``), Spring Boot
  (``@Controller``/``@RestController`` + ``@GetMapping``/``@PostMapping``),
  ASP.NET (``[ApiController]``/``[Controller]`` attribute on the class +
  ``[HttpGet]``/``[HttpPost]``), Micronaut (``@Controller`` +
  ``@Get``/``@Post``).
- **Does NOT work out of the box**: Rails, Laravel, Phoenix and CakePHP
  (route calls live in a routes or router file, e.g. ``config/routes.rb``,
  the handler method in the controller's file, and the handler method lacks
  ``concept: route``); Symfony (its YAML has no ``route`` pattern); Ktor
  (its YAML has no ``controller`` pattern); and Django class-based
  views whose methods are not decorated with ``@api_view`` (the YAML tags
  the class as controller but not the methods).  Cross-file
  controller-to-route association is a separate concern handled (or not)
  by ``route_handler.py``.

How It Works
------------
1. Find all symbols with ``meta.concepts`` containing ``{"concept":
   "controller"}``.
2. Find all symbols with ``{"concept": "route"}`` — the per-method route
   handlers that decorator-based framework patterns tag.
3. Group by file path (controllers in different files are independent).
4. For each route, pick the tightest (smallest) enclosing controller whose
   span fully contains the route's span. Only the innermost controller
   wins, avoiding redundant edges when a base class and derived class
   coexist in the same file.
5. Emit ``contains`` edges (``evidence_type="ast_call_direct"``,
   ``meta.framework_dispatch="controller_routes"``) with confidence 0.80.

Why This Design
---------------
The ``containment`` linker, which runs before this one, emits a generic
``contains`` edge by naming convention (``UsersController.index`` → class
``UsersController``) or by the tightest enclosing span. This linker states
the same relationship from the concept tags:

- Its edges carry ``meta.framework_dispatch="controller_routes"``,
  marking *that* the method is a route under the group. (The edge type is
  the shared ``contains``, per audit-findings 0017; the route-container
  distinction lives in ``meta``.)
- ``ir.deduplicate_edges`` keeps the first edge per (src, dst, type). Where
  ``containment`` already linked the pair, its edge survives without
  ``framework_dispatch``, so filtering the final map on that key does not
  list every route of a controller; the ``route`` concept on the ``dst``
  symbols does.
- The per-framework control dispatch semantics live in the YAML (which
  symbols are tagged as controller / route); the linker is framework-
  agnostic code that consumes those tags (see INV-nimuj).

Why the Innermost Controller Wins
---------------------------------
When base-class and derived-class controllers coexist in the same file
(rare but real in Phoenix / Laravel), both enclose the route span; only
the derived class is the true "route container" for taint / slice queries.
Picking the tightest span avoids emitting a redundant ancestor edge.

Limitations
-----------
- Only links within a single file. Cross-file inheritance-based route
  composition (e.g., Rails ``ApplicationController`` concerns mixed into
  subclasses) is not modeled here — that is a separate routing-inheritance
  concern (file follow-up if demanded).
- Test-file symbols are excluded to prevent spurious edges on fixture
  controllers.
- Bare-string concept shape (``meta.concepts = ["controller"]``) is
  deliberately *not* matched; see INV-tuzub and the shared
  ``_concept_utils.has_concept`` helper.

Subcategory: Framework (framework-specific dispatch — route-group
registration under per-framework controller conventions). The frameworks
that produce the target concept ``controller`` are listed in
docs/CONCEPTS.md (Phase 2 of WI-gudob / WI-gokop).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..ir import PASS_VERSION, AnalysisRun, Edge, make_pass_id
from ..paths import is_test_node
from ._concept_utils import has_concept
from .registry import LinkerContext, LinkerResult, register_linker, always_on_unreviewed

if TYPE_CHECKING:
    from ..ir import Span, Symbol

logger = logging.getLogger(__name__)

PASS_ID = make_pass_id("controller-routes-linker")


def _span_size(span: "Span") -> int:
    return span.end_line - span.start_line


@register_linker(
    "controller-routes-linker",
    priority=56,
    description="Link controller-concept symbols to their nested route methods",
    # CNF: scans symbols carrying the "controller" concept, populated by route-handler
    # patterns across Rails (ruby), Django (python), Spring (java), Express (js),
    # Phoenix (elixir), Laravel (php), Echo/Gin (go). At least one such analyzer
    # must run for this linker to have controllers to consume.
    depends_on=[["python", "javascript", "ruby", "java", "go", "elixir", "php"]],
    activation=always_on_unreviewed(),
)
def link_controller_routes(ctx: LinkerContext) -> LinkerResult:
    """Create ``contains`` edges from controllers to their route methods."""
    run = AnalysisRun.create(
        pass_id=PASS_ID,
        version=PASS_VERSION,
    )

    # (Symbol, Span) tuples: the entry filter establishes span presence, and
    # carrying the narrowed Span in the bucket lets the type system hold that
    # invariant across the collection boundary (mypy cannot re-derive it from
    # dict[str, list[Symbol]] downstream).
    controllers_by_file: dict[str, list[tuple[Symbol, Span]]] = {}
    routes_by_file: dict[str, list[tuple[Symbol, Span]]] = {}

    for sym in ctx.symbols:
        span = sym.span
        if span is None:
            continue
        if is_test_node(sym.path, sym.meta):
            continue
        if has_concept(sym, "controller"):
            controllers_by_file.setdefault(sym.path, []).append((sym, span))
        if has_concept(sym, "route"):
            routes_by_file.setdefault(sym.path, []).append((sym, span))

    edges: list[Edge] = []

    for path, controllers in controllers_by_file.items():
        routes = routes_by_file.get(path, [])
        if not routes:
            continue
        for route, route_span in routes:
            # Find innermost (tightest) controller whose span encloses
            # the route's span in the same file.
            enclosing = [
                (c, c_span)
                for c, c_span in controllers
                if c_span.encloses(route_span)
            ]
            if not enclosing:
                continue
            winner, winner_span = min(
                enclosing, key=lambda pair: _span_size(pair[1])
            )
            edge = Edge.create(
                src=winner.id,
                dst=route.id,
                edge_type="contains",
                line=winner_span.start_line,
                origin=PASS_ID,
                evidence_type="ast_call_direct",
                confidence=0.80,
                meta={"framework_dispatch": "controller_routes"},
                origin_run_id=run.execution_id,
                # derived-from endpoints: the endpoints' own concept tags and span nesting decide it
                derived_from=[winner.id, route.id],
            )
            edges.append(edge)



    if edges:
        logger.info(
            "controller-routes: %d edges across %d controllers",
            len(edges),
            sum(len(cs) for cs in controllers_by_file.values()),
        )

    return LinkerResult(symbols=[], edges=edges, run=run)
