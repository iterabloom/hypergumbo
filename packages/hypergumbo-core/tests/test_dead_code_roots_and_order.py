# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/cli.py, packages/hypergumbo-core/src/hypergumbo_core/commands/dead_code.py, packages/hypergumbo-core/src/hypergumbo_core/commands/dead_code_evidence.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/dead_code_structure.py
"""``dead-code-maybe``: the structure of the candidate list (WI-jatob).

Four rules, each ruled by the owner on 2026-12-04:

* A call left tied among the overloads of ONE callable runs one of them. The
  first walk already reaches each (``tied_overload_hops``), so the second
  walk does not also read it as a call that may run every namesake.
* A candidate reached only through code a demoter withheld (cross-language
  name hits, no call evidence for its group, an override of a reached base
  method) is withheld with it, as the second walk already does for code
  reached through an unresolved call. It is listed apart, not removed
  silently.
* Each candidate names the candidates it hangs off (``hangs_off``): empty for
  a root, which no other candidate alone calls; the root ids otherwise.
  Nothing leaves the list for this.
* Each candidate carries ``name_mentions``, how often its short name is
  written in the production files of its language outside its own lines.
  The count never removes a candidate. The list is ordered most confident
  first: roots before what hangs off them, fewer mentions first.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import cmd_dead_code_maybe, unresolved_call_hops
from hypergumbo_core.dead_code_structure import (
    candidate_roots,
    confidence_order,
    name_mentions,
)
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


def _edge(src: dict[str, Any], dst: dict[str, Any], edge_type: str = "calls") -> dict:
    return {"type": edge_type, "src": src["id"], "dst": dst["id"], "is_resolved": True}


def _run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], nodes: list, edges: list,
    fmt: str = "json", **extra: Any,
) -> Any:
    bm = tmp_path / "hg.json"
    bm.write_text(json.dumps(
        {"schema_version": "0.2.3", "nodes": nodes, "edges": edges}
    ))
    args = argparse.Namespace(
        path=str(tmp_path), input=str(bm), format=fmt, seeds="exports",
        min_confidence=0.0, **extra,
    )
    assert cmd_dead_code_maybe(args) == 0
    out = capsys.readouterr().out
    return json.loads(out) if fmt == "json" else out


def _by_name(records: list[dict]) -> dict[str, dict]:
    return {r["name"]: r for r in records}


def _names(records: list[dict]) -> list[str]:
    return [r["name"] for r in records]


def _api(language: str = "c") -> tuple[dict, dict]:
    """An exported ``api`` and the ``seen`` it calls: the group's call
    evidence, so that unreached functions of the group are candidates."""
    api = _fn(language, "api.c", 1, "api", supply_chain={"is_exported": True})
    seen = _fn(language, "api.c", 10, "seen")
    return api, seen


class TestTiedCallsAreNotNamesakes:
    def _overloads(self) -> tuple[list[dict], dict]:
        api, _ = _api("cpp")
        one = _fn("cpp", "k.cpp", 1, "K::put", "method", qualified_name="K::put")
        two = _fn("cpp", "k.cpp", 10, "K::put", "method", qualified_name="K::put")
        other = _fn("cpp", "o.cpp", 1, "O::put", "method", qualified_name="O::put")
        stub = {
            "type": "calls", "src": api["id"], "is_resolved": False,
            "dst": "cpp:external:0-0:put:external_symbol",
            "meta": {"callee_name": "put", "evidence_lang": "cpp"},
        }
        return [api, one, two, other], stub

    def test_a_list_of_one_callables_overloads_admits_no_namesake(self) -> None:
        nodes, stub = self._overloads()
        stub["meta"]["candidates"] = [nodes[1]["id"], nodes[2]["id"]]
        assert unresolved_call_hops(nodes, [stub]) == []

    def test_every_site_must_be_tied(self) -> None:
        nodes, stub = self._overloads()
        stub["meta"]["candidates_values"] = [[nodes[1]["id"], nodes[2]["id"]], None]
        admitted = {dst for _src, dst in unresolved_call_hops(nodes, [stub])}
        assert nodes[3]["id"] in admitted

    def test_a_cut_list_admits_every_namesake(self) -> None:
        """The ids cut from the list are not named, so they may be other
        callables (seen on shaka: eleven classes' methods shared one bare
        qualified name, and the three cut from the list read dead)."""
        nodes, stub = self._overloads()
        stub["meta"]["candidates"] = [nodes[1]["id"], nodes[2]["id"]]
        stub["meta"]["candidates_cut"] = 1
        admitted = {dst for _src, dst in unresolved_call_hops(nodes, [stub])}
        assert nodes[3]["id"] in admitted

    def test_control_a_list_of_different_callables_still_admits_every_namesake(
        self,
    ) -> None:
        nodes, stub = self._overloads()
        stub["meta"]["candidates"] = [nodes[1]["id"], nodes[3]["id"]]
        admitted = {dst for _src, dst in unresolved_call_hops(nodes, [stub])}
        assert admitted == {nodes[1]["id"], nodes[2]["id"], nodes[3]["id"]}

    def test_the_namesake_stays_a_candidate(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        nodes, stub = self._overloads()
        stub["meta"]["candidates"] = [nodes[1]["id"], nodes[2]["id"]]
        evidence = _edge(nodes[0], nodes[1])
        out = _run(tmp_path, capsys, nodes, [stub, evidence])
        assert "O::put" in _names(out["dead_candidates"])
        assert out["unresolved_call_withheld"] == []


class TestWithheldCodeTakesWhatOnlyItReaches:
    def test_control_nothing_withheld_nothing_listed(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        api, seen = _api()
        helper = _fn("c", "u.c", 1, "helper")
        out = _run(tmp_path, capsys, [api, seen, helper], [_edge(api, seen)])
        assert out["withheld_reached_from_withheld"] == []
        assert out["summary"]["withheld_reached_from_withheld"] == 0
        assert out["schema_version"] == DEAD_CODE_MAYBE_SCHEMA_VERSION == "0.8.0"

    def test_below_a_group_with_no_call_evidence(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        """No call edge lands on any C method, so ``M.run`` is withheld for
        that reason; ``helper``, a function only it calls, goes with it."""
        api, seen = _api()
        run = _fn("c", "m.c", 1, "M.run", "method")
        helper = _fn("c", "u.c", 1, "helper")
        deeper = _fn("c", "u.c", 10, "deeper")
        out = _run(
            tmp_path, capsys, [api, seen, run, helper, deeper],
            [_edge(api, seen), _edge(run, helper), _edge(helper, deeper)],
        )
        assert "M.run" in _names(out["no_call_evidence_withheld"])
        listed = _by_name(out["withheld_reached_from_withheld"])
        assert set(listed) == {"helper", "deeper"}
        assert listed["helper"]["through"] == ["no_call_evidence"]
        assert out["summary"]["withheld_reached_from_withheld"] == 2
        assert _names(out["dead_candidates"]) == []

    def test_below_a_cross_language_demotion(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        api, seen = _api()
        handler = _fn("c", "h.c", 1, "handleThing")
        sub = _fn("c", "h.c", 10, "subThing")
        for i in range(3):
            (tmp_path / f"client{i}.py").write_text("post('handleThing')\n")
        out = _run(
            tmp_path, capsys, [api, seen, handler, sub],
            [_edge(api, seen), _edge(handler, sub)],
        )
        assert _names(out["cross_language_demoted"]) == ["handleThing"]
        listed = _by_name(out["withheld_reached_from_withheld"])
        assert listed["subThing"]["through"] == ["cross_language"]

    def test_below_an_override_of_a_reached_method(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        api = _fn("java", "A.java", 1, "Api.go", "method",
                  supply_chain={"is_exported": True})
        base = _fn("java", "B.java", 1, "Base", "class")
        base_run = _fn("java", "B.java", 2, "Base.run", "method")
        sub = _fn("java", "S.java", 1, "Sub", "class")
        sub_run = _fn("java", "S.java", 2, "Sub.run", "method")
        helper = _fn("java", "S.java", 20, "Sub.helper", "method")
        edges = [
            _edge(api, base_run), _edge(base, base_run, "contains"),
            _edge(sub, sub_run, "contains"), _edge(sub, helper, "contains"),
            _edge(sub, base, "extends"), _edge(sub_run, helper),
        ]
        out = _run(
            tmp_path, capsys, [api, base, base_run, sub, sub_run, helper], edges,
        )
        assert out["summary"]["demoted_dispatch_inherited"] == 1
        listed = _by_name(out["withheld_reached_from_withheld"])
        assert listed["Sub.helper"]["through"] == ["dispatch_inherited"]

    def test_reached_from_withheld_code_and_from_a_candidate(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Its only way in that is not a candidate is the withheld code."""
        api, seen = _api()
        run = _fn("c", "m.c", 1, "M.run", "method")
        root = _fn("c", "u.c", 1, "root")
        shared = _fn("c", "u.c", 10, "shared")
        out = _run(
            tmp_path, capsys, [api, seen, run, root, shared],
            [_edge(api, seen), _edge(run, shared), _edge(root, shared)],
        )
        assert _names(out["dead_candidates"]) == ["root"]
        assert _names(out["withheld_reached_from_withheld"]) == ["shared"]

    def test_the_text_view_says_how_many(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        api, seen = _api()
        run = _fn("c", "m.c", 1, "M.run", "method")
        helper = _fn("c", "u.c", 1, "helper")
        text = _run(
            tmp_path, capsys, [api, seen, run, helper],
            [_edge(api, seen), _edge(run, helper)], fmt="text",
        )
        assert "withheld, reached only from withheld code: 1" in text


class TestRoots:
    def _roots(self, edges: dict[str, list[str]], candidates: set[str]) -> dict:
        return candidate_roots(edges, candidates)

    def test_a_chain_hangs_off_its_head(self) -> None:
        got = self._roots({"r": ["a"], "a": ["b"]}, {"r", "a", "b"})
        assert got == {"r": [], "a": ["r"], "b": ["r"]}

    def test_a_cycle_nothing_else_calls_is_a_root(self) -> None:
        got = self._roots({"a": ["b"], "b": ["a"]}, {"a", "b"})
        assert got == {"a": [], "b": []}

    def test_a_cycle_under_a_root_hangs_off_it(self) -> None:
        got = self._roots({"r": ["a"], "a": ["b"], "b": ["a"]}, {"r", "a", "b"})
        assert got == {"r": [], "a": ["r"], "b": ["r"]}

    def test_a_caller_outside_the_list_makes_a_root(self) -> None:
        """A test (or anything not a candidate) calls ``c`` as well: its
        verdict is not only its candidate caller's."""
        got = self._roots({"r": ["c"], "t": ["c"]}, {"r", "c"})
        assert got == {"r": [], "c": []}

    def test_a_diamond_names_both_roots(self) -> None:
        got = self._roots(
            {"r1": ["x"], "r2": ["x"], "x": ["y"]}, {"r1", "r2", "x", "y"},
        )
        assert got == {"r1": [], "r2": [], "x": ["r1", "r2"], "y": ["r1", "r2"]}

    def test_a_self_call_is_no_caller(self) -> None:
        assert self._roots({"a": ["a"]}, {"a"}) == {"a": []}

    def test_in_the_command(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        api, seen = _api()
        helper = _fn("c", "u.c", 1, "helper")
        inner = _fn("c", "u.c", 10, "inner")
        orphan = _fn("c", "u.c", 20, "orphan")
        out = _run(
            tmp_path, capsys, [api, seen, helper, inner, orphan],
            [_edge(api, seen), _edge(helper, inner)],
        )
        got = _by_name(out["dead_candidates"])
        assert got["helper"]["hangs_off"] == []
        assert got["orphan"]["hangs_off"] == []
        assert got["inner"]["hangs_off"] == [helper["id"]]
        assert out["summary"]["candidate_roots"] == 2


class TestNameMentions:
    def _tree(self, tmp_path: Path) -> list[dict]:
        (tmp_path / "u.c").write_text(
            "\n".join([
                "int orphan(void) {",       # 1, its own lines: 1-4
                "  return orphan_count;",   # 2: a longer token
                "  /* orphan */",           # 3: inside its own span
                "}",                        # 4
                "int user(void) { return orphan(); }",  # 5: one
            ]) + "\n"
        )
        (tmp_path / "other.c").write_text("void f(void) { orphan(); orphan(); }\n")
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_u.c").write_text("orphan();\n")
        (tmp_path / "x.py").write_text("orphan()\n")
        orphan = _fn("c", "u.c", 1, "orphan")
        return [
            orphan,
            _fn("c", "other.c", 1, "f"),
            _fn("c", "tests/test_u.c", 1, "t"),
            _fn("python", "x.py", 1, "g"),
        ]

    def test_counts_tokens_in_its_languages_production_files_outside_its_lines(
        self, tmp_path: Path,
    ) -> None:
        nodes = self._tree(tmp_path)
        assert name_mentions([nodes[0]], nodes, tmp_path) == {nodes[0]["id"]: 3}

    def test_a_method_is_counted_by_its_short_name(self, tmp_path: Path) -> None:
        (tmp_path / "k.java").write_text("class K { void go() {} }\nk.go();\n")
        method = _fn("java", "k.java", 1, "K.go", "method")
        method["span"] = {"start_line": 1, "end_line": 1}
        assert name_mentions([method], [method], tmp_path) == {method["id"]: 1}

    def test_a_name_is_read_as_its_language_writes_it(self, tmp_path: Path) -> None:
        (tmp_path / "s.erl").write_text("start() -> ok.\nx() -> start().\n")
        (tmp_path / "b.clj").write_text("(defn build-it! [])\n(build-it!)\n")
        (tmp_path / "m.rb").write_text("def ready?; end\nready?\n")
        erl = _fn("erlang", "s.erl", 1, "start/0")
        clj = _fn("clojure", "b.clj", 1, "build-it!")
        rb = _fn("ruby", "m.rb", 1, "M#ready?", "method")
        for node in (erl, clj, rb):
            node["span"] = {"start_line": 1, "end_line": 1}
        nodes = [erl, clj, rb]
        assert name_mentions(nodes, nodes, tmp_path) == {
            erl["id"]: 1, clj["id"]: 1, rb["id"]: 1,
        }

    def test_a_name_that_is_not_an_identifier_is_not_counted(
        self, tmp_path: Path,
    ) -> None:
        (tmp_path / "k.cpp").write_text("a + b;\n")
        op = _fn("cpp", "k.cpp", 1, "K::operator+", "method")
        assert name_mentions([op], [op], tmp_path) == {op["id"]: None}

    def test_no_readable_file_of_its_language_is_not_zero(
        self, tmp_path: Path,
    ) -> None:
        ghost = _fn("c", "gone.c", 1, "ghost")
        assert name_mentions([ghost], [ghost], tmp_path) == {ghost["id"]: None}

    def test_in_the_command_and_never_removing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        nodes = self._tree(tmp_path)
        api, seen = _api()
        out = _run(tmp_path, capsys, [api, seen, *nodes], [_edge(api, seen)])
        got = _by_name(out["dead_candidates"])
        assert got["orphan"]["name_mentions"] == 3
        assert "f" in got


class TestOrder:
    def test_roots_first_then_fewer_mentions_then_members_by_their_root(
        self,
    ) -> None:
        records = [
            {"id": "loud", "hangs_off": [], "name_mentions": 4},
            {"id": "under_loud", "hangs_off": ["loud"], "name_mentions": 0},
            {"id": "unknown", "hangs_off": [], "name_mentions": None},
            {"id": "quiet", "hangs_off": [], "name_mentions": 0},
            {"id": "under_quiet", "hangs_off": ["quiet"], "name_mentions": 9},
        ]
        order = [r["id"] for r in confidence_order(records)]
        assert order == ["quiet", "loud", "unknown", "under_quiet", "under_loud"]

    def test_the_command_lists_the_quiet_root_first(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Before this rule the larger function came first."""
        (tmp_path / "u.c").write_text("\n" * 40 + "loud(); loud();\n")
        api, seen = _api()
        quiet = _fn("c", "u.c", 1, "quiet")
        loud = _fn("c", "u.c", 10, "loud")
        loud["line_span"] = 30
        out = _run(tmp_path, capsys, [api, seen, quiet, loud], [_edge(api, seen)])
        assert _names(out["dead_candidates"]) == ["quiet", "loud"]

    def test_the_text_view_lists_roots_with_what_hangs_off_them(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        api, seen = _api()
        helper = _fn("c", "u.c", 1, "helper")
        inner = _fn("c", "u.c", 10, "inner")
        text = _run(
            tmp_path, capsys, [api, seen, helper, inner],
            [_edge(api, seen), _edge(helper, inner)], fmt="text",
        )
        assert "most confident first" in text
        lines = text.splitlines()
        at = next(i for i, line in enumerate(lines) if line.strip().startswith("helper"))
        assert lines[at + 1].strip().startswith("inner")
        assert lines[at + 1].startswith("      ")
