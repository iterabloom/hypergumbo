# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/elixir.py
"""What the Elixir analyzer binds itself and what it reports (ADR-0064, batch 5e).

A bare call ``f(a)`` is the ENCLOSING module's own ``f`` that takes the count
(``same_module``), never another module of the same file; otherwise it is a
stub with ``argument_count``, and the shared linker binds it through the
file's table of NAMESPACES, which holds the file's ``import`` directives,
alias-expanded, with ``only:`` / ``except:`` honoured. ``Mod.f(a)`` is bound
by the analyzer to the public ``Mod.f`` that takes the count, ``Mod``
alias-expanded first (``qualified``, or ``import`` through an ``alias``); a
miss is a stub with ``qualifier`` = the expanded module.

The first part pins each route at the analyzer; the second runs the whole
pipeline with a NAMESAKE in another module beside each target, in both file
orders, so that a bind by name would show as wrong or as a tie.
"""
from __future__ import annotations

import json
from pathlib import Path

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.import_scope import MODULES_ARE_NAMESPACES
from hypergumbo_core.ir import Edge
from hypergumbo_lang_common.elixir import ElixirAnalyzer, analyze_elixir


def _analyze(root: Path, files: dict[str, str]):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return analyze_elixir(root)


def _calls_of(result, caller: str) -> list[Edge]:
    src = next(s.id for s in result.symbols if s.name == caller)
    return [e for e in result.edges if e.edge_type == "calls" and e.src == src]


def _row(result, caller: str) -> list[tuple]:
    """(dst, mark or the stub's facts) of each call of ``caller``, sorted."""
    by_id = {s.id: s for s in result.symbols}
    out = []
    for e in _calls_of(result, caller):
        if e.is_resolved:
            target = by_id[e.dst]
            out.append((target.name, len(target.meta["parameters"]), e.meta["resolved_by"]))
        else:
            facts = {k: v for k, v in e.meta.items() if k not in ("evidence_lang", "evidence_type")}
            out.append((e.dst, facts))
    return sorted(out, key=str)


# --- the table and the declared names ----------------------------------------------


def test_every_file_hands_over_a_table_of_namespaces_with_its_imports(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "lib/util.ex": "defmodule Util do\n  def a(x), do: x\n  def b(x), do: x\n"
                       "  defp c(x), do: x\n  defmacro m(x), do: x\nend\n",
        "lib/helpers.ex": "defmodule MyApp.Helpers do\n  def h(x), do: x\nend\n",
        "lib/two.ex": "defmodule One do\nend\ndefmodule Two do\nend\n",
        "lib/a.ex": "defmodule A do\n  alias MyApp.Helpers\n  import Helpers\n"
                    "  import Util, except: [a: 1]\n  import Lib, except: [z: 1]\n"
                    "  import Other, only: [f: 1, g: 2]\n  import Mac, only: :macros\nend\n",
    })
    assert set(result.import_scopes) == {s.path for s in result.symbols}
    scope = result.import_scopes["lib/a.ex"]
    assert scope.module_kind == MODULES_ARE_NAMESPACES
    assert scope.own_namespace == "A"
    assert result.import_scopes["lib/two.ex"].own_namespace is None
    assert scope.wildcard_modules == ("MyApp.Helpers", "Lib", "Mac")
    named = {n: (scope.named(n).module, scope.named(n).name) for n in ("b", "m", "f", "g")}
    # ``except:`` of a module of the tree: its public functions and macros but
    # the excluded ones (``a``; ``c`` is private).
    assert named == {"b": ("Util", "b"), "m": ("Util", "m"), "f": ("Other", "f"), "g": ("Other", "g")}
    assert scope.named("a") is None and scope.named("c") is None


