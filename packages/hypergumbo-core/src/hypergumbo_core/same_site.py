# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which of a stub's call lines a second producer's edge answers (ADR-0057 §14).

THE QUESTION. A syntax producer that cannot name a call's target emits an
unresolved edge to a placeholder (a stub), one per callee name per caller,
standing for every line the caller makes that call on. When a type backend
runs beside it, the backend's edge may name the target of the same call.
"The same call" is decided here, in one place, by all of:

* the same caller (``src``) and the same ``edge_type``;
* a call line of the stub that is also a call line of the answering edge,
  or whose callee token, where the stub states one, is on a call line of the
  answering edge (``ir.call_meeting_lines``: a call's expression starts on
  the first line of a chain, a backend's edge is at the callee's name);
* the same callee name, compared under the name key the language's anchored
  producers declare (one line often holds several calls: ``a.b(c.d())``);
* the answering edge ends at a symbol in the repository;
* the answering edge carries an ANCHORED PRODUCER of the language that the
  stub's own origin lacks, and the stub is itself an anchored producer's
  edge: a second observation, never a pass's refinement of the stub;
* the stub abstained on its target's module (``ir.stated_module_of``): a
  stub that states a module is contradicted by an in-repository answer, not
  filled by it, and §11 keeps both.

THE ANSWER IS PER LINE. :meth:`SameSiteAnswers.of` returns the stub's lines
and, for each answered one, the edge that answers it. A caller that needs
"is anything this stub stands for still open?" compares the two, or asks
:meth:`SameSiteAnswers.wholly`.

A stub whose line list is at ``ir._CALL_LINES_CAP`` holds the lowest lines
only and may stand for calls it does not list. No line read here can show
that none of those is open, so such a stub has no answered line.

TWO READERS, ONE RULE. finalize asks after the resolution verdict
(``in_repo`` is ``Edge.is_resolved``) and moves the answered part of each
stub out of the edge list. A linker that binds stubs by name runs before
that verdict and asks through :func:`before_the_verdict`, where "ends in the
repository" is read off the node the edge points at: it must not offer its
own guess for a call a type backend has already answered. A second
implementation of the six conditions in a linker would be the two homes for
one fact this module exists to prevent.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Iterable

from .arbitration import BUILTIN_POLICY, ArbitrationPolicy
from .ir import (
    _CALL_LINES_CAP,
    _edge_call_lines,
    call_meeting_lines,
    callee_name_of,
    stated_module_of,
)

if TYPE_CHECKING:  # pragma: no cover
    from .ir import Edge, Symbol


def stub_callee_name(edge: "Edge") -> str:
    """The name the stub claims to call — :func:`ir.callee_name_of`, which is
    the one home for this read (INV-difud). Parsing the id positionally instead
    would skip ``meta['callee_name']``, so an escaped name would fail §14's key
    comparison and the answer would be silently missed."""
    ref = edge.dst_ref
    return callee_name_of(
        edge.dst, meta=edge.meta, dst_ref_name=ref.name if ref is not None else None
    )


