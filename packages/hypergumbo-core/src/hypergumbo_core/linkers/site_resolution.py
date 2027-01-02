# SPDX-License-Identifier: AGPL-3.0-or-later
"""Infrastructure linker: a call stub answered by a semantic index at its callee token.

Why this exists
---------------
A semantic backend (scip-typescript, the TypeScript compiler's index) knows
the target of calls the syntax arm cannot type: a receiver typed by a call
result, ``await``, a generic or a callback parameter. Its own edges are
sourced at the innermost declaration ITS index models, and that index gives
no symbol to an anonymous callback, an object-literal method or top-level
code, so its account of such a call names a coarser caller than the syntax
arm's, or none (WI-figag, the design review's route C). The syntax arm has the
right caller and no target; the index has the target. Both producers stamp
the position of the callee's NAME token on the call (``meta["callee_token"]``,
line and UTF-8 byte column), and this pass joins them there: the stub keeps
its caller, the index supplies the target.

The rule
--------
For each unresolved ``calls`` stub that states the token of every call site
it stands for, the backend's site table (``LinkerContext.site_references``,
handed over by the backend's analyzer) is read at each token, in the caller's
file. A site is answered when EXACTLY ONE occurrence is recorded at its token
and it references a declaration the backend minted a record for, and that
record is a callable node of the graph (a function, a method or a
constructor). Every occurrence counts: a reference to the language's
library, a local, a parameter, a second declaration (a method of a union
type's two members) all count, so ``side.run()`` on a ``Left | Right``
resolves nothing, and neither does a call of a library method (what the
table says such a token names, a ``LibraryTarget``, is the merge pass's to
read: it names a module, and no node). A position
that holds no occurrence is not answered: there is no line-only or name
match. A stub is resolved only when every one of its sites is answered;
then each distinct target gets one edge, ``src`` the stub's (the syntax
arm's attribution of the call, defects included: a decorator's call is the
file's), ``derived_from=[stub]``, ``resolved_by=semantic_backend``. Where
the caller already reaches the target by a resolved edge no second edge is
made and the stub is stated consumed (``LinkerResult.consumed``).

The record is found by what the backend stamped on it: ``meta["scip_symbol"]``
and its file, which the merge pass keeps on a merged node. A pair that names
no node, or several, answers nothing.

The edge's line is the stub's when the stub stands for one call; for a stub
that stands for several, each edge takes its own site's token line, since
which ``call_lines`` entry belongs to which token is not recorded.

What it does not do
-------------------
It reads no stub of a language whose analyzer stamps no token, and nothing
when no backend handed over a table (the backend is off, or did not run):
the run says why through its ``depends_on``. It does not move the backend's
own coarse edges. It never chooses among several references.

Supersession
------------
The pass holds the ADR-0057 §14.1 grant: finalize demotes the stub each edge
names in ``derived_from``, and each stub the pass states consumed, beside
the resolved edge. Granted on measurement (``docs/audits/0032``): on
hocuspocus and nest 200 of 200 edges read against the source are right and
every callee token but one spells its target's name (the other an aliased
import, also right). A share of the targets are bodiless declarations (an
interface or abstract member), the one the receiver's declared type has;
the stub is ranked below that declaration, not below an implementer's body.

Order
-----
Priority 17: before the call resolvers that read the syntax arm's stubs
(inherited calls 18, receiver-type dispatch 19, JS module imports 20,
method-call recovery 35, the single-holder name 36). Method-call recovery
and the single-holder name skip a stub a resolved edge names in
``derived_from``, so a call the index answered is not bound by a name. The
others may still answer the same stub: to the same target, they find the
pair held and state the stub consumed; to another target, both edges stand,
each with its own ``origin``.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Iterable, Optional

from .. import resolved_by
from ..ir import PASS_VERSION, AnalysisRun, Edge, Symbol, callee_tokens, make_pass_id
from ..type_backends import TYPE_BACKENDS
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerResult,
    register_linker,
    stated_as_consumed,
)

if TYPE_CHECKING:
    from ..scip.sites import SiteEntry, SiteTable

PASS_ID = make_pass_id("site-resolution-linker")

#: The node kinds a call's target can be.
_CALLABLE_KINDS = frozenset({"function", "method", "constructor"})

#: The backend's own grade for a reference it recorded (``scip.calls``).
_CONFIDENCE = 0.85

_EVIDENCE_TYPE = "scip_occurrence_ref"

Token = tuple[int, int]


def site_tokens(edge: Edge) -> Optional[list[Token]]:
    """The callee token of every call site ``edge`` stands for, or ``None``
    when one of them states none (``ir.callee_tokens``, the one reader)."""
    return callee_tokens(edge)


def _node_index(symbols: Iterable[Symbol]) -> dict[tuple[str, str], list[Symbol]]:
    """(file, SCIP moniker) -> the nodes that carry it."""
    index: dict[tuple[str, str], list[Symbol]] = {}
    for symbol in symbols:
        moniker = (symbol.meta or {}).get("scip_symbol")
        if isinstance(moniker, str):
            index.setdefault((symbol.path, moniker), []).append(symbol)
    return index


def _answer(
    refs: Optional[tuple[SiteEntry, ...]],
    nodes: dict[tuple[str, str], list[Symbol]],
) -> Optional[Symbol]:
    """The one callable node the occurrences at a token reference, or ``None``."""
    if refs is None or len(refs) != 1:
        return None
    # Read by its fields, not its class: the table's module needs the
    # protobuf runtime, which this one must import without.
    path, moniker = getattr(refs[0], "path", None), getattr(refs[0], "moniker", None)
    if path is None or moniker is None:
        return None
    found = nodes.get((path, moniker), [])
    if len(found) != 1 or found[0].kind not in _CALLABLE_KINDS:
        return None
    return found[0]


def resolve_at_sites(
    edges: Iterable[Edge], symbols: list[Symbol], table: SiteTable, run: AnalysisRun,
) -> LinkerResult:
    """The edges and consumption statements of the rule (module docstring)."""
    by_id = {symbol.id: symbol for symbol in symbols}
    nodes = _node_index(symbols)
    edges = list(edges)
    held = {
        (edge.src, edge.dst) for edge in edges
        if edge.edge_type == "calls" and edge.is_resolved
    }
    new_edges: list[Edge] = []
    consumed: list[tuple[str, str]] = []
    for stub in edges:
        if stub.edge_type != "calls" or stub.is_resolved or stated_as_consumed(stub):
            continue
        tokens = site_tokens(stub)
        caller = by_id.get(stub.src)
        sites = table.get(caller.path) if caller is not None else None
        if tokens is None or sites is None:
            continue
        answers = [(token, _answer(sites.get(token), nodes)) for token in tokens]
        if any(target is None for _, target in answers):
            continue
        made: set[str] = set()
        for token, target in answers:
            assert target is not None
            if target.id in made:
                continue
            made.add(target.id)
            if (stub.src, target.id) in held:
                consumed.append((stub.id, target.id))
                continue
            held.add((stub.src, target.id))
            new_edges.append(Edge.create(
                src=stub.src, dst=target.id, edge_type="calls",
                line=stub.line if len(tokens) == 1 else token[0],
                confidence=_CONFIDENCE, origin=PASS_ID, origin_run_id=run.execution_id,
                evidence_type=_EVIDENCE_TYPE, is_resolved=True,
                derived_from=[stub.id], resolved_by=resolved_by.SEMANTIC_BACKEND,
                meta={"callee_token": list(token)},
            ))
    return LinkerResult(symbols=[], edges=new_edges, run=run, consumed=consumed)


@register_linker(
    "site-resolution-linker",
    priority=17,
    description=(
        "Binds a call the syntax arm left unresolved to the one callable "
        "declaration a semantic backend's index references at the call's "
        "callee-name token, keeping the syntax arm's caller (WI-figag)."
    ),
    activation=LinkerActivation(always=True),
    # The stubs are a syntax arm's that states callee tokens; the table is a
    # backend's that hands one over (scip-typescript, rust-analyzer). CNF
    # cannot pair each arm with its own backend, so a repository with one
    # language's arm and the other's backend reads as satisfied.
    depends_on=[["javascript", "rust"], [one.name for one in TYPE_BACKENDS if one.gives_sites]],
    # ADR-0057 §14.1, granted on audited evidence (docs/audits/0032): 200 of
    # 200 read correct on two repositories, every token naming its target.
    supersedes_consumed_stub=True,
)
def link_site_resolution(ctx: LinkerContext) -> LinkerResult:
    """See the module docstring for the rule."""
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)
    if not ctx.site_references:
        return LinkerResult(symbols=[], edges=[], run=run)
    result = resolve_at_sites(ctx.edges, ctx.symbols, ctx.site_references, run)
    run.duration_ms = int((time.time() - start_time) * 1000)
    return result
