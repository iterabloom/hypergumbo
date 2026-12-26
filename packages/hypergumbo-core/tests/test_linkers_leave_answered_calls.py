# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/same_site.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/pyffi.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/napi.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/method_call_recovery.py
"""A linker that binds stubs by name offers no guess for an answered call.

Three linkers match a syntax producer's unresolved call (a stub) by its name:
pyffi to a PyO3 export, napi to a native addon's function, method-call-recovery
to a method of a class the caller touches. They run before finalize, so the
edge list still holds every stub, answered or not. When a type backend already
resolved the same call at every line the stub stands for, a same-named guess
is a wrong edge beside the right one: ``box.settle()`` on the repository's own
``Outbox`` is not a call into a Rust crate that happens to export ``settle``.

Each linker asks :func:`same_site.before_the_verdict`, the rule finalize
applies after its verdict. For each: the guess is withheld when the call is
answered, made when it is not, and made when one of the stub's lines is still
open.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.analyze import registry as _registry_mod
from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.analyze.registry import (
    SPAN_ROLE_ITEM,
    SPAN_ROLE_TOKEN,
    MergeAnchor,
    as_emitted,
    last_segment,
    register_analyzer,
)
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.method_call_recovery import link_method_call_recovery
from hypergumbo_core.linkers.napi import link_napi
from hypergumbo_core.linkers.pyffi import link_pyffi
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.same_site import SameSiteAnswers, before_the_verdict

LANGUAGES = ("python", "javascript", "kotlin")


def _noop(repo_root: Any) -> AnalysisResult:  # pragma: no cover - never called
    return AnalysisResult(symbols=[], edges=[], run=None)


@pytest.fixture(autouse=True)
def a_type_backend_beside_each_syntax_producer():
    saved, saved_flag = dict(_registry_mod._ANALYZER_REGISTRY), _registry_mod._discovered
    _registry_mod._ANALYZER_REGISTRY.clear()
    _registry_mod._discovered = True
    for language in LANGUAGES:
        register_analyzer(language, backend="ast", priority=50,
                          merge=MergeAnchor(name_key=last_segment("."), span_role=SPAN_ROLE_ITEM))(_noop)
        register_analyzer(f"{language}_typed", backend="scip", emits_origin="scip", priority=45,
                          languages=[language],
                          merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN))(_noop)
    yield
    _registry_mod._ANALYZER_REGISTRY.clear()
    _registry_mod._ANALYZER_REGISTRY.update(saved)
    _registry_mod._discovered = saved_flag


def _sym(language: str, path: str, start: int, end: int, name: str, kind: str,
         meta: dict[str, Any] | None = None) -> Symbol:
    return Symbol(id=f"{language}:{path}:{start}-{end}:{name}:{kind}", name=name, kind=kind,
                  language=language, path=path, span=Span(start, end, 0, 0),
                  origin=language, origin_run_id="r", meta=meta)


def _stub(src: Symbol, name: str, *, line: int, lines: list[int] | None = None) -> Edge:
    """The syntax producer's unresolved call of *name* in *src*."""
    edge = Edge.create(src=src.id, dst=f"{src.language}:external:0-0:{name}:unresolved",
                       edge_type="calls", line=line, origin=src.language,
                       evidence_type="ast_call_direct", confidence=0.5, origin_run_id="r")
    if lines is not None:
        edge.meta = {**(edge.meta or {}), "call_lines": lines}
    return edge


def _answer(src: Symbol, dst: Symbol, *, line: int) -> Edge:
    """The type backend's resolution of the call at *line*."""
    return Edge.create(src=src.id, dst=dst.id, edge_type="calls", line=line, origin="scip",
                       evidence_type="ast_call_direct", confidence=0.85, origin_run_id="r")