class SameSiteAnswers:
    """The edges that answer stubs' call lines, indexed once for a graph.

    ``in_repo(edge)`` says whether an edge ends at a symbol in the repository.
    Falsy when no language in *symbols* has two anchored producers or no edge
    qualifies: then no stub has an answered line.
    """

    def __init__(
        self,
        symbols: "Iterable[Symbol]",
        edges: "Iterable[Edge]",
        *,
        in_repo: "Callable[[Edge], bool]",
        policy: ArbitrationPolicy = BUILTIN_POLICY,
    ) -> None:
        from .analyze.registry import (
            MergeAnchor,
            anchored_producer_tokens,
            merge_participants,
        )

        self._by_id: "dict[str, Symbol]" = {s.id: s for s in symbols}
        self._name_key_of: dict[str, Any] = {}
        self._tokens_of: dict[str, frozenset[str]] = {}
        languages = {s.language for s in self._by_id.values() if s.language}
        for language in sorted(languages):
            participants = merge_participants(language)
            if len(participants) >= 2:
                anchor = policy.order(participants)[0].merge
                assert isinstance(anchor, MergeAnchor)  # merge_participants returns anchored ones
                self._name_key_of[language] = anchor.name_key
                self._tokens_of[language] = anchored_producer_tokens(language)
        self._site: "dict[tuple[str, int, str], list[Edge]]" = {}
        if not self._name_key_of:
            return
        for edge in edges:
            if not in_repo(edge):
                continue
            target = self._by_id.get(edge.dst)
            if target is None or target.language not in self._name_key_of:
                continue
            for line in _edge_call_lines(edge):
                self._site.setdefault((edge.src, line, edge.edge_type), []).append(edge)

    def __bool__(self) -> bool:
        return bool(self._site)

    def of(self, stub: "Edge") -> "tuple[list[int], dict[int, Edge]]":
        """``(lines, answered)``: the call lines *stub* stands for, sorted, and
        for each answered one the first edge that answers it.

        ``([], {})`` for a stub that states its target's module or whose line
        list is at the cap. The caller has already established that *stub* is
        an unresolved edge.
        """
        if not self._site or stated_module_of(stub) is not None:
            # §15.1: a COMPLETE external key STATES a module, so an in-repo
            # answer contradicts it rather than filling it, and §11 keeps both
            # edges. Only a key that abstained is answered.
            return [], {}
        lines = sorted(set(_edge_call_lines(stub)))
        if len(lines) >= _CALL_LINES_CAP:
            return [], {}
        callee = stub_callee_name(stub)
        stub_origin = set(stub.origin)
        answered: "dict[int, Edge]" = {}
        meeting = call_meeting_lines(stub)
        for line in lines:
            candidates = [
                resolved for met in meeting[line]
                for resolved in self._site.get((stub.src, met, stub.edge_type), [])
            ]
            for resolved in candidates:
                target = self._by_id[resolved.dst]
                key = self._name_key_of[target.language or ""]
                if key(target.name) != key(callee):
                    continue  # a different call that shares the line
                tokens = self._tokens_of[target.language or ""]
                if not ((set(resolved.origin) - stub_origin) & tokens):
                    continue  # not a second ANCHORED PRODUCER: the same producer's
                              # two calls on one line, or a linker's resolution of
                              # this very stub — a derivation, not an observation
                if not (stub_origin & tokens):
                    continue  # nor is the stub itself an anchored producer's edge
                answered[line] = resolved
                break
        return lines, answered

    def wholly(self, stub: "Edge") -> bool:
        """Whether every call line *stub* stands for is answered."""
        lines, answered = self.of(stub)
        return bool(answered) and len(answered) == len(lines)


def before_the_verdict(
    symbols: "Iterable[Symbol]", edges: "Iterable[Edge]",
) -> SameSiteAnswers:
    """The answers as a linker can know them, before finalize's verdict.

    ``Edge.is_resolved`` is advisory until finalize sub-step 7, so "ends in
    the repository" is read off the node: the edge points at a symbol of the
    graph that is not a placeholder, which is what the verdict will say of it
    unless a later step moves the edge. Uses the built-in producer order (a
    linker is not handed the configured one); the order only picks which
    anchored producer's name key compares the callee names.

    One difference from finalize's reading, on the careful side: a stub whose
    producer left ``dst_ref`` unset has not stated a module yet (finalize
    derives the ref from the id at sub-step 7), so it is treated as
    abstaining. A linker therefore holds back its guess for a call a backend
    answered at the same site even where finalize will keep both edges.
    """
    symbols = list(symbols)
    kind_of: dict[str, str] = {s.id: s.kind for s in symbols}

    def in_repo(edge: "Edge") -> bool:
        kind = kind_of.get(edge.dst)
        return kind is not None and kind != "external_symbol"

    return SameSiteAnswers(symbols, edges, in_repo=in_repo)
