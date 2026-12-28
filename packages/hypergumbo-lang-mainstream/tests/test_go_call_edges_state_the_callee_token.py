# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/go.py
"""Each Go ``calls`` edge states where its callee's name is written.

``Edge.line`` is where a call EXPRESSION starts, and other stages join a
call to the statement that starts there, so it does not move. In a chain
written over several lines every call's expression starts on the chain's
first line, while a type backend places its edge for a call at the callee's
token. So the analyzer also states the token: ``meta["callee_token"]``, the
line (1-indexed) and the column (0-indexed, in UTF-8 bytes) of the callee's
name. Two producers' edges for one call are compared there (``same_site``).

The last tests put the stamp to its use: a stub for a call low in a chain is
answered by a second producer's edge at the name's line, and by none at
another line.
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
from hypergumbo_core.ir import Edge
from hypergumbo_core.same_site import SameSiteAnswers
from hypergumbo_lang_mainstream.go import analyze_go

CHAIN = """\
package a

type T struct{}
type V struct{}

func (t *T) Views() *V   { return nil }
func (v *V) Commits() *V { return v }
func (v *V) Press(k int) {}

func mk() *V { return nil }

func run(t *T) {
	t.Views().
		Commits().
		Press(1)
	x := mk().
		Commits()
	_ = x
}
"""


def _analyze(tmp_path: Path, source: str) -> AnalysisResult:
    (tmp_path / "go.mod").write_text("module example.com/a\n\ngo 1.21\n")
    (tmp_path / "a.go").write_text(source)
    return analyze_go(tmp_path)


def _name(edge: Edge) -> str:
    meta = edge.meta or {}
    if "callee_name" in meta:
        return str(meta["callee_name"])
    if edge.dst_ref is not None:
        return edge.dst_ref.name
    return edge.dst.split(":")[-2].rsplit(".", 1)[-1]


def _calls(result: AnalysisResult, caller: str) -> list[tuple[int, str, Any]]:
    """``(line, callee name, callee token)`` of the caller's call edges."""
    by_id = {s.id: s for s in result.symbols}
    return sorted(
        (e.line, _name(e), (e.meta or {}).get("callee_token")) for e in result.edges
        if e.edge_type in ("calls", "instantiates") and by_id[e.src].name == caller)


def _names_at_tokens(tmp_path: Path, result: AnalysisResult, caller: str) -> list[str]:
    """What the source holds at each stamped position, read in bytes."""
    lines = (tmp_path / "a.go").read_bytes().split(b"\n")
    found = []
    for _line, name, token in _calls(result, caller):
        if token is not None:
            row, column = token
            found.append(lines[row - 1][column:column + len(name.encode())].decode())
            assert found[-1] == name
    return found


def test_each_call_of_a_chain_keeps_its_line_and_states_its_own_token(tmp_path: Path) -> None:
    result = _analyze(tmp_path, CHAIN)
    assert _calls(result, "run") == [
        (13, "Commits", [14, 2]), (13, "Press", [15, 2]), (13, "Views", [13, 3]),
        (16, "Commits", [17, 2]), (16, "mk", [16, 6]),
    ]
    assert _names_at_tokens(tmp_path, result, "run") == [
        "Commits", "Press", "Views", "Commits", "mk"]


def test_a_call_written_on_one_line_has_its_token_on_that_line(tmp_path: Path) -> None:
    result = _analyze(tmp_path, """\
package a

import "fmt"

func helper(a int, b int) int { return a + b }

func run() {
	helper(
		1,
		2,
	)
	fmt.Println(
		"x",
	)
}
""")
    assert _calls(result, "run") == [(8, "helper", [8, 1]), (12, "Println", [12, 5])]


def test_the_column_is_counted_in_bytes(tmp_path: Path) -> None:
    result = _analyze(tmp_path, """\
package a

type V struct{}

func (v *V) Press(k string) {}

func run(v *V) {
	/* é */ v.Press("x")
	v.
		/* 日本 */ Press("y")
}
""")
    assert [token for _l, _n, token in _calls(result, "run")] == [[8, 12], [10, 15]]
    assert _names_at_tokens(tmp_path, result, "run") == ["Press", "Press"]