def test_declared_names_are_the_full_names_and_the_stable_ids_ignore_them(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"lib/s.ex": (
        "defmodule S do\n  @callback cb(term()) :: term()\n  defstruct [:f]\n  def run(x), do: x\nend\n"
    )})
    assert {(s.kind, s.name, s.qualified_name) for s in result.symbols} == {
        ("module", "S", "S"), ("function", "S.cb", "S.cb"), ("field", "S.f", "S.f"),
        ("function", "S.run", "S.run"),
    }


def test_a_second_run_starts_from_an_empty_state(tmp_path: Path) -> None:
    analyzer = ElixirAnalyzer()
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    (one / "u.ex").write_text("defmodule U do\n  def a(x), do: x\nend\n")
    analyzer.analyze(one)
    (two / "a.ex").write_text("defmodule A do\n  import U, except: [b: 1]\nend\n")
    result = analyzer.analyze(two)
    assert set(result.import_scopes) == {"a.ex"}
    # U is no module of THIS run: an open wildcard, not U's names of the first run.
    assert result.import_scopes["a.ex"].wildcard_modules == ("U",)
    assert result.import_scopes["a.ex"].named("a") is None


# --- bare calls at the analyzer ----------------------------------------------------


_TWO_MODULES = (
    "defmodule A do\n  def helper(x), do: x\n  def f(x, xs) do\n    helper(x)\n    g()\n"
    "    x |> helper\n    x |> helper()\n    helper(x, x)\n    inspect(x)\n    case x do\n      _ -> x\n    end\n"
    "  end\n  defmodule Inner do\n    def h(), do: helper(1)\n  end\nend\n"
    "defmodule B do\n  def helper(x), do: x\n  def g(), do: 2\nend\n"
)


def test_a_bare_call_is_the_enclosing_modules_own_function_never_another_of_the_file(
    tmp_path: Path,
) -> None:
    result = _analyze(tmp_path, {"lib/a.ex": _TWO_MODULES})
    assert sorted(set(map(str, _row(result, "A.f")))) == sorted(map(str, [
        ("A.helper", 1, "same_module"),
        ("elixir:external:0-0:g:unresolved",
         {"callee_name": "g", "call_construct": "function", "argument_count": 0}),
        ("elixir:external:0-0:helper:unresolved",
         {"callee_name": "helper", "call_construct": "function", "argument_count": 2}),
    ]))
    # ``inspect`` (Kernel) and ``case`` (a special form) make no stub; the
    # pipes ``x |> helper`` and ``x |> helper()`` are A.helper/1 too (one edge
    # per caller and target).
    pipes = [e.line for e in _calls_of(result, "A.f") if e.meta.get("call_construct") == "pipe"]
    assert pipes == [6]
    # A nested module does not see its parent's functions.
    assert _row(result, "A.Inner.h") == [
        ("elixir:external:0-0:helper:unresolved",
         {"callee_name": "helper", "call_construct": "function", "argument_count": 1}),
    ]


def test_an_unknown_argument_count_with_two_arities_is_a_tie(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"lib/q.ex": (
        "defmodule Q do\n  def f(a), do: a\n  def f(a, b), do: {a, b}\n"
        "  def g(xs), do: f(unquote_splicing(xs))\nend\n"
    )})
    assert [e.dst for e in _calls_of(result, "Q.g")] == ["elixir:external:0-0:f:unresolved"]


def test_a_stdlib_name_keeps_the_module_its_import_establishes(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"lib/l.ex": (
        "defmodule L do\n  import Logger\n  import Proc, only: [send: 2]\n"
        "  def f(x) do\n    info(x)\n    send(x, x)\n    inspect(x)\n  end\nend\n"
    )})
    stubs = sorted((e.dst, e.dst_ref.module_path, e.meta["argument_count"]) for e in _calls_of(result, "L.f"))
    # A Kernel name makes a stub only where an ``only:`` list names it.
    assert stubs == [
        ("elixir:Logger:0-0:info:unresolved", "Logger", 1),
        ("elixir:Proc:0-0:send:unresolved", "Proc", 2),
    ]


