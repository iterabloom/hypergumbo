# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/r_lang.py
"""What the R analyzer binds itself, and what it hands the shared pass (ADR-0064).

The analyzer binds a bare call where R's scoping places it in what the
analyzer has in hand: a function defined in an enclosing function
(``lexical_scope``), at the top of the caller's own file (``same_file``), or
in the one other file of the caller's package ``R/`` directory that defines
it (``same_module``). Every other call is emitted unresolved, with the facts
it has (``qualifier`` for ``pkg::f``, ``call_construct="method"`` for
``obj$m()``), and each file hands over a table of FILES whose modules are
files and the package's ``R/`` directory: what it ``source``s, the exports
of the tree's packages it attaches, its own package as a namespace binding,
and for a testthat file its helpers and its package's namespace.

The first half pins what the analyzer emits, route by route. The second half
runs the whole pipeline for the cases the shared pass exists for, each with a
namesake in another directory that a bind by name would reach, in two
layouts: the namesakes' directory sorting first and last.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.analyze.base import AnalysisResult, make_file_id
from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.import_scope import MODULES_ARE_FILES
from hypergumbo_core.ir import Edge
from hypergumbo_lang_common.r_lang import (
    _RTree,
    _first_argument_name,
    _namespace_exports,
    _sourced_paths,
    analyze_r_files,
)


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _analyze(tmp_path: Path, files: dict[str, str]) -> AnalysisResult:
    return analyze_r_files(_write(tmp_path, files))


def _calls(result: AnalysisResult, caller: str, path: str | None = None) -> list[Edge]:
    """The ``calls`` edges from the function named ``caller`` (of ``path``)."""
    src = next(
        s.id for s in result.symbols
        if s.name == caller and (path is None or s.path == path)
    )
    return [e for e in result.edges if e.edge_type == "calls" and e.src == src]


def _one(edges: list[Edge], callee: str) -> Edge:
    found = [
        e for e in edges
        if (e.meta or {}).get("callee_name", e.dst.split(":")[-2]) == callee
        or (e.is_resolved and e.dst.split(":")[-2] == callee)
    ]
    assert len(found) == 1, (callee, [(e.dst, e.meta) for e in edges])
    return found[0]


def _target(result: AnalysisResult, edge: Edge) -> tuple[str, str]:
    assert edge.is_resolved, (edge.dst, edge.meta)
    sym = next(s for s in result.symbols if s.id == edge.dst)
    return sym.path, sym.name


_FACTS = ("qualifier", "call_construct", "receiver_type_hint", "stdlib_member_name")


def _facts(edge: Edge) -> dict[str, Any]:
    assert not edge.is_resolved, edge.dst
    meta = edge.meta or {}
    return {k: meta[k] for k in _FACTS if k in meta}


_PKG = {
    "pkgA/DESCRIPTION": "Package: pkgA\nVersion: 0.1\n",
    "pkgA/NAMESPACE": "export(api)\n",
}


# ------------------------------------------------- bare calls the analyzer binds

def test_a_function_defined_in_the_enclosing_function_is_lexical(tmp_path: Path) -> None:
    """``inner`` defined in ``outer``'s body is what ``inner()`` there calls,
    whatever the file's top level or another function defines."""
    result = _analyze(tmp_path, {"x.R": (
        "inner <- function() 0\n"
        "outer <- function() {\n  inner <- function() 1\n  inner()\n}\n"
        "other <- function() { inner <- function() 2 }\n"
    )})
    edge = _one(_calls(result, "outer"), "inner")
    assert edge.meta["resolved_by"] == "lexical_scope"
    assert edge.dst.split(":")[-3] == "3-3"


def test_a_call_inside_an_inner_function_sees_its_definers_functions(tmp_path: Path) -> None:
    """A call in a function nested below the definer runs after the definer
    has bound the name, wherever the definition stands in its body."""
    result = _analyze(tmp_path, {"x.R": (
        "outer <- function() {\n  run <- function() helper()\n"
        "  helper <- function() 1\n  run()\n}\n"
    )})
    edge = _one(_calls(result, "run"), "helper")
    assert edge.meta["resolved_by"] == "lexical_scope"


def test_two_definitions_where_the_inner_function_runs_later_are_undecided(
    tmp_path: Path,
) -> None:
    """Which of two definitions an inner function sees depends on when it is
    called: reported, not bound."""
    result = _analyze(tmp_path, {"x.R": (
        "outer <- function() {\n  helper <- function() 1\n"
        "  run <- function() helper()\n  helper <- function() 2\n  run()\n}\n"
    )})
    assert _facts(_one(_calls(result, "run"), "helper")) == {}