class TestPyffi:
    """``box.settle()`` on the repository's ``Outbox``; a PyO3 crate exports ``settle``."""

    @staticmethod
    def _graph() -> tuple[Symbol, Symbol, Symbol]:
        push = _sym("python", "py/box.py", 10, 14, "push", "function")
        own = _sym("python", "py/box.py", 2, 3, "Outbox.settle", "method")
        exported = _sym("rust", "src/lib.rs", 4, 6, "settle", "function",
                        meta={"annotations": [{"name": "pyfunction", "args": [], "kwargs": {}}]})
        return push, own, exported

    def _link(self, tmp_path: Path, edges: list[Edge]) -> list[Edge]:
        push, own, exported = self._graph()
        return link_pyffi(repo_root=tmp_path, python_symbols=[push, own], c_symbols=[],
                          rust_symbols=[exported], edges=edges).edges

    def test_an_answered_call_gets_no_edge_to_the_export(self, tmp_path: Path) -> None:
        push, own, _ = self._graph()
        assert self._link(tmp_path, [_stub(push, "settle", line=12),
                                     _answer(push, own, line=12)]) == []

    def test_an_unanswered_call_still_gets_one(self, tmp_path: Path) -> None:
        push, _, exported = self._graph()
        (edge,) = self._link(tmp_path, [_stub(push, "settle", line=12)])
        assert edge.dst == exported.id

    def test_a_stub_with_an_open_line_still_gets_one(self, tmp_path: Path) -> None:
        push, own, exported = self._graph()
        (edge,) = self._link(tmp_path, [_stub(push, "settle", line=12, lines=[12, 14]),
                                        _answer(push, own, line=12)])
        assert edge.dst == exported.id


class TestNapi:
    """``box.send()`` on the repository's ``Outbox``; an addon registers ``send``."""

    @staticmethod
    def _addon(tmp_path: Path) -> Symbol:
        c_file = tmp_path / "addon.c"
        c_file.write_text(
            '#include <node_api.h>\n'
            'napi_value SendNative(napi_env env, napi_callback_info info) {\n'
            '    return NULL;\n'
            '}\n'
            'napi_value Init(napi_env env, napi_value exports) {\n'
            '    napi_value fn;\n'
            '    napi_create_function(env, "send", NAPI_AUTO_LENGTH, SendNative, NULL, &fn);\n'
            '    napi_set_named_property(env, exports, "send", fn);\n'
            '    return exports;\n'
            '}\n'
        )
        return _sym("c", str(c_file), 2, 4, "SendNative", "function")

    @staticmethod
    def _graph() -> tuple[Symbol, Symbol]:
        push = _sym("javascript", "index.js", 10, 14, "pushOne", "function")
        own = _sym("javascript", "index.js", 2, 3, "Outbox.send", "method")
        return push, own

    def _link(self, tmp_path: Path, edges: list[Edge]) -> list[Edge]:
        push, own = self._graph()
        return link_napi(repo_root=tmp_path, js_symbols=[push, own],
                         c_cpp_symbols=[self._addon(tmp_path)], edges=edges).edges

    def test_an_answered_call_gets_no_edge_to_the_addon(self, tmp_path: Path) -> None:
        push, own = self._graph()
        assert self._link(tmp_path, [_stub(push, "send", line=12),
                                     _answer(push, own, line=12)]) == []

    def test_an_unanswered_call_still_gets_one(self, tmp_path: Path) -> None:
        push, _ = self._graph()
        (edge,) = self._link(tmp_path, [_stub(push, "send", line=12)])
        assert edge.dst.endswith(":SendNative:function")

    def test_a_stub_with_an_open_line_still_gets_one(self, tmp_path: Path) -> None:
        push, own = self._graph()
        (edge,) = self._link(tmp_path, [_stub(push, "send", line=12, lines=[12, 14]),
                                        _answer(push, own, line=12)])
        assert edge.dst.endswith(":SendNative:function")