def test_the_enclosing_module_outside_any_module_names_nothing(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"script.exs": "__MODULE__.f(1)\nIO.puts(1)\n"})
    assert [e.dst for e in result.edges if e.edge_type == "calls"] == [
        "elixir:IO:0-0:puts:unresolved",
    ]


# --- dot calls at the analyzer -----------------------------------------------------


_UTIL = ("defmodule Util do\n  def run(x), do: x\n  def two(x), do: x\n  def two(x, y), do: {x, y}\n"
         "  defp priv(x), do: x\nend\n")


def test_a_qualified_call_is_the_public_function_of_that_count_after_the_alias(
    tmp_path: Path,
) -> None:
    result = _analyze(tmp_path, {
        "lib/util.ex": _UTIL,
        "lib/other.ex": "defmodule Other.Util do\n  def run(x), do: x\nend\n",
        "lib/math.ex": "defmodule MyApp.Math do\n  def sq(x), do: x\nend\n",
        "lib/a.ex": "defmodule A do\n  alias Other.Util\n  import MyApp.Math\n  def f(x) do\n"
                    "    Util.run(x)\n    Elixir.Util.two(x)\n    Math.sq(x)\n    :ets.insert(x, x)\n"
                    "    __MODULE__.own(x)\n    Inner.n()\n    m = %{k: 1}\n    m.k\n    x.run(1)\n"
                    "  end\n  def own(x), do: x\n"
                    "  defmodule Inner do\n    def n(), do: 1\n  end\nend\n",
    })
    rows = _row(result, "A.f")
    assert ("Other.Util.run", 1, "import") in rows  # the alias shadows the top-level Util
    assert ("A.own", 1, "qualified") in rows
    assert ("A.Inner.n", 0, "import") in rows  # the nested module's automatic alias
    stubs = {row[0]: row[1] for row in rows if len(row) == 2}
    # ``import MyApp.Math`` aliases nothing: ``Math`` is the top-level module.
    assert stubs["elixir:Math:0-0:sq:unresolved"]["qualifier"] == "Math"
    assert stubs["elixir:ets:0-0:insert:unresolved"]["qualifier"] == ":ets"
    assert stubs["elixir:external:0-0:run:unresolved"]["call_construct"] == "method"
    # ``Elixir.Util`` names no declared module (the Elixir. prefix is not read).
    assert stubs["elixir:Elixir.Util:0-0:two:unresolved"]["argument_count"] == 1
    # ``m.k``: a field read makes nothing.
    assert not any(dst.endswith(":k:unresolved") for dst, *_ in rows)


def test_a_qualified_call_binds_by_count_and_never_a_private_function(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "lib/util.ex": _UTIL,
        "lib/a.ex": "defmodule A do\n  def f(x) do\n    Util.two(x)\n    Util.two(x, x)\n"
                    "    Util.priv(x)\n    Util.run(x, x)\n    g = &Util.two/2\n    g\n  end\nend\n",
    })
    rows = _row(result, "A.f")
    assert ("Util.two", 1, "qualified") in rows and ("Util.two", 2, "qualified") in rows
    stubs = [row[0] for row in rows if len(row) == 2]
    assert stubs == ["elixir:Util:0-0:priv:unresolved", "elixir:Util:0-0:run:unresolved"]
    capture = [e for e in _calls_of(result, "A.f") if e.line == 7]
    assert [(e.is_resolved, e.dst.split(":")[1]) for e in capture] == [(True, "lib/util.ex")]