def test_a_parameter_or_local_value_of_the_name_is_reported_not_bound(tmp_path: Path) -> None:
    """R skips a binding that holds no function in call position, so a
    parameter or local of the name leaves two candidates: the call is
    reported with no facts, though the file defines a function of the name.
    An assignment binds after its right side: ``x <- x(1)`` calls the
    file's ``x``."""
    result = _analyze(tmp_path, {"x.R": (
        "cb <- function() 0\nf <- function() 0\ng <- function() 0\nx <- function(v) v\n"
        "uses_param <- function(cb) cb()\n"
        "uses_local <- function(p) {\n  f <- p$func\n  f()\n}\n"
        "uses_loop <- function(gs) for (g in gs) g()\n"
        "rebinds <- function() {\n  x <- x(1)\n  x\n}\n"
    )})
    for caller, callee in (("uses_param", "cb"), ("uses_local", "f"), ("uses_loop", "g")):
        assert _facts(_one(_calls(result, caller), callee)) == {}
    assert _one(_calls(result, "rebinds"), "x").meta["resolved_by"] == "same_file"


def test_the_callers_own_file_is_asked_before_its_package(tmp_path: Path) -> None:
    """In a package's ``R/``: the file's own definition, then the one other
    file of the directory that defines the name (``same_module``)."""
    result = _analyze(tmp_path, {
        **_PKG,
        "pkgA/R/a.R": "helper <- function() 1\napi <- function() { helper(); sibling() }\n",
        "pkgA/R/b.R": "sibling <- function() 1\nhelper <- function() 2\n",
        "pkgB/R/c.R": "sibling <- function() 3\n",
    })
    calls = _calls(result, "api")
    own = _one(calls, "helper")
    assert own.meta["resolved_by"] == "same_file"
    assert _target(result, own) == ("pkgA/R/a.R", "helper")
    package = _one(calls, "sibling")
    assert package.meta["resolved_by"] == "same_module"
    assert _target(result, package) == ("pkgA/R/b.R", "sibling")


def test_a_definition_inside_an_anonymous_function_is_not_the_files(tmp_path: Path) -> None:
    """``setMethod("m", "C", function(x) { func <- function() 1; func() })``:
    ``func`` is local to the anonymous function. A call there is lexical; a
    call of ``func`` elsewhere in the file or the package is not bound to it."""
    result = _analyze(tmp_path, {
        **_PKG,
        "pkgA/R/a.R": (
            "setMethod('m', 'C', function(x) {\n  func <- function() 1\n  func()\n})\n"
            "caller <- function() func()\n"
        ),
        "pkgA/R/b.R": "other <- function() func()\n",
    })
    inside = [e for e in result.edges if e.edge_type == "calls" and e.line == 3]
    assert [e.meta["resolved_by"] for e in inside] == ["lexical_scope"]
    assert _facts(_one(_calls(result, "caller"), "func")) == {}
    assert _facts(_one(_calls(result, "other"), "func")) == {}


def test_a_name_two_files_of_the_package_define_is_reported(tmp_path: Path) -> None:
    """Two files of one ``R/`` directory: which one the namespace keeps is
    the collation order's, which the analyzer does not read."""
    result = _analyze(tmp_path, {
        **_PKG,
        "pkgA/R/a.R": "api <- function() twice()\n",
        "pkgA/R/b.R": "twice <- function() 1\n",
        "pkgA/R/c.R": "twice <- function() 2\n",
    })
    assert _facts(_one(_calls(result, "api"), "twice")) == {}


def test_a_package_files_redefinition_binds_the_last(tmp_path: Path) -> None:
    """A package's files are sourced whole before its functions run, so the
    last top-level definition is the one; a script's function may run
    between two definitions and is reported."""
    text = "run <- function() 1\ncaller <- function() run()\nrun <- function() 2\n"
    result = _analyze(tmp_path, {**_PKG, "pkgA/R/a.R": text, "script.R": text})
    in_package = _one(_calls(result, "caller", "pkgA/R/a.R"), "run")
    assert in_package.meta["resolved_by"] == "same_file"
    assert in_package.dst.split(":")[-3] == "3-3"
    assert _facts(_one(_calls(result, "caller", "script.R"), "run")) == {}


