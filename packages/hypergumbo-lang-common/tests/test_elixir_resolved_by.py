# SPDX-License-Identifier: AGPL-3.0-or-later
"""``resolved_by`` on Elixir's call edges (audit 0030, WI-hirol; ADR-0064).

One fixture per route of the ANALYZER:

* a bare call (or a pipe) the ENCLOSING module defines is ``same_module``
  (never another module of the same file);
* a bare call (or a pipe) the module does not define is no longer the
  analyzer's: it goes out as a stub, and the shared linker binds it through
  the file's ``import`` table (``import``; test_elixir_call_facts.py);
* ``Util.util_fn()`` found under the module the call site writes is
  ``qualified``; ``Svc.call()`` whose ``Svc`` an ``alias`` directive expands
  is ``import``.
"""
from pathlib import Path

from hypergumbo_core.ir import make_pass_id
from hypergumbo_lang_common.elixir import (
    _analyzer,
    _extract_edges_from_tree,
    _extract_symbols_from_tree,
    analyze_elixir,
)


def _edge(result_edges, src: str, dst: str):
    found = [
        e for e in result_edges
        if e.edge_type == "calls" and f":{src}:" in e.src and f":{dst}:" in e.dst
    ]
    assert len(found) == 1, f"calls {src} -> {dst}: {len(found)} edge(s)"
    return found[0]


def test_elixir_routes(tmp_path: Path) -> None:
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "util.ex").write_text("defmodule Util do\n  def util_fn(x), do: x\nend\n")
    (lib / "svc.ex").write_text("defmodule MyApp.Svc do\n  def call(x), do: x\nend\n")
    (lib / "a.ex").write_text(
        "defmodule A do\n"
        "  import Util\n"
        "  alias MyApp.Svc\n\n"
        "  def run(x), do: helper(x)\n"
        "  def helper(x), do: x\n"
        "  def go(x), do: util_fn(x)\n"
        "  def p(x), do: x |> helper\n"
        "  def q(x), do: x |> util_fn\n"
        "  def r(x), do: Util.util_fn(x)\n"
        "  def s(x), do: Svc.call(x)\n"
        "end\n"
    )
    edges = analyze_elixir(tmp_path).edges
    assert _edge(edges, "A.run", "A.helper").meta["resolved_by"] == "same_module"
    assert not _edge(edges, "A.go", "util_fn").is_resolved
    assert _edge(edges, "A.p", "A.helper").meta["resolved_by"] == "same_module"
    assert not _edge(edges, "A.q", "util_fn").is_resolved
    assert _edge(edges, "A.r", "Util.util_fn").meta["resolved_by"] == "qualified"
    assert _edge(edges, "A.s", "MyApp.Svc.call").meta["resolved_by"] == "import"


def test_no_route_of_the_extractor_is_a_name_lookup() -> None:
    """The extractor called directly, with the run's table of full names and
    no import: a bare call the module does not define is a stub, whatever
    function of that name the run holds (it was a ``name`` bind before
    ADR-0064)."""
    util_src = b"defmodule Util do\n  def util_fn(x), do: x\nend\n"
    a_src = b"defmodule A do\n  def go(x), do: util_fn(x)\n  def q(x), do: x |> util_fn\nend\n"
    parser = _analyzer._create_parser()
    run_id = make_pass_id("elixir-test")
    util_syms, _, _ = _extract_symbols_from_tree(parser.parse(util_src), util_src, "util.ex", run_id)
    a_tree = parser.parse(a_src)
    a_syms, _, _ = _extract_symbols_from_tree(a_tree, a_src, "a.ex", run_id)
    declared: dict = {}
    for sym in [*util_syms, *a_syms]:
        declared.setdefault(sym.name, []).append(sym)
    edges = _extract_edges_from_tree(
        a_tree, a_src, "a.ex", a_syms, declared, run_id,
        imported_modules=set(), import_only_bindings={},
    )
    assert [(e.dst, e.is_resolved) for e in edges if e.edge_type == "calls"] == [
        ("elixir:external:0-0:util_fn:unresolved", False),
        ("elixir:external:0-0:util_fn:unresolved", False),
    ]
