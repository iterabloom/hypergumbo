# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/cli.py, packages/hypergumbo-core/src/hypergumbo_core/commands/dead_code.py, packages/hypergumbo-core/src/hypergumbo_core/commands/dead_code_evidence.py
"""``dead-code-maybe`` does not read an unresolved call as no call (WI-foliz).

A call the run could not bind is recorded as an edge to a stand-in, with the
callee's name and the facts the analyzer read at the call site. To the walk
that finds reached functions such an edge leads nowhere, so a function whose
only recorded way in is a call the run declined to guess at reads dead, and so
does everything only it reaches.

The rule: a second walk also steps from the caller of an unresolved call onto
every callable the call's facts admit (the same language family, the same
short name, an argument count the declaration can take, and the receiver's
type where the call states one). A production callable the first walk does not
reach and the second does is not a dead candidate; it is listed apart under
``unresolved_call_withheld`` and counted in
``summary.withheld_unresolved_call``. No emitted edge changes, and the second
walk never adds a candidate.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import cmd_dead_code_maybe, unresolved_call_hops
from hypergumbo_core.schema import DEAD_CODE_MAYBE_SCHEMA_VERSION


def _fn(
    language: str, path: str, line: int, name: str, kind: str = "function",
    **extra: Any,
) -> dict[str, Any]:
    return {
        "id": f"{language}:{path}:{line}-{line + 3}:{name}:{kind}",
        "name": name, "kind": kind, "language": language, "path": path,
        "span": {"start_line": line, "end_line": line + 3}, "line_span": 4,
        **extra,
    }


def _type(language: str, path: str, line: int, name: str) -> dict[str, Any]:
    return _fn(language, path, line, name, "class")


def _edge(src: dict[str, Any], dst: dict[str, Any], edge_type: str = "calls") -> dict:
    return {"type": edge_type, "src": src["id"], "dst": dst["id"], "is_resolved": True}


def _unresolved(
    src: dict[str, Any], name: str, edge_type: str = "calls", **meta: Any,
) -> dict[str, Any]:
    """A call the run did not bind: an edge to a stand-in, with its facts."""
    return {
        "type": edge_type, "src": src["id"], "is_resolved": False,
        "dst": f"{src['language']}:external:0-0:{name}:external_symbol",
        "meta": {"callee_name": name, "evidence_lang": src["language"], **meta},
    }


def _run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], nodes: list, edges: list,
    fmt: str = "json",
) -> Any:
    bm = tmp_path / "hg.json"
    bm.write_text(json.dumps(
        {"schema_version": "0.2.3", "nodes": nodes, "edges": edges}
    ))
    args = argparse.Namespace(
        path=str(tmp_path), input=str(bm), format=fmt, seeds="exports",
        min_confidence=0.0,
    )
    assert cmd_dead_code_maybe(args) == 0
    out = capsys.readouterr().out
    return json.loads(out) if fmt == "json" else out


def _names(records: list[dict]) -> list[str]:
    return sorted(r["name"] for r in records)


def _program(language: str = "c") -> dict[str, dict[str, Any]]:
    """An exported ``api`` that calls ``seen`` (the call evidence of the
    group); ``helper``, which calls ``inner``; and ``orphan``, which nothing
    names."""
    return {
        "api": _fn(language, "api.c", 1, "api", supply_chain={"is_exported": True}),
        "seen": _fn(language, "api.c", 10, "seen"),
        "helper": _fn(language, "util.c", 1, "helper"),
        "inner": _fn(language, "util.c", 10, "inner"),
        "orphan": _fn(language, "util.c", 20, "orphan"),
    }


def _edges(p: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return [_edge(p["api"], p["seen"]), _edge(p["helper"], p["inner"])]


class TestTheSecondWalk:
    def test_without_an_unresolved_call_nothing_is_listed_apart(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The control, and the absent-versus-empty rule: the key and the
        count are there when the rule took nothing."""
        p = _program()
        out = _run(tmp_path, capsys, list(p.values()), _edges(p))

        assert _names(out["dead_candidates"]) == ["helper", "inner", "orphan"]
        assert out["unresolved_call_withheld"] == []
        assert out["summary"]["withheld_unresolved_call"] == 0
        assert out["schema_version"] == DEAD_CODE_MAYBE_SCHEMA_VERSION

    def test_a_function_an_unresolved_call_names_is_listed_apart_with_what_it_reaches(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        p = _program()
        out = _run(
            tmp_path, capsys, list(p.values()),
            [*_edges(p), _unresolved(p["api"], "helper")],
        )

        # ``inner`` is only reached through ``helper``: it follows it.
        assert _names(out["dead_candidates"]) == ["orphan"]
        assert _names(out["unresolved_call_withheld"]) == ["helper", "inner"]
        assert out["summary"]["withheld_unresolved_call"] == 2
        assert out["summary"]["dead_candidates"] == 1
        assert set(out["unresolved_call_withheld"][0]) == {
            "name", "path", "language", "kind", "line_span", "span", "id",
        }

    def test_an_unresolved_call_of_an_unreached_function_reaches_nothing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        p = _program()
        out = _run(
            tmp_path, capsys, list(p.values()),
            [*_edges(p), _unresolved(p["orphan"], "helper")],
        )

        assert _names(out["dead_candidates"]) == ["helper", "inner", "orphan"]
        assert out["unresolved_call_withheld"] == []

    def test_a_reached_function_is_not_listed_apart(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        p = _program()
        out = _run(
            tmp_path, capsys, list(p.values()),
            [*_edges(p), _unresolved(p["api"], "seen")],
        )

        assert out["unresolved_call_withheld"] == []
        assert "seen" not in _names(out["dead_candidates"])

    def test_a_group_with_no_call_evidence_is_withheld_for_that_reason(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        """No call edge lands on any function of the language: the instrument
        is absent, and that is said before anything about one call."""
        p = _program()
        out = _run(
            tmp_path, capsys, list(p.values()), [_unresolved(p["api"], "helper")],
        )

        assert out["unresolved_call_withheld"] == []
        assert "helper" in _names(out["no_call_evidence_withheld"])

    def test_the_text_view_says_how_many(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        p = _program()
        text = _run(
            tmp_path, capsys, list(p.values()),
            [*_edges(p), _unresolved(p["api"], "helper")], fmt="text",
        )

        assert "withheld, reached only through an unresolved call: 2" in text


class TestWhatACallAdmits:
    """``unresolved_call_hops`` alone: which callables one stub may run."""

    def _hops(self, nodes: list, edges: list) -> set[tuple[str, str]]:
        by_id = {n["id"]: n["name"] for n in nodes}
        return {(by_id[a], by_id[b]) for a, b in unresolved_call_hops(nodes, edges)}

    def test_every_callable_of_the_short_name(self) -> None:
        caller = _fn("python", "a.py", 1, "run")
        free = _fn("python", "b.py", 1, "close")
        method = _fn("python", "c.py", 1, "Conn.close", "method")
        other = _fn("python", "c.py", 10, "Conn.open", "method")

        assert self._hops(
            [caller, free, method, other], [_unresolved(caller, "close")],
        ) == {("run", "close"), ("run", "Conn.close")}

    def test_a_qualified_callee_is_matched_by_its_short_name(self) -> None:
        caller = _fn("python", "a.py", 1, "run")
        method = _fn("python", "c.py", 1, "Conn.close", "method")

        assert self._hops([caller, method], [_unresolved(caller, "db.close")]) == {
            ("run", "Conn.close"),
        }

    @pytest.mark.parametrize(("callee_language", "admitted"), [
        ("c", True), ("cpp", True), ("objc", True), ("python", False),
    ])
    def test_a_call_stays_in_its_language_family(
        self, callee_language: str, admitted: bool,
    ) -> None:
        caller = _fn("c", "a.c", 1, "run")
        callee = _fn(callee_language, "b.x", 1, "helper")

        assert bool(self._hops([caller, callee], [_unresolved(caller, "helper")])) is admitted

    def test_the_language_is_the_callers_when_the_edge_states_none(self) -> None:
        caller = _fn("go", "a.go", 1, "run")
        callee = _fn("go", "b.go", 1, "helper")
        edge = _unresolved(caller, "helper")
        del edge["meta"]["evidence_lang"]

        assert self._hops([caller, callee], [edge]) == {("run", "helper")}

    def test_a_resolved_edge_and_another_edge_type_make_no_hop(self) -> None:
        caller = _fn("go", "a.go", 1, "run")
        callee = _fn("go", "b.go", 1, "helper")
        bound = {**_unresolved(caller, "helper"), "is_resolved": True}
        imported = _unresolved(caller, "helper", edge_type="imports")
        unmarked = {k: v for k, v in _unresolved(caller, "helper").items() if k != "is_resolved"}

        assert self._hops([caller, callee], [bound, imported, unmarked]) == set()

    def test_a_construction_reaches_the_callable_of_that_name(self) -> None:
        caller = _fn("python", "a.py", 1, "run")
        factory = _fn("python", "b.py", 1, "Widget")

        assert self._hops(
            [caller, factory], [_unresolved(caller, "Widget", edge_type="instantiates")],
        ) == {("run", "Widget")}

    def test_a_stand_in_is_never_a_target(self) -> None:
        caller = _fn("python", "a.py", 1, "run")
        marker = _fn("python", "b.py", 1, "helper", protocol_origin="http")
        variable = _fn("python", "b.py", 10, "helper", "variable")

        assert self._hops([caller, marker, variable], [_unresolved(caller, "helper")]) == set()

    @pytest.mark.parametrize(("argument_count", "admitted"), [
        (0, False), (1, True), (2, True), (3, False), (None, True),
    ])
    def test_the_argument_count_has_to_fit_the_declaration(
        self, argument_count: int | None, admitted: bool,
    ) -> None:
        caller = _fn("java", "A.java", 1, "A.run", "method")
        callee = _fn("java", "B.java", 1, "B.put", "method", meta={"parameters": [
            {"name": "key", "type": "String", "default": False},
            {"name": "ttl", "type": "int", "default": True},
        ]})
        facts = {} if argument_count is None else {"argument_count": argument_count}

        assert bool(self._hops([caller, callee], [_unresolved(caller, "put", **facts)])) is admitted

    def test_a_declaration_that_states_no_parameters_or_takes_any_number_is_admitted(self) -> None:
        caller = _fn("c", "a.c", 1, "run")
        plain = _fn("c", "b.c", 1, "log")
        variadic = _fn("cpp", "c.cpp", 1, "log", meta={"parameters": [
            {"name": "fmt", "type": "const char*"}, {"name": "...", "type": "..."},
        ]})

        assert self._hops(
            [caller, plain, variadic], [_unresolved(caller, "log", argument_count=5)],
        ) == {("run", "log")}
        assert len(unresolved_call_hops(
            [caller, plain, variadic], [_unresolved(caller, "log", argument_count=5)],
        )) == 2

    def test_parameters_recorded_in_another_form_refuse_nothing(self) -> None:
        caller = _fn("go", "a.go", 1, "run")
        callee = _fn("go", "b.go", 1, "helper", meta={"parameters": ["a", "b"]})

        assert self._hops(
            [caller, callee], [_unresolved(caller, "helper", argument_count=5)],
        ) == {("run", "helper")}

    def test_collapsed_call_sites_admit_what_any_of_them_admits(self) -> None:
        caller = _fn("java", "A.java", 1, "A.run", "method")
        callee = _fn("java", "B.java", 1, "B.put", "method", meta={"parameters": [
            {"name": "key", "type": "String", "default": False},
        ]})

        fits = _unresolved(caller, "put", argument_count_values=[3, 1])
        none_fits = _unresolved(caller, "put", argument_count_values=[3, 2])
        assert self._hops([caller, callee], [fits]) == {("A.run", "B.put")}
        assert self._hops([caller, callee], [none_fits]) == set()

    def test_a_receiver_of_a_type_the_tree_does_not_declare_reaches_nothing(self) -> None:
        caller = _fn("cpp", "a.cpp", 1, "run")
        method = _fn("cpp", "b.h", 1, "Cache::load", "method")

        assert self._hops(
            [caller, method],
            [_unresolved(caller, "load", receiver_type_hint="std::atomic<bool>")],
        ) == set()

    def test_a_receiver_type_that_declares_the_name_admits_only_its_own(self) -> None:
        caller = _fn("java", "A.java", 1, "A.run", "method")
        nodes = [
            caller, _type("java", "Conn.java", 1, "Conn"), _type("java", "Other.java", 1, "Other"),
            _fn("java", "Conn.java", 5, "Conn.load", "method"),
            _fn("java", "Other.java", 5, "Other.load", "method"),
        ]

        for fact in ("receiver_type_hint", "qualifier"):
            assert self._hops(nodes, [_unresolved(caller, "load", **{fact: "Conn"})]) == {
                ("A.run", "Conn.load"),
            }
        assert self._hops(
            nodes, [_unresolved(caller, "load", receiver_type_hint="pkg.Conn<String>")],
        ) == {("A.run", "Conn.load")}

    def test_a_receiver_type_that_does_not_declare_the_name_admits_every_holder(self) -> None:
        """The method may be an ancestor's: the type narrows nothing."""
        caller = _fn("java", "A.java", 1, "A.run", "method")
        nodes = [
            caller, _type("java", "Child.java", 1, "Child"),
            _fn("java", "Base.java", 5, "Base.load", "method"),
            _fn("java", "Other.java", 5, "Other.load", "method"),
        ]

        assert self._hops(nodes, [_unresolved(caller, "load", receiver_type_hint="Child")]) == {
            ("A.run", "Base.load"), ("A.run", "Other.load"),
        }

    def test_a_stub_that_names_nothing_makes_no_hop(self) -> None:
        caller = _fn("go", "a.go", 1, "run")
        callee = _fn("go", "b.go", 1, "helper")
        edge = _unresolved(caller, "helper")
        del edge["meta"]["callee_name"]
        edge["dst"] = "go:external:0-0::external_symbol"

        assert self._hops([caller, callee], [edge]) == set()

    def test_the_name_falls_back_to_the_stand_in(self) -> None:
        caller = _fn("go", "a.go", 1, "run")
        callee = _fn("go", "b.go", 1, "helper")
        stub = {"id": "go:external:0-0:helper:external_symbol", "name": "helper",
                "kind": "external_symbol", "language": "go"}
        edge = _unresolved(caller, "helper")
        del edge["meta"]["callee_name"]
        ref = {**edge, "dst_ref": {"lang": "go", "name": "pkg.helper"}, "dst": "x"}

        assert self._hops([caller, callee, stub], [edge]) == {("run", "helper")}
        assert self._hops([caller, callee], [ref]) == {("run", "helper")}