def test_a_call_at_the_top_of_a_script_sees_what_is_defined_above_it(tmp_path: Path) -> None:
    """A top-level call runs as the file is read: a definition below it is
    not yet bound. Its caller is the file."""
    result = _analyze(tmp_path, {"main.R": (
        "early()\nearly <- function() 1\nearly()\n"
    )})
    file_id = make_file_id("r", "main.R")
    top = sorted(
        (e for e in result.edges if e.edge_type == "calls" and e.src == file_id),
        key=lambda e: e.line,
    )
    assert [(e.line, e.is_resolved) for e in top] == [(1, False), (3, True)]
    assert top[1].meta["resolved_by"] == "same_file"


# ------------------------------------------------------------ reported calls

def test_a_qualified_call_carries_its_package(tmp_path: Path) -> None:
    """``pkg::f`` and ``pkg:::f``: the package as written is the qualifier,
    and still the module slot of the stand-in (the dst is the one it was)."""
    result = _analyze(tmp_path, {"x.R": (
        "filter <- function(d) d\n"
        "caller <- function(df) {\n  dplyr::filter(df)\n  SparkR:::callJ(1)\n}\n"
    )})
    calls = _calls(result, "caller")
    filt = _one(calls, "filter")
    assert _facts(filt) == {"qualifier": "dplyr"}
    assert filt.dst == "r:dplyr:0-0:filter:unresolved"
    assert filt.dst_ref is not None and filt.dst_ref.module_path == "dplyr"
    assert _facts(_one(calls, "callJ")) == {"qualifier": "SparkR"}


def test_a_call_on_a_receiver_is_reported_untyped(tmp_path: Path) -> None:
    """``obj$m()`` / ``obj@m()`` / ``pkg::Obj$new()``: a call on a receiver
    the analyzer does not type. A callee that is itself a call names
    nothing and makes nothing."""
    result = _analyze(tmp_path, {"x.R": (
        "run <- function() 0\n"
        "caller <- function(o) {\n  o$run(1)\n  o@slot()\n  pkg::Obj$new()\n  get()$run()\n}\n"
    )})
    calls = _calls(result, "caller")
    runs = [e for e in calls if (e.meta or {}).get("callee_name") == "run"]
    assert [_facts(e) for e in runs] == [{"call_construct": "method"}]
    assert _facts(_one(calls, "slot")) == {"call_construct": "method"}
    assert _facts(_one(calls, "new")) == {"call_construct": "method"}


def test_library_require_and_source_make_no_call_edge(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"x.R": (
        "f <- function() {\n  library(a)\n  base::require(b)\n  source('y.R')\n}\n"
    )})
    assert _calls(result, "f") == []


# ------------------------------------------------------------------ the table

def test_every_file_hands_over_a_table_of_files(tmp_path: Path) -> None:
    """One table per file, empty when it binds nothing; a package's code
    file names its ``R/`` directory as its own and its package as a
    namespace binding."""
    result = _analyze(tmp_path, {
        **_PKG,
        "pkgA/R/a.R": "api <- function() 1\n",
        "loose.R": "x <- 1\n",
    })
    assert set(result.import_scopes) == {"pkgA/R/a.R", "loose.R"}
    code = result.import_scopes["pkgA/R/a.R"]
    assert code.module_kind == MODULES_ARE_FILES
    assert code.own_namespace == "pkgA/R/"
    assert code.namespace("pkgA") == "pkgA/R/"
    assert code.library_names_screened is False
    loose = result.import_scopes["loose.R"]
    assert loose.own_namespace is None and loose.namespace("pkgA") is None


def test_sourced_files_come_before_attached_packages(tmp_path: Path) -> None:
    """``source`` puts the file's functions in the global environment, which
    is searched before the packages ``library`` attaches; of two packages,
    the one attached last is searched first. A package of no tree directory
    is a library and is not recorded."""
    result = _analyze(tmp_path, {
        **_PKG,
        "pkgA/R/a.R": "api <- function() 1\nhidden <- function() 1\n",
        "pkgB/DESCRIPTION": "Package: pkgB\n",
        "pkgB/NAMESPACE": "exportPattern(\"^[[:alpha:]]+\")\n",
        "pkgB/R/b.R": "api <- function() 2\nonly_b <- function() 2\n.private <- function() 2\n",
        "scripts/tools.R": "tool <- function() 1\napi <- function() 3\n",
        "scripts/main.R": (
            "library(pkgB)\nlibrary(pkgA)\nlibrary(dplyr)\nsource('tools.R')\nsource(dynamic)\n"
        ),
    })
    scope = result.import_scopes["scripts/main.R"]
    assert scope.named("tool").module == "scripts/tools.R"
    assert scope.named("api").module == "scripts/tools.R"
    assert scope.named("only_b").module == "pkgB/R/"
    assert scope.named("hidden") is None and scope.named(".private") is None