class TestMethodCallRecovery:
    """``item.m()`` that the backend resolved to ``A.m``; the caller also builds a ``B``."""

    @staticmethod
    def _graph() -> tuple[Symbol, Symbol, Symbol, Symbol, list[Edge]]:
        total = _sym("kotlin", "App.kt", 5, 9, "total", "function")
        a_m = _sym("kotlin", "A.kt", 2, 3, "A.m", "method")
        b = _sym("kotlin", "B.kt", 1, 9, "B", "class")
        b_m = _sym("kotlin", "B.kt", 2, 3, "B.m", "method")
        hint = Edge.create(src=total.id, dst=b.id, edge_type="calls", line=7, origin="kotlin",
                           evidence_type="ast_call_direct", origin_run_id="r")
        holds = Edge.create(src=b.id, dst=b_m.id, edge_type="contains", line=2, origin="kotlin",
                            evidence_type="ast_call_direct", origin_run_id="r")
        return total, a_m, b, b_m, [hint, holds]

    @staticmethod
    def _link(symbols: list[Symbol], edges: list[Edge]) -> list[Edge]:
        ctx = LinkerContext(repo_root=Path("/test"), symbols=symbols, edges=edges)
        return link_method_call_recovery(ctx).edges

    def test_an_answered_call_is_not_recovered_onto_another_class(self) -> None:
        total, a_m, b, b_m, base = self._graph()
        edges = base + [_stub(total, "m", line=7), _answer(total, a_m, line=7)]
        assert self._link([total, a_m, b, b_m], edges) == []

    def test_an_unanswered_call_is_still_recovered(self) -> None:
        total, a_m, b, b_m, base = self._graph()
        (edge,) = self._link([total, a_m, b, b_m], base + [_stub(total, "m", line=7)])
        assert edge.dst == b_m.id

    def test_a_stub_with_an_open_line_is_still_recovered(self) -> None:
        total, a_m, b, b_m, base = self._graph()
        edges = base + [_stub(total, "m", line=7, lines=[7, 8]), _answer(total, a_m, line=7)]
        (edge,) = self._link([total, a_m, b, b_m], edges)
        assert edge.dst == b_m.id


class TestBeforeTheVerdict:
    """What "ends in the repository" means before finalize has said so."""

    def test_an_edge_to_a_placeholder_node_answers_nothing(self) -> None:
        push = _sym("python", "a.py", 1, 9, "push", "function")
        placeholder = Symbol(id="python:external:0-0:settle:external_symbol", name="settle",
                             kind="external_symbol", language="python", path="",
                             span=Span(0, 0, 0, 0), origin="boundary", origin_run_id="r")
        stub = _stub(push, "settle", line=5)
        other = _answer(push, placeholder, line=5)
        assert not before_the_verdict([push, placeholder], [stub, other])

    def test_an_edge_to_no_node_answers_nothing(self) -> None:
        push = _sym("python", "a.py", 1, 9, "push", "function")
        gone = _sym("python", "b.py", 1, 2, "Outbox.settle", "method")
        stub = _stub(push, "settle", line=5)
        assert not before_the_verdict([push], [stub, _answer(push, gone, line=5)])

    def test_one_producer_for_the_language_answers_nothing(self) -> None:
        push = _sym("rust", "a.rs", 1, 9, "push", "function")
        own = _sym("rust", "a.rs", 20, 30, "settle", "function")
        stub = _stub(push, "settle", line=5)
        answers = before_the_verdict([push, own], [stub, _answer(push, own, line=5)])
        assert not answers and not answers.wholly(stub) and answers.of(stub) == ([], {})

    def test_wholly_is_every_line(self) -> None:
        push = _sym("python", "a.py", 1, 9, "push", "function")
        own = _sym("python", "a.py", 20, 30, "Outbox.settle", "method")
        one, two = _stub(push, "settle", line=5), _stub(push, "settle", line=5, lines=[5, 6])
        answers = before_the_verdict([push, own], [one, two, _answer(push, own, line=5)])
        assert answers.wholly(one) and not answers.wholly(two)
        lines, answered = answers.of(two)
        assert lines == [5, 6] and list(answered) == [5]

    def test_the_resolved_flag_is_not_read_before_the_verdict(self) -> None:
        push = _sym("python", "a.py", 1, 9, "push", "function")
        own = _sym("python", "a.py", 20, 30, "Outbox.settle", "method")
        stub, answer = _stub(push, "settle", line=5), _answer(push, own, line=5)
        answer.is_resolved = False  # advisory until finalize sub-step 7
        assert before_the_verdict([push, own], [stub, answer]).wholly(stub)
        assert not SameSiteAnswers([push, own], [stub, answer], in_repo=lambda e: e.is_resolved)
