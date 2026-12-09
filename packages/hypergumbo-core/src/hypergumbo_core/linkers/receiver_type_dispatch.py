# SPDX-License-Identifier: AGPL-3.0-or-later
"""Infrastructure linker: resolve extension-method and UFCS calls via a receiver-type index.

It resolves non-hierarchy ``x.foo()`` calls through a receiver-type-keyed
candidate index (extension methods plus UFCS free functions).

Why this exists (INV-vigaf)
---------------------------
Some languages let ``x.foo()`` resolve to a callable that is **not** a method
on ``x``'s type hierarchy:

* **extension methods / functions** — Kotlin ``fun T.foo()``, C# ``static
  foo(this T)``, Swift/Scala-3/Dart ``extension`` blocks, Obj-C categories,
  F#/Haxe/Pascal type-extensions. ``foo`` is declared *outside* ``T`` but
  invocable on a ``T`` receiver.
* **UFCS** (Uniform Function Call Syntax) — D/Nim ``x.foo()`` is sugar for the
  free function ``foo(x)``, matched by ``foo``'s first-parameter type.

Both are the **same search**: build an index keyed by the declared
receiver/first-parameter type name, then look up by the call's inferred
``receiver_type_hint`` and match the callee short name. Only the *analyzer-side
detection* (which meta key populates the index) differs; the edge is a
``calls`` edge on the ``ast_call`` pathway whose resolution mark is
``receiver_type`` (ADR-0023 forbids an ``extension``/``ufcs`` edge_type, and
the extension or UFCS form is read off the target's ``meta`` key).

This is DISTINCT from ``inherited_calls.py`` (the hierarchy-walk family): that
linker walks the receiver type's ancestor chain to find an *inherited method*;
this linker searches a flat receiver-type→callable index for a target that is
not in the hierarchy at all. They share the analyzer→linker contract but not the
search, so they are sibling Infrastructure linkers rather than one module.

The analyzer/linker contract (INV-nilud analogue)
-------------------------------------------------
Analyzers do NOT resolve these calls themselves. They:

1. stamp the callable **definition** symbol's ``meta`` with a receiver-type key
   — ``extension_receiver`` (extension methods) or ``ufcs_receiver_type`` (UFCS
   free functions) — naming the type the callable attaches to; and
2. emit the call site as an unresolved ``calls`` edge carrying
   ``receiver_type_hint`` (via ``make_unresolved_edge``).

Current producers: Kotlin and C# stamp ``extension_receiver`` and D stamps
``ufcs_receiver_type``. The other languages listed above are not yet
stamped by their analyzers, so this linker resolves nothing for them.

Both sides are matched on the type's NAME, with the type arguments the source
wrote removed (``type_visibility.without_type_arguments``): ``fun
List<Int>.foo()`` is invocable on any ``List`` receiver, and no generic
type-checking is done.

Of several overloads of one extension on one receiver type, the ones that
take the call's argument count with the least help, and of those the ones
the arguments the stub states leave (``overload_arity.best_by_arguments``,
the receiver not among the arguments), are the candidates.

What the match does not do, measured on the C# adapter of ADR-0064 (Dapper,
Polly, Serilog): two overloads of one extension on one receiver type that
the call's facts do not tell apart count as two candidates and withhold the
bind (16 of 53 extension calls, before arguments were stated); a receiver
that is a method type parameter (``this TBuilder builder``) is matched by the
parameter's name; a nullable receiver (``T?``) is indexed under that spelling
and no hint matches it; the receiver's ancestors are not walked (an extension
on an interface is not reached from an implementing class); and the
extension's namespace is not checked against the caller's imports.

This linker owns the receiver-type-keyed search. Resolution is gated to the
call site's own ``src_lang`` (INV-milud: never cross-resolve across languages),
and an ambiguous hint (two distinct same-type/same-name candidates) withholds
rather than misbinds (the INV-fahub spirit), reporting the candidates it
withheld among (``LinkerResult.refused``: the registry states them on the
stub as ``candidates``; ADR-0064 ruling 4).
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from .. import resolved_by
from ..ir import PASS_VERSION, AnalysisRun, Edge, Symbol, make_pass_id
from ..arguments import stated as stated_arguments
from ..overload_arity import (
    best_by_arguments, best_by_arity, by_type_arguments, written_type_arguments,
)
from ..type_visibility import without_type_arguments
from .method_call_recovery import parse_unresolved_name, short_name
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerResult,
    register_linker,
)

if TYPE_CHECKING:
    from .inherited_calls import ArgumentTypes

PASS_ID = make_pass_id("receiver-type-dispatch-linker")

#: The ``meta`` keys by which a callable says it is called ON A RECEIVER of a
#: type it names, although it is declared outside that type: an extension
#: member, a UFCS free function. A bind through either is a bind on an
#: established receiver type, and takes that mark's confidence.
RECEIVER_META_KEYS: tuple[str, ...] = ("extension_receiver", "ufcs_receiver_type")


def _build_receiver_type_index(
    symbols: list[Symbol],
) -> dict[tuple[str, str, str], list[str]]:
    """Index callable definitions by (language, base receiver type, short name).

    Value is a list of callable symbol ids — a list so the resolver can
    detect an ambiguous (multiple distinct target) hint.
    """
    index: dict[tuple[str, str, str], list[str]] = {}
    for sym in symbols:
        meta = sym.meta or {}
        for meta_key in RECEIVER_META_KEYS:
            receiver_type = meta.get(meta_key)
            if not receiver_type:
                continue
            key = (sym.language, without_type_arguments(receiver_type), short_name(sym.name))
            index.setdefault(key, []).append(sym.id)
    return index


@register_linker(
    "receiver-type-dispatch-linker",
    priority=19,  # Just after inherited-calls (18): resolve the non-hierarchy
    # receiver calls the ancestor-walk linker leaves unresolved.
    description=(
        "Resolves unresolved calls carrying receiver_type_hint to an extension "
        "method or UFCS free function whose declared receiver/first-parameter "
        "type matches, via a receiver-type-keyed index (INV-vigaf)."
    ),
    activation=LinkerActivation(always=True),
)
def link_receiver_type_dispatch(ctx: LinkerContext) -> LinkerResult:
    """See module docstring for the algorithm."""
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    index = _build_receiver_type_index(ctx.symbols)
    symbol_by_id: dict[str, Symbol] = {s.id: s for s in ctx.symbols}
    existing_call_pairs: set[tuple[str, str]] = {
        (e.src, e.dst)
        for e in ctx.edges
        if e.edge_type == "calls" and e.is_resolved
    }

    # The world stated arguments are judged in, built at the first stub
    # that states any (``inherited_calls.ArgumentTypes``).
    argument_types: ArgumentTypes | None = None
    new_edges: list[Edge] = []
    refused: list[tuple[str, list[str]]] = []
    for edge in ctx.edges:
        if edge.edge_type != "calls" or edge.is_resolved:
            continue
        receiver_type_hint = (edge.meta or {}).get("receiver_type_hint")
        if not receiver_type_hint:
            continue
        src_sym = symbol_by_id.get(edge.src)
        if src_sym is None or src_sym.language is None:
            continue
        src_lang = src_sym.language
        callee_short = parse_unresolved_name(edge.dst)
        if not callee_short:
            continue

        candidates = index.get(
            (src_lang, without_type_arguments(receiver_type_hint), callee_short),
        )
        if not candidates:
            continue
        # Overloads of one extension: only the ones that take the arguments
        # the call writes with the least help are candidates
        # (``overload_arity.best_by_arity``; the receiver is not among the
        # arguments). Without the fact every one stays.
        argument_count = (edge.meta or {}).get("argument_count")
        if isinstance(argument_count, int):
            admitted = {s.id for s in best_by_arity(
                [symbol_by_id[sym_id] for sym_id in candidates],
                argument_count, on_receiver=True,
            )}
            candidates = [c for c in candidates if c in admitted]
            if not candidates:
                continue
        # Of several still, the ones of the type arguments the call writes
        # (``overload_arity.by_type_arguments``), then the ones its stated
        # arguments leave (``overload_arity.best_by_arguments``; the
        # receiver is not among the arguments).
        if len(set(candidates)) > 1:
            of_arity = {s.id for s in by_type_arguments(
                [symbol_by_id[sym_id] for sym_id in dict.fromkeys(candidates)],
                written_type_arguments(edge.meta),
            )}
            candidates = [c for c in candidates if c in of_arity]
        arguments = stated_arguments(edge.meta)
        if arguments is not None and len(set(candidates)) > 1:
            if argument_types is None:
                from .inherited_calls import ArgumentTypes

                argument_types = ArgumentTypes.of(ctx)
            left = {s.id for s in best_by_arguments(
                [symbol_by_id[sym_id] for sym_id in dict.fromkeys(candidates)],
                arguments, argument_types.judge_for(src_sym, on_receiver=True),
            )}
            candidates = [c for c in candidates if c in left]
        # Ambiguity gate: two distinct targets for the same (lang, type, name)
        # → withhold rather than misbind (INV-fahub), and say among what.
        if len(set(candidates)) > 1:
            refused.append((edge.id, list(dict.fromkeys(candidates))))
            continue
        target_id = candidates[0]
        if (edge.src, target_id) in existing_call_pairs:
            continue

        resolved = Edge.create(
            src=edge.src, dst=target_id, edge_type="calls",
            line=edge.line,
            origin=PASS_ID, origin_run_id=run.execution_id,
            evidence_type="ast_call",
            is_resolved=True,
            derived_from=[edge.src, target_id, edge.id],
            resolved_by=resolved_by.RECEIVER_TYPE,
        )
        new_edges.append(resolved)
        existing_call_pairs.add((edge.src, target_id))

    run.duration_ms = int((time.time() - start_time) * 1000)
    return LinkerResult(symbols=[], edges=new_edges, run=run, refused=refused)
