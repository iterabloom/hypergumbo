# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/erlang.py
"""What the Erlang analyzer binds itself and what it reports (ADR-0064, batch 5e).

Erlang names a function by name AND arity, and a module is its file. The
analyzer binds a local call ``f(A, B)`` to the file's own ``f/2``
(``same_module``), and ``?MODULE:f(..)`` / ``m:f(..)`` naming the file's own
module to it as well (``qualified``). Everything else goes out as an
unresolved stub whose callee is spelled ``f/N``, like the symbols, so that the
shared linker's exact key decides between ``f/1`` and ``f/2``:

* a local call the file does not define: no fact; the file's table binds it
  through an ``-import`` or an included header, else it stays open (a BIF);
* ``m:f(..)`` with ``m`` a module of the tree: ``qualifier="m"``, and the
  table maps ``m`` to its one file;
* ``M:f(..)`` / ``?SERVER:f(..)``: a call on a value, which nothing binds;
* ``lists:map(..)``: the synthetic external node it always had.

The first part pins each route at the analyzer; the second runs the whole
pipeline with a NAMESAKE in another module beside each target, in both file
orders, so that a bind by name would show as wrong or as a tie.
"""
from __future__ import annotations

import json
from pathlib import Path

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.import_scope import MODULES_ARE_FILES
from hypergumbo_core.ir import Edge
from hypergumbo_lang_common.erlang import analyze_erlang


def _analyze(root: Path, files: dict[str, str]):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return analyze_erlang(root)


def _calls_of(result, caller: str) -> list[Edge]:
    src = next(s.id for s in result.symbols if s.name == caller)
    return [e for e in result.edges if e.edge_type == "calls" and e.src == src]


def _facts(edge: Edge) -> dict:
    return {k: v for k, v in (edge.meta or {}).items() if k not in ("evidence_lang", "evidence_type")}


# --- the table --------------------------------------------------------------------


def test_every_file_hands_over_a_table_of_files_keyed_like_its_symbols(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"src/a.erl": "-module(a).\n", "src/h.hrl": "-define(X, 1).\n"})
    assert set(result.import_scopes) == {s.path for s in result.symbols} == {"src/a.erl", "src/h.hrl"}
    scope = result.import_scopes["src/a.erl"]
    assert scope.module_kind == MODULES_ARE_FILES
    assert scope.library_names_screened is False


def test_an_import_names_the_function_with_its_arity_in_the_modules_one_file(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "src/util.erl": "-module(util).\n",
        "src/twice.erl": "-module(twice).\n",
        "test/twice.erl": "-module(twice).\n",
        "src/a.erl": "-module(a).\n-import(util, [f/1, g/2]).\n-import(lists, [map/2]).\n"
                     "-import(twice, [t/0]).\n-import(odd, [h/?N]).\n",
    })
    scope = result.import_scopes["src/a.erl"]
    named = {n: (scope.named(n).module, scope.named(n).name) for n in ("f/1", "g/2", "map/2", "t/0")}
    assert named == {
        "f/1": ("src/util.erl", "f/1"), "g/2": ("src/util.erl", "g/2"),
        # A library's module, and a module two files declare (a tie), are
        # recorded under the atom: it names no file, so no namesake is bound.
        "map/2": ("lists", "map/2"), "t/0": ("twice", "t/0"),
    }
    assert scope.named("f") is None and scope.named("h/?N") is None


def test_a_header_beside_the_includer_is_a_wildcard_and_no_other_is(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "src/defs.hrl": "hdr() -> ok.\n",
        "src/lib.hrl": "-define(Y, 2).\n",
        "src/a.erl": '-module(a).\n-include("defs.hrl").\n-include_lib("lib.hrl").\n'
                     '-include_lib("kernel/include/file.hrl").\n-include("$ROOT/x.hrl").\n'
                     '-include("missing.hrl").\n',
    })
    assert result.import_scopes["src/a.erl"].wildcard_modules == ("src/defs.hrl", "src/lib.hrl")


def test_a_second_run_starts_from_an_empty_state(tmp_path: Path) -> None:
    from hypergumbo_lang_common.erlang import ErlangAnalyzer

    analyzer = ErlangAnalyzer()
    first = tmp_path / "one"
    (first / "util.erl").parent.mkdir(parents=True)
    (first / "util.erl").write_text("-module(util).\nf() -> ok.\n")
    analyzer.analyze(first)
    second = tmp_path / "two"
    second.mkdir()
    (second / "a.erl").write_text("-module(a).\ng() -> util:f().\n")
    result = analyzer.analyze(second)
    # util is no module of THIS run: the library's synthetic node, no namespace.
    assert [e.dst for e in result.edges if e.edge_type == "calls"] == ["erlang:util:0-0:f:function"]
    assert result.import_scopes["a.erl"].namespace("util") is None
    assert set(result.import_scopes) == {"a.erl"}


