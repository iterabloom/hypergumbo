# SPDX-License-Identifier: AGPL-3.0-or-later
"""Clojure, Dart, Elixir, Erlang, F# and OCaml give the same output with
their passes run in forked workers as in one process: each worker's Pass-1
state merges in file order, and each file's Pass-2 effects come back to the
run. The forked runs here are in this process, so the merges are measured;
a worker's fresh state is checked directly."""
from __future__ import annotations

from pathlib import Path
import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_common.clojure import ClojureAnalyzer
from hypergumbo_lang_common.dart import DartAnalyzer
from hypergumbo_lang_common.elixir import ElixirAnalyzer
from hypergumbo_lang_common.erlang import ErlangAnalyzer
from hypergumbo_lang_common.fsharp import FsharpAnalyzer
from hypergumbo_lang_common.ocaml import OcamlAnalyzer

FIXTURES: dict[type, dict[str, str]] = {
    ClojureAnalyzer: {
        "src/app/core.clj": "(ns app.core (:require [app.util :as u]))\n(defn run [] (u/twice 2))\n",
        "src/app/util.clj": "(ns app.util)\n(defn twice [x] (* 2 x))\n",
        "src/app/other.clj": "(ns app.util)\n(defn half [x] (/ x 2))\n",
        "script.bb": "(ns script)\n(defn -main [] 1)\n"
                     "(when (= *file* (System/getProperty \"babashka.file\")) (-main))\n",
    },
    DartAnalyzer: {
        "lib/shape.dart": "abstract class Shape { double area(); }\n",
        "lib/square.dart": "import 'shape.dart';\nclass Square extends Shape {\n"
                           "  double side = 1;\n  double area() => side * side;\n}\n",
        "lib/main.dart": "import 'square.dart';\nvoid main() { print(Square().area()); }\n",
        "lib/part.dart": "part of 'main.dart';\nvoid helper() {}\n",
    },
    ElixirAnalyzer: {
        "lib/shape.ex": "defprotocol Shape do\n  def area(s)\nend\n",
        "lib/web.ex": "defmodule AppWeb do\n  defmacro __using__(_) do\n"
                      "    quote do\n      use Phoenix.Controller\n    end\n  end\nend\n",
        "lib/page.ex": "defmodule AppWeb.PageController do\n  use AppWeb\n"
                       "  def index(conn, _p), do: render(conn, :index)\nend\n",
        "lib/router.ex": "defmodule AppWeb.Router do\n  use Phoenix.Router\n"
                         "  get \"/\", AppWeb.PageController, :index\nend\n",
        "lib/square.ex": "defmodule Square do\n  defstruct side: 1\nend\n"
                         "defimpl Shape, for: Square do\n  def area(s), do: s.side * s.side\nend\n",
    },
    ErlangAnalyzer: {
        "src/shape.erl": "-module(shape).\n-callback area(term()) -> number().\n",
        "src/square.erl": "-module(square).\n-behaviour(shape).\n-export([area/1]).\n"
                          "area(S) -> S * S.\n",
        "src/main.erl": "-module(main).\n-export([run/0]).\nrun() -> square:area(2).\n",
    },
    FsharpAnalyzer: {
        "src/Shape.fs": "module Geo.Shape\ntype Square(side: float) =\n"
                        "    member this.Area() = side * side\n",
        "src/Lib.fs": "module Geo.Lib\nopen Geo.Shape\nlet area (s: Square) = s.Area()\n",
        "src/Main.fs": "module Main\nopen Geo.Lib\nlet run () = area (Geo.Shape.Square(2.0))\n",
    },
    OcamlAnalyzer: {
        "lib/util.ml": "let twice x = 2 * x\n",
        "lib/main.ml": "open Util\nlet run () = twice 2\n",
        "bin/app.ml": "let () = print_int (Util.twice 3)\n",
    },
}


@pytest.mark.parametrize("cls", list(FIXTURES), ids=lambda c: c.__name__)
def test_forked_passes_give_the_serial_output(
    cls: type, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FIXTURES[cls].items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setattr(forked_workers, "stats", {"workers": 0, "failed": 0})
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    serial = output_of(cls().analyze(tmp_path))
    assert serial["symbols"]
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert output_of(cls().analyze(tmp_path)) == serial
    assert forked_workers.stats["workers"] >= 4 and forked_workers.stats["failed"] == 0


def test_elixir_marks_adopted_modules_in_a_forked_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A module's adopted modules, written in Pass 2, survive the worker."""
    for rel, text in FIXTURES[ElixirAnalyzer].items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "3")
    result = ElixirAnalyzer().analyze(tmp_path)
    router = next(s for s in result.symbols if s.name == "AppWeb.Router" and s.kind == "module")
    assert router.meta is not None and "Phoenix.Router" in router.meta["adopted_modules"]
    assert any(s.name.startswith("GET ") for s in result.symbols)


def test_a_worker_starts_from_empty_state_on_self() -> None:
    clojure = ClojureAnalyzer()
    state = clojure.fresh_pass1_state()
    assert state.namespace_files is clojure._namespace_files == {}
    assert state.main_guard_paths is clojure._main_guard_paths == set()
    dart = DartAnalyzer()
    refs, facts = dart.fresh_pass1_state()
    assert refs is dart._heritage_refs == [] and facts is dart._facts
    assert facts.packages == {} and facts.directives == {}
    elixir = ElixirAnalyzer()
    using_index, protocols = elixir.fresh_pass1_state()
    assert using_index is elixir._using_index == {} and protocols is elixir._protocols == set()
    erlang = ErlangAnalyzer()
    assert erlang.fresh_pass1_state() is erlang._file_module_names == {}
    fsharp = FsharpAnalyzer()
    index = fsharp.fresh_pass1_state()
    assert index is fsharp._fsharp_index and index.types == {} and index.scopes == {}


def test_elixir_outside_its_pass_two_path_writes_directly(tmp_path: Path) -> None:
    """Called on their own, the route reader and the behaviour reader keep
    what they find on the analyzer and the symbol (no file effects)."""
    import tree_sitter_language_pack as pack

    from hypergumbo_lang_common.elixir import _extract_behaviour_callbacks
    from hypergumbo_core.ir import Span, Symbol

    source = (b"defmodule AppWeb.Router do\n  use Phoenix.Router\n"
              b"  get \"/\", AppWeb.PageController, :index\nend\n")
    tree = pack.get_parser("elixir").parse(source)
    analyzer = ElixirAnalyzer()
    analyzer._pending_route_symbols = []
    analyzer.extract_usage_contexts_from_file(tree, source, tmp_path / "router.ex", {})
    assert analyzer._pending_route_symbols
    router = Symbol(
        id="elixir:router.ex:1-4:AppWeb.Router:module", name="AppWeb.Router",
        kind="module", language="elixir", path="router.ex", span=Span(1, 4, 0, 3),
    )
    _extract_behaviour_callbacks(tree, source, tmp_path / "router.ex",
                                 {"AppWeb.Router": router}, {}, "run")
    assert router.meta is not None and router.meta["adopted_modules"] == ["Phoenix.Router"]