def test_every_way_a_call_is_written_on_something_states_its_token(tmp_path: Path) -> None:
    """A package, a package variable, a typed local, a field, a library type,
    a bare name of the package and one nothing declares."""
    result = _analyze(tmp_path, """\
package a

import (
	"fmt"
	"net/http"
	"os"
)

type V struct{}

func (v *V) Press(k int) {}

type Holder struct{ view *V }

func helper() {}

func run(h *Holder) {
	fmt.
		Println("x")
	os.Stdout.
		WriteString("y")
	var local V
	local.
		Press(1)
	h.view.
		Press(2)
	client := &http.Client{}
	client.
		Get("u")
	helper()
	undeclared()
}
""")
    assert _calls(result, "run") == [
        (18, "Println", [19, 2]), (20, "WriteString", [21, 2]), (23, "Press", [24, 2]),
        (25, "Press", [26, 2]), (28, "Get", [29, 2]), (30, "helper", [30, 1]),
        (31, "undeclared", [31, 1]),
    ]
    _names_at_tokens(tmp_path, result, "run")


def test_an_instantiated_callee_and_a_conversion_state_the_name(tmp_path: Path) -> None:
    result = _analyze(tmp_path, """\
package a

func Map[T any](x T) T { return x }

type Celsius float64

func run() {
	_ = Map[int](
		1,
	)
	_ = Celsius(1.5)
}
""")
    calls = _calls(result, "run")
    assert (8, "Map", [8, 5]) in calls
    _names_at_tokens(tmp_path, result, "run")


def test_a_callee_with_no_name_token_states_none(tmp_path: Path) -> None:
    result = _analyze(tmp_path, """\
package a

func pick() func() { return nil }

func run(table []func()) {
	pick()()
	table[0]()
	(func() {})()
}
""")
    assert [(line, name, token) for line, name, token in _calls(result, "run")
            if token is not None] == [(6, "pick", [6, 1])]


# ---- what the token is for --------------------------------------------------

@pytest.fixture
def a_second_go_producer():
    """Go with two anchored producers, as when a type backend is installed."""
    saved, saved_flag = dict(_registry_mod._ANALYZER_REGISTRY), _registry_mod._discovered
    _registry_mod._ANALYZER_REGISTRY.clear()
    _registry_mod._discovered = True

    def _noop(repo_root: Any) -> AnalysisResult:  # pragma: no cover - never called
        return AnalysisResult(symbols=[], edges=[], run=None)

    register_analyzer("go", backend="tree-sitter", priority=50,
                      merge=MergeAnchor(name_key=last_segment("."), span_role=SPAN_ROLE_ITEM))(_noop)
    register_analyzer("goscip", backend="scip", emits_origin="scip", priority=45,
                      languages=["go"],
                      merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN))(_noop)
    yield
    _registry_mod._ANALYZER_REGISTRY.clear()
    _registry_mod._ANALYZER_REGISTRY.update(saved)
    _registry_mod._discovered = saved_flag


def _stub_and_target(result: AnalysisResult) -> tuple[Edge, str]:
    by_id = {s.id: s for s in result.symbols}
    (stub,) = [e for e in result.edges
               if e.edge_type == "calls" and not e.is_resolved and _name(e) == "Press"
               and by_id[e.src].name == "run"]
    (press,) = [s.id for s in result.symbols if s.name.endswith("Press")]
    return stub, press


def _answer(stub: Edge, target: str, line: int) -> Edge:
    return Edge.create(src=stub.src, dst=target, edge_type="calls", line=line,
                       origin=["scip"], origin_run_id="a-backend-run",
                       evidence_type="scip_occurrence_ref", confidence=0.85)


def test_a_backend_s_edge_at_the_name_s_line_answers_the_stub(
    tmp_path: Path, a_second_go_producer: None,
) -> None:
    result = _analyze(tmp_path, CHAIN)
    stub, press = _stub_and_target(result)
    assert stub.line == 13 and stub.meta["callee_token"] == [15, 2]
    answers = SameSiteAnswers(
        result.symbols, [*result.edges, _answer(stub, press, 15)],
        in_repo=lambda edge: edge.is_resolved)
    assert answers.wholly(stub)


def test_an_edge_on_a_line_that_is_neither_answers_nothing(
    tmp_path: Path, a_second_go_producer: None,
) -> None:
    """Control: line 14 holds ``Commits``, another call of the chain."""
    result = _analyze(tmp_path, CHAIN)
    stub, press = _stub_and_target(result)
    answers = SameSiteAnswers(
        result.symbols, [*result.edges, _answer(stub, press, 14)],
        in_repo=lambda edge: edge.is_resolved)
    assert answers.of(stub) == ([13], {})