# --- each route at the analyzer ------------------------------------------------------


def test_a_local_call_is_the_files_own_function_of_that_arity_or_a_stub(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"a.erl": (
        "-module(a).\nh(X) -> X.\n"
        "f(X) ->\n    h(X),\n    h(X, X),\n    length(X),\n    h( % a comment is no argument\n      X).\n"
    )})
    edges = _calls_of(result, "f/1")
    assert sorted((e.line, e.dst, e.is_resolved, (e.meta or {}).get("resolved_by")) for e in edges) == [
        (4, "erlang:a.erl:2-2:h/1:function", True, "same_module"),
        (5, "erlang:external:0-0:h/2:unresolved", False, None),
        (6, "erlang:external:0-0:length/1:unresolved", False, None),
        (7, "erlang:a.erl:2-2:h/1:function", True, "same_module"),
    ]
    stub = next(e for e in edges if e.line == 5)
    assert _facts(stub) == {"callee_name": "h/2", "call_construct": "local", "argument_count": 2}


def test_two_definitions_of_one_name_and_arity_are_a_tie(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"a.erl": (
        # The -define in each branch ends the clause run, so the two h/0 are
        # two symbols (tree-sitter parses unpreprocessed source).
        "-module(a).\n-ifdef(T).\n-define(V, 1).\nh() -> 1.\n-else.\n-define(V, 2).\nh() -> 2.\n"
        "-endif.\nf() -> h().\n"
    )})
    assert [(e.dst, e.is_resolved) for e in _calls_of(result, "f/0")] == [
        ("erlang:external:0-0:h/0:unresolved", False),
    ]


def test_a_call_naming_the_files_own_module_is_bound_here(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"a.erl": (
        "-module(a).\nh(X) -> X.\nf(X) ->\n    ?MODULE:h(X),\n    a:h(X),\n    a:missing(X).\n"
    )})
    edges = _calls_of(result, "f/1")
    assert sorted((e.line, e.dst, (e.meta or {}).get("resolved_by")) for e in edges) == [
        (4, "erlang:a.erl:2-2:h/1:function", "qualified"),
        (5, "erlang:a.erl:2-2:h/1:function", "qualified"),
        (6, "erlang:a:0-0:missing/1:unresolved", None),
    ]


def test_a_remote_call_goes_out_with_its_module_and_the_arity_spelled(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "util.erl": "-module(util).\nf(X) -> X.\n",
        "a.erl": "-module(a).\ng(X, M) ->\n    util:f(X),\n    lists:map(X, X),\n"
                 "    M:f(X),\n    ?SERVER:f(X),\n    util:F(X),\n    F(X),\n    (fun f/1)(X).\n",
    })
    edges = _calls_of(result, "g/2")
    assert sorted((e.line, e.dst) for e in edges) == [
        (3, "erlang:util:0-0:f/1:unresolved"),
        (4, "erlang:lists:0-0:map:function"),
        (5, "erlang:external:0-0:f/1:unresolved"),
        (6, "erlang:external:0-0:f/1:unresolved"),
    ]
    by_line = {e.line: _facts(e) for e in edges}
    assert by_line[3] == {
        "callee_name": "f/1", "qualifier": "util", "call_construct": "remote", "argument_count": 1,
    }
    assert by_line[4] == {"call_construct": "remote"}
    # A module that is a value (or another macro) is a call on a receiver:
    # no import and no name may bind it.
    assert by_line[5]["call_construct"] == by_line[6]["call_construct"] == "method"
    assert result.import_scopes["a.erl"].namespace("util") == "util.erl"


def test_a_module_two_files_declare_gets_no_namespace(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "src/util.erl": "-module(util).\nf() -> 1.\n",
        "test/util.erl": "-module(util).\nf() -> 2.\n",
        "a.erl": "-module(a).\ng() -> util:f().\n",
    })
    assert [e.dst for e in _calls_of(result, "g/0")] == ["erlang:util:0-0:f/0:unresolved"]
    assert result.import_scopes["a.erl"].namespace("util") is None