def test_a_package_attached_last_is_searched_first(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        **_PKG,
        "pkgA/R/a.R": "api <- function() 1\n",
        "pkgB/DESCRIPTION": "Package: pkgB\n",
        "pkgB/NAMESPACE": "export(api)\n",
        "pkgB/R/b.R": "api <- function() 2\n",
        "main.R": "library(pkgB)\nlibrary(pkgA)\n",
    })
    assert result.import_scopes["main.R"].named("api").module == "pkgA/R/"


def test_a_test_sees_its_helpers_then_its_packages_namespace(tmp_path: Path) -> None:
    """A testthat file (a subdirectory of the package's ``tests/``): the
    directory's ``helper*.R`` functions, then every function of the
    package's ``R/``. A script directly in ``tests/`` is a plain script."""
    result = _analyze(tmp_path, {
        **_PKG,
        "pkgA/R/a.R": "api <- function() 1\n",
        "pkgA/tests/testthat/helper-db.R": "make_db <- function() 1\n",
        "pkgA/tests/testthat/helpers.R": "make_db <- function() 2\n",
        "pkgA/tests/testthat/test-a.R": "x <- 1\n",
        "pkgA/tests/testthat.R": "library(pkgA)\n",
    })
    test = result.import_scopes["pkgA/tests/testthat/test-a.R"]
    assert test.named("make_db").module == "pkgA/tests/testthat/helper-db.R"
    assert test.wildcard_modules == ("pkgA/R/",)
    runner = result.import_scopes["pkgA/tests/testthat.R"]
    assert runner.wildcard_modules == () and runner.named("api").module == "pkgA/R/"


def test_two_packages_of_one_name_bind_neither(tmp_path: Path) -> None:
    """``library(pkg)`` where two DESCRIPTIONs give the name: not recorded. A
    DESCRIPTION with no ``Package:`` field is no package."""
    result = _analyze(tmp_path, {
        "one/DESCRIPTION": "Package: dup\n",
        "one/R/a.R": "f <- function() 1\n",
        "two/DESCRIPTION": "Package: dup\n",
        "two/R/b.R": "f <- function() 2\n",
        "three/DESCRIPTION": "Title: none\n",
        "three/R/c.R": "g <- function() 3\n",
        "main.R": "library(dup)\n",
    })
    assert result.import_scopes["main.R"].named("f") is None
    assert result.import_scopes["three/R/c.R"].own_namespace is None


def test_namespace_exports_reads_export_and_export_pattern() -> None:
    from tree_sitter_language_pack import get_parser

    parser = get_parser("r")
    names, patterns = _namespace_exports(parser, (
        b'export(a, "b.c", `d`)\nexportPattern("^[[:upper:]]")\nexportPattern("(")\n'
        b'S3method(print, foo)\nexport(f(x))\nimportFrom(pkg, g)\n'
    ))
    assert names == {"a", "b.c", "d"}
    assert [p.pattern for p in patterns] == ["^[A-Z]"]


def test_first_argument_and_sourced_paths() -> None:
    from tree_sitter_language_pack import get_parser

    parser = get_parser("r")
    source = (
        b"library(pkg = x)\nlibrary()\nlibrary(f(x))\nsource('a.R')\nsource('b.txt')\n"
        b"g <- function() source('c.R')\n"
    )
    root = parser.parse(source).root_node
    calls = [n for n in root.children if n.type == "call"]
    assert [_first_argument_name(c, source) for c in calls[:4]] == [None, None, None, "a.R"]
    assert _sourced_paths(root, source) == ["a.R"]


def test_a_sourced_path_is_relative_to_the_file_then_the_root(tmp_path: Path) -> None:
    tree = _RTree.__new__(_RTree)
    tree.files = {"s/a.R", "lib/b.R"}
    assert tree.sourced_file("s/main.R", "a.R") == "s/a.R"
    assert tree.sourced_file("s/main.R", "lib/b.R") == "lib/b.R"
    assert tree.sourced_file("s/main.R", "../lib/b.R") == "lib/b.R"
    assert tree.sourced_file("s/main.R", "none.R") is None


def test_a_package_at_the_root_of_the_tree(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "DESCRIPTION": "Package: rootpkg\n",
        "R/a.R": "api <- function() other()\n",
        "R/b.R": "other <- function() 1\n",
    })
    assert result.import_scopes["R/a.R"].own_namespace == "R/"
    assert _one(_calls(result, "api"), "other").meta["resolved_by"] == "same_module"