def test_a_module_two_files_declare_is_the_callers_own_file_or_a_stub(tmp_path: Path) -> None:
    twice = "defmodule Dup do\n  def d(x), do: x\nend\n"
    result = _analyze(tmp_path, {
        "lib/dup.ex": twice + "defmodule Local do\n  def f(x), do: Dup.d(x)\nend\n",
        "test/support/dup.ex": twice,
        "lib/a.ex": "defmodule A do\n  def f(x), do: Dup.d(x)\nend\n",
    })
    own = _calls_of(result, "Local.f")
    assert [(e.is_resolved, e.dst.split(":")[1]) for e in own] == [(True, "lib/dup.ex")]
    assert [e.dst for e in _calls_of(result, "A.f")] == ["elixir:Dup:0-0:d:unresolved"]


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
    """(caller, target and its arity, mark) of each resolved Elixir call."""
    return {
        (nodes[e["src"]]["name"],
         f'{nodes[e["dst"]]["name"]}/{len((nodes[e["dst"]].get("meta") or {}).get("parameters") or [])}',
         (e.get("meta") or {}).get("resolved_by"))
        for e in edges
        if e["type"] == "calls" and e.get("is_resolved") and e["src"].startswith("elixir:")
    }


_DECOY = ("defmodule Decoy do\n  def fmt(x), do: x\n  def run(x), do: x\n  def b(x), do: x\n"
          "  def c(x), do: x\n  def info(x), do: x\n  def inspect(x), do: x\n  def helper(x), do: x\nend\n")


def test_imports_alias_expanded_with_only_and_except_reach_the_module_not_a_namesake(
    tmp_path: Path,
) -> None:
    nodes, edges = _map(tmp_path, {
        "lib/decoy.ex": _DECOY,
        "lib/helpers.ex": "defmodule MyApp.Helpers do\n  def fmt(x), do: x\n  def fmt(x, y), do: {x, y}\nend\n",
        "lib/util.ex": "defmodule Util do\n  def a(x), do: x\n  def b(x), do: x\nend\n"
                       "defmodule Util2 do\n  def c(x), do: x\n  def d(x), do: x\nend\n",
        "lib/a.ex": "defmodule A do\n  alias MyApp.Helpers\n  import Helpers\n  import Util, only: [a: 1]\n"
                    "  import Util2, except: [c: 1]\n"
                    "  def via_alias(x), do: fmt(x, x)\n  def via_only(x), do: a(x)\n"
                    "  def only_excludes(x), do: b(x)\n  def via_except(x), do: d(x)\n"
                    "  def except_excludes(x), do: c(x)\n  def via_pipe(x), do: x |> fmt\nend\n",
    })
    assert _resolved(nodes, edges) == {
        ("A.via_alias", "MyApp.Helpers.fmt/2", "import"),
        ("A.via_only", "Util.a/1", "import"),
        ("A.via_except", "Util2.d/1", "import"),
        ("A.via_pipe", "MyApp.Helpers.fmt/1", "import"),
    }


def test_the_callers_own_module_and_a_qualified_call_not_a_namesake(tmp_path: Path) -> None:
    nodes, edges = _map(tmp_path, {
        "lib/decoy.ex": _DECOY,
        "lib/util.ex": "defmodule Util do\n  def run(x), do: x\nend\n",
        "lib/a.ex": "defmodule A do\n  def helper(x), do: x\n  def own(x), do: helper(x)\n"
                    "  def qual(x), do: Util.run(x)\nend\n"
                    "defmodule B do\n  def helper(x), do: x\n  def other(x), do: helper(x)\nend\n",
    })
    assert _resolved(nodes, edges) == {
        ("A.own", "A.helper/1", "same_module"),
        ("A.qual", "Util.run/1", "qualified"),
        ("B.other", "B.helper/1", "same_module"),
    }


def test_a_library_call_a_kernel_name_and_a_value_receiver_are_not_bound(tmp_path: Path) -> None:
    nodes, edges = _map(tmp_path, {
        "lib/decoy.ex": _DECOY,
        "lib/a.ex": "defmodule A do\n  require Logger\n  def lib(x), do: Logger.info(x)\n"
                    "  def kernel(x), do: inspect(x)\n  def value(m, x), do: m.run(x)\n"
                    "  def undefined(x), do: helper(x)\nend\n",
    })
    assert _resolved(nodes, edges) == set()