def test_a_callback_beside_the_function_leaves_the_remote_call_to_the_analyzer(
    tmp_path: Path,
) -> None:
    # cowboy_stream declares ``-callback info(..)`` AND ``info/3``: the shared
    # lookup of a function in a file takes the body-less callback for a second
    # candidate, so this one shape stays bound here, on the exact key.
    result = _analyze(tmp_path, {
        "beh.erl": "-module(beh).\n-callback info(term(), term(), term()) -> ok.\n"
                   "-callback only() -> ok.\ninfo(A, B, C) -> {A, B, C}.\n",
        "a.erl": "-module(a).\ng(X) ->\n    beh:info(X, X, X),\n    beh:only().\n",
    })
    edges = _calls_of(result, "g/1")
    assert sorted((e.line, e.dst, (e.meta or {}).get("resolved_by")) for e in edges) == [
        (3, "erlang:beh.erl:4-4:info/3:function", "qualified"),
        (4, "erlang:beh:0-0:only/0:unresolved", None),
    ]


# --- through the whole pipeline, with a namesake beside every target -------------------


def _map(root: Path, files: dict[str, str]) -> tuple[dict[str, dict], list[dict]]:
    for rel, text in files.items():
        path = root / "repo" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    out = root / "out.json"
    run_behavior_map(repo_root=root / "repo", out_path=out, include_sketch_precomputed=False)
    data = json.loads(out.read_text())
    return {n["id"]: n for n in data["nodes"]}, data["edges"]


def _resolved(nodes: dict[str, dict], edges: list[dict]) -> set[tuple]:
    """(caller, target's path and name, mark) of each resolved Erlang call."""
    return {
        (nodes[e["src"]]["name"], f'{nodes[e["dst"]]["path"]}:{nodes[e["dst"]]["name"]}',
         (e.get("meta") or {}).get("resolved_by"))
        for e in edges
        if e["type"] == "calls" and e.get("is_resolved") and e["src"].startswith("erlang:")
    }


_UTIL = "-module(util).\nfmt(X) -> X.\nfmt(X, Y) -> {X, Y}.\nrun(X) -> X.\nreverse(X) -> X.\n"
_DECOY = ("-module(decoy).\nfmt(X) -> X.\nfmt(X, Y) -> {X, Y}.\nrun(X) -> X.\nhelper(X) -> X.\n"
          "length(X) -> X.\nhdr() -> ok.\nonly_here(X) -> X.\n")


def test_an_imported_and_a_qualified_call_reach_util_by_arity_not_a_namesake(
    tmp_path: Path,
) -> None:
    nodes, edges = _map(tmp_path, {
        "src/util.erl": _UTIL, "src/decoy.erl": _DECOY,
        "src/a.erl": "-module(a).\n-import(util, [fmt/1]).\n"
                     "via_import(X) -> fmt(X).\nvia_qual(X) -> util:run(X).\n"
                     "via_arity1(X) -> util:fmt(X).\nvia_arity2(X) -> util:fmt(X, X).\n",
    })
    assert _resolved(nodes, edges) == {
        ("via_import/1", "src/util.erl:fmt/1", "import"),
        # The shared linker marks a bind through a namespace binding of the
        # table ``import``, though the call site wrote the module (reported).
        ("via_qual/1", "src/util.erl:run/1", "import"),
        ("via_arity1/1", "src/util.erl:fmt/1", "import"),
        ("via_arity2/1", "src/util.erl:fmt/2", "import"),
    }


def test_a_call_of_the_callers_own_module_and_its_header_not_a_namesake(tmp_path: Path) -> None:
    nodes, edges = _map(tmp_path, {
        "src/decoy.erl": _DECOY,
        "src/defs.hrl": "hdr() -> ok.\n",
        "src/a.erl": '-module(a).\n-include("defs.hrl").\nhelper(X) -> X.\n'
                     "own(X) -> helper(X).\nvia_header() -> hdr().\nnot_imported(X) -> only_here(X).\n",
    })
    assert _resolved(nodes, edges) == {
        ("own/1", "src/a.erl:helper/1", "same_module"),
        ("via_header/0", "src/defs.hrl:hdr/0", "import"),
    }


def test_a_library_call_and_a_bif_the_tree_also_declares_are_not_bound(tmp_path: Path) -> None:
    nodes, edges = _map(tmp_path, {
        "src/util.erl": _UTIL, "src/decoy.erl": _DECOY,
        "src/a.erl": "-module(a).\nlib(X) -> lists:reverse(X).\nbif(X) -> length(X).\n"
                     "untyped(M, X) -> M:run(X).\n",
    })
    assert _resolved(nodes, edges) == set()


def test_a_module_declared_twice_is_a_tie(tmp_path: Path) -> None:
    nodes, edges = _map(tmp_path, {
        "src/util.erl": _UTIL, "test/util.erl": _UTIL,
        "src/a.erl": "-module(a).\nq(X) -> util:run(X).\n",
    })
    assert _resolved(nodes, edges) == set()