# ------------------------------------------------ through the whole pipeline

_PROGRAM = {
    "pkgA/DESCRIPTION": "Package: pkgA\nVersion: 0.1\n",
    "pkgA/NAMESPACE": "export(api)\n",
    "pkgA/R/a.R": (
        "helper <- function(x) x\n"
        "api <- function(x) helper(x)\n"
        "util_call <- function() sibling()\n"
        "q <- function() pkgA::sibling()\n"
        "lib <- function(df) dplyr::filter(df)\n"
        "med <- function(x) median(x)\n"
        "obj <- function(o) o$run()\n"
    ),
    "pkgA/R/b.R": "sibling <- function() 1\n",
    "pkgA/tests/testthat/test-a.R": "test_that('x', { expect_equal(sibling(), 1) })\n",
    "scripts/main.R": (
        "library(pkgA)\nsource('tools.R')\n"
        "go <- function() {\n  api(1)\n  tool()\n  helper(2)\n}\n"
    ),
    "scripts/tools.R": "tool <- function() 1\n",
}
_NAMESAKES = (
    "helper <- function(x) 0\nsibling <- function() 0\nmedian <- function(x) 0\n"
    "run <- function() 0\ntool <- function() 0\napi <- function(x) 0\nfilter <- function(d) d\n"
)


def _pipeline(tmp_path: Path, namesakes_dir: str) -> dict[str, Any]:
    repo = _write(tmp_path / "repo", {**_PROGRAM, f"{namesakes_dir}/other.R": _NAMESAKES})
    out = tmp_path / "out.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _reached(data: dict[str, Any], caller_path: str, caller: str | None, callee: str) -> set[tuple[str, str | None]]:
    """``(path:name, resolved_by)`` of what the calls of ``callee`` from the
    caller reach (``unresolved`` for a stub)."""
    nodes = {n["id"]: n for n in data["nodes"]}
    out: set[tuple[str, str | None]] = set()
    for e in data["edges"]:
        meta = e.get("meta") or {}
        src = nodes.get(e["src"]) or {}
        if e["type"] != "calls" or meta.get("superseded_by") or src.get("path") != caller_path:
            continue
        if (caller is None) != (src.get("kind") == "file") or (caller and src.get("name") != caller):
            continue
        dst = nodes.get(e["dst"]) or {}
        if (dst.get("name") if e.get("is_resolved") else meta.get("callee_name")) != callee:
            continue
        out.add((f"{dst['path']}:{dst['name']}" if e.get("is_resolved") else "unresolved",
                 meta.get("resolved_by")))
    return out


@pytest.mark.parametrize("namesakes_dir", ["aaa", "zzz"])
def test_each_call_reaches_its_own_declaration_or_nothing(tmp_path: Path, namesakes_dir: str) -> None:
    """A namesake of every callee sits in another directory, sorting before
    (``aaa``) or after (``zzz``) the program: a bind by name reaches it or
    depends on the order; R's scoping reaches neither."""
    data = _pipeline(tmp_path, namesakes_dir)
    assert _reached(data, "pkgA/R/a.R", "api", "helper") == {("pkgA/R/a.R:helper", "same_file")}
    assert _reached(data, "pkgA/R/a.R", "util_call", "sibling") == {("pkgA/R/b.R:sibling", "same_module")}
    # a qualified call of the caller's own package, through the table
    assert _reached(data, "pkgA/R/a.R", "q", "sibling") == {("pkgA/R/b.R:sibling", "import")}
    # a library's qualified call, and a library name the tree declares
    assert _reached(data, "pkgA/R/a.R", "lib", "filter") == {("unresolved", None)}
    assert _reached(data, "pkgA/R/a.R", "med", "median") == {("unresolved", None)}
    # an untyped receiver
    assert _reached(data, "pkgA/R/a.R", "obj", "run") == {("unresolved", None)}
    # through an import: an attached package's export, a sourced file
    assert _reached(data, "scripts/main.R", "go", "api") == {("pkgA/R/a.R:api", "import")}
    assert _reached(data, "scripts/main.R", "go", "tool") == {("scripts/tools.R:tool", "import")}
    # a package function it does not export
    assert _reached(data, "scripts/main.R", "go", "helper") == {("unresolved", None)}
    # a testthat file sees its package's namespace
    assert _reached(data, "pkgA/tests/testthat/test-a.R", None, "sibling") == {
        ("pkgA/R/b.R:sibling", "import")}
