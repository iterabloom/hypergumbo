# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/clojure.py
"""What the Clojure analyzer binds itself and what it reports (ADR-0064, batch 5e).

Clojure resolves an unqualified symbol to a local, else a var of the current
namespace, else a var referred into it; ``x/f`` names the namespace through
the file's aliases. The analyzer binds only the second (``same_module``) and
``ns/f`` written with the current namespace (``qualified``), and a
construction of the namespace's own record; a local called as a function is
nothing; every other call is a stub with the facts of its site. Each file
hands over a table of FILES (one file is one namespace) built from its
libspecs, which the shared linkers read.

The first part pins each route at the analyzer, each with a NAMESAKE in
another file that a bind by name would pick; the second runs the whole
pipeline (``run_behavior_map``), with the namesake's file sorting first and
last.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.import_scope import MODULES_ARE_FILES
from hypergumbo_core.ir import Edge
from hypergumbo_lang_common.clojure import analyze_clojure


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _edges(root: Path, files: dict[str, str], caller: str, path: str = "app/core.clj") -> list[Edge]:
    """The call-family edges of the symbol ``caller`` of ``path``."""
    result = analyze_clojure(_write(root, files))
    src = next(s.id for s in result.symbols if s.name == caller and s.path == path)
    return [e for e in result.edges if e.edge_type in ("calls", "instantiates") and e.src == src]


def _bound(edges: list[Edge]) -> list[tuple[str, str, str, str]]:
    """(edge type, file, target name, mark) of each resolved edge, in line order."""
    return [
        (e.edge_type, e.dst.split(":")[1], e.dst.split(":")[-2], e.resolved_by)
        for e in sorted(edges, key=lambda e: e.line) if e.is_resolved
    ]


_FACTS = ("qualifier", "call_construct", "argument_count")


def _stubs(edges: list[Edge]) -> list[tuple[str, str, dict[str, Any]]]:
    """(edge type, callee name, facts) of each unresolved edge, in line order."""
    return [
        (e.edge_type, e.meta["callee_name"], {k: e.meta[k] for k in _FACTS if k in e.meta})
        for e in sorted(edges, key=lambda e: e.line) if not e.is_resolved
    ]


_DECOY = (
    "(ns app.other)\n(defn helper [x] x)\n(defn f [x] x)\n(defn g [x] x)\n"
    "(defn join [s xs] s)\n(defn abs [x] x)\n(defn trim [x] x)\n"
)


# --- bare calls: the namespace's own vars, locals, and everything else ----------


def test_a_bare_call_binds_the_own_namespace_var_and_reports_the_rest(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {
        "app/other.clj": _DECOY,
        "app/core.clj": (
            "(ns app.core)\n"
            "(defn helper [x] x)\n"
            "(defmulti area :shape)\n"
            "(defmethod area :circle [s] 1)\n"
            "(def table {})\n"
            "(defn run [x]\n"
            "  (helper x)\n"
            "  (area x)\n"
            "  (table x)\n"
            "  (shout x 1))\n"
        ),
    }, "run")
    assert _bound(edges) == [
        ("calls", "app/core.clj", "helper", "same_module"),
        ("calls", "app/core.clj", "area", "same_module"),
        ("calls", "app/core.clj", "table", "same_module"),
    ]
    # ``area`` is the defmulti, the var; not its last defmethod.
    area = next(e for e in edges if e.is_resolved and ":area:" in e.dst)
    assert area.dst.endswith(":multimethod")
    assert _stubs(edges) == [
        ("calls", "shout", {"call_construct": "function", "argument_count": 2}),
    ]


def test_a_later_def_of_a_name_replaces_the_earlier_one(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"app/core.clj": (
        "(ns app.core)\n(defn helper [x] x)\n(defn run [x] (helper x))\n(defn helper [x y] x)\n"
    )}, "run")
    assert [(e.dst.split(":")[2]) for e in edges if e.is_resolved] == ["4-4"]


def test_the_namespace_of_a_call_is_its_file_s_latest_ns_form(tmp_path: Path) -> None:
    result = analyze_clojure(_write(tmp_path, {"app/two.clj": (
        "(ns app.one)\n(defn helper [] 1)\n(defn run [] (helper) (only-b))\n"
        "(ns app.two)\n(defn helper [] 2)\n(defn only-b [] 3)\n(defn run2 [] (helper))\n"
    )}))
    by_name = {s.name: s for s in result.symbols if s.name in ("run", "run2")}
    calls = [e for e in result.edges if e.edge_type == "calls"]
    run = [e for e in calls if e.src == by_name["run"].id]
    run2 = [e for e in calls if e.src == by_name["run2"].id]
    assert _bound(run) == [("calls", "app/two.clj", "helper", "same_module")]
    assert next(e for e in run if e.is_resolved).dst.split(":")[2] == "2-2"
    assert _stubs(run) == [("calls", "only-b", {"call_construct": "function", "argument_count": 0})]
    assert next(e for e in run2 if e.is_resolved).dst.split(":")[2] == "5-5"


def test_a_call_before_any_ns_form_sees_the_vars_before_it(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"script.clj": "(defn helper [] 1)\n(defn run [] (helper))\n"}, "run",
                   path="script.clj")
    assert _bound(edges) == [("calls", "script.clj", "helper", "same_module")]


@pytest.mark.parametrize("body", [
    "(defn run [f] (f 1))",
    "(defn run [{:keys [f] :as m}] (f m))",
    "(defn run [{:strs [f]}] (f 1))",
    "(defn run [{f :f}] (f 1))",
    "(defn run [{:as f}] (f 1))",
    "(defn run [{:or {f 1} :keys [f]}] (f 1))",
    "(defn run [x & [f]] (f x))",
    "(defn run [x :- :int f :- [:fn]] (f x))",
    "(defn run \"doc\" {:a 1} [f] (f 1))",
    "(defn run :- :int [f] (f 1))",
    "(defn run ([x] x) ([x f] (f x)))",
    "(defn run [x] (let [f inc g f] (g (f x))))",
    "(defn run [x] (let [f inc] x) (loop [f x] (f 1)))",
    "(defn run [xs] (for [x xs :let [f inc] :when x] (f x)))",
    "(defn run [xs] (doseq [f xs :while f] (f 1)))",
    "(defn run [x] (when-let [f x] (f 1)))",
    "(defn run [x] ((fn f [n] (f n)) x))",
    "(defn run [x] ((fn [f] (f 1)) x))",
    "(defn run [x] (letfn [(f [n] (g n)) (g [n] (f n))] (f x)))",
    "(defn run [x] (letfn [(h ([f] (f 1)) ([n f] (f n)))] (h x)))",
    "(defn run [x] (as-> x f (f 1)))",
    "(defn run [x] (try x (catch Exception f (f 1))))",
    "(defn run [f] (-> 1 f))",
])
def test_a_local_called_as_a_function_is_no_call_of_a_var(tmp_path: Path, body: str) -> None:
    edges = _edges(tmp_path, {
        "app/other.clj": _DECOY,
        "app/core.clj": f"(ns app.core)\n(defn f [x] x)\n(defn g [x] x)\n{body}\n",
    }, "run")
    called = [e.dst.split(":")[-2] if e.is_resolved else e.meta["callee_name"] for e in edges]
    assert "f" not in called and "g" not in called


def test_a_binding_is_a_local_only_after_it(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"app/core.clj": (
        "(ns app.core)\n(defn f [x] x)\n(defn run [x] (let [a (f x) f inc] (f a)))\n"
    )}, "run")
    assert _bound(edges) == [("calls", "app/core.clj", "f", "same_module")]


def test_the_parameters_of_an_enclosing_defmethod_are_locals_of_a_nested_defn(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"app/core.clj": (
        "(ns app.core)\n(defn f [x] x)\n(defmulti m identity)\n"
        "(defmethod m :k [f] (defn run [] (f 1)))\n"
    )}, "run")
    assert edges == []


def test_a_special_form_is_no_call_and_an_anonymous_argument_is_a_local(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"app/core.clj": (
        "(ns app.core)\n(defn run [x] (if x (do (recur x)) (let [y x] #(do (% y) (%2 1)))))\n"
    )}, "run")
    assert edges == []


# --- qualified calls, Java interop and constructions ---------------------------------


def test_a_qualified_call_is_reported_with_its_qualifier(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {
        "app/other.clj": _DECOY,
        "app/core.clj": (
            "(ns app.core (:require [clojure.string :as str]))\n(defn join [s] s)\n"
            "(defn run [x] (str/join \",\" [x]) (Math/abs x) (app.core/join x))\n"
        ),
    }, "run")
    assert _stubs(edges) == [
        ("calls", "join", {"qualifier": "str", "call_construct": "function", "argument_count": 2}),
        ("calls", "abs", {"qualifier": "Math", "call_construct": "function", "argument_count": 1}),
    ]
    # ``app.core/join`` names the caller's own namespace: bound here.
    assert _bound(edges) == [("calls", "app/core.clj", "join", "qualified")]


def test_a_java_method_call_is_a_method_stub_and_a_field_read_is_nothing(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {
        "app/other.clj": _DECOY,
        "app/core.clj": (
            "(ns app.core)\n(defn run [x]\n  (.trim x)\n  (.-length x)\n  (-> x .close)\n"
            "  (doto x (.put 1 2))\n  (.. x (getA) (getB)))\n"
        ),
    }, "run")
    assert _stubs(edges) == [
        ("calls", "trim", {"call_construct": "method", "argument_count": 0}),
        ("calls", "->", {"call_construct": "function", "argument_count": 2}),
        ("calls", "close", {"call_construct": "method", "argument_count": 0}),
        ("calls", "doto", {"call_construct": "function", "argument_count": 2}),
        ("calls", "put", {"call_construct": "method", "argument_count": 2}),
        ("calls", "..", {"call_construct": "function", "argument_count": 3}),
        ("calls", "getA", {"call_construct": "function", "argument_count": 0}),
        ("calls", "getB", {"call_construct": "function", "argument_count": 0}),
    ]


def test_a_construction_binds_the_namespace_s_record_or_is_reported(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {
        "app/other.clj": "(ns app.other)\n(defrecord Point [x y])\n(deftype Date [])\n",
        "app/core.clj": (
            "(ns app.core)\n(defrecord Point [x y])\n"
            "(defn run [x]\n  (Point. x 1)\n  (new Point x 2)\n  (java.util.Date. 3)\n  (new Date)\n  (new))\n"
        ),
    }, "run")
    assert _bound(edges) == [
        ("instantiates", "app/core.clj", "Point", "same_module"),
        ("instantiates", "app/core.clj", "Point", "same_module"),
    ]
    assert _stubs(edges) == [
        ("instantiates", "java.util.Date", {"argument_count": 1}),
        ("instantiates", "Date", {"argument_count": 0}),
    ]


def test_a_step_of_a_threading_form_counts_the_threaded_value(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"app/core.clj": (
        "(ns app.core)\n(defn run [x]\n  (-> x (a 1) b)\n  (cond-> x true (c 1))\n  (some->> x (d)))\n"
    )}, "run")
    assert _stubs(edges) == [
        ("calls", "->", {"call_construct": "function", "argument_count": 3}),
        ("calls", "b", {"call_construct": "function", "argument_count": 1}),
        ("calls", "a", {"call_construct": "function", "argument_count": 2}),
        ("calls", "cond->", {"call_construct": "function", "argument_count": 3}),
        ("calls", "c", {"call_construct": "function", "argument_count": 2}),
        ("calls", "some->>", {"call_construct": "function", "argument_count": 2}),
        ("calls", "d", {"call_construct": "function", "argument_count": 1}),
    ]


def test_stubs_of_one_name_and_caller_state_a_count_only_when_all_sites_agree(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"app/core.clj": (
        "(ns app.core)\n(defn run [x]\n  (f 1)\n  (f 1 2)\n  (g 1)\n  (g 2))\n"
    )}, "run")
    assert _stubs(edges) == [
        ("calls", "f", {"call_construct": "function"}),
        ("calls", "f", {"call_construct": "function"}),
        ("calls", "g", {"call_construct": "function", "argument_count": 1}),
        ("calls", "g", {"call_construct": "function", "argument_count": 1}),
    ]


def test_a_call_in_the_first_of_two_defn_of_one_name_is_the_first_s(tmp_path: Path) -> None:
    result = analyze_clojure(_write(tmp_path, {"app/core.clj": (
        "(ns app.core)\n(defn run [] (a))\n(defn run [x] (b x))\n"
    )}))
    runs = sorted((s for s in result.symbols if s.name == "run"), key=lambda s: s.span.start_line)
    calls = [e for e in result.edges if e.edge_type == "calls"]
    callers = {e.meta["callee_name"]: e.src for e in calls}
    assert callers == {"a": runs[0].id, "b": runs[1].id}
    spans = {s.id: s.span for s in result.symbols}
    assert all(spans[e.src].start_line <= e.line <= spans[e.src].end_line for e in calls)


# --- declared names ------------------------------------------------------------------


def test_declared_names_are_namespace_qualified(tmp_path: Path) -> None:
    result = analyze_clojure(_write(tmp_path, {"app/core.clj": (
        "(defn before [] 1)\n(ns app.core)\n(defn f [] 1)\n(def v 1)\n(defmacro m [] 1)\n"
        "(defmulti mm identity)\n(defmethod mm :a [x] x)\n(defprotocol P)\n(defrecord R [])\n"
    )}))
    named = {(s.kind, s.name): s.qualified_name for s in result.symbols if s.kind != "file"}
    assert named == {
        ("function", "before"): None,
        ("module", "app.core"): "app.core",
        ("function", "f"): "app.core/f",
        ("variable", "v"): "app.core/v",
        ("macro", "m"): "app.core/m",
        ("multimethod", "mm"): "app.core/mm",
        ("method", "mm"): None,
        ("protocol", "P"): "app.core/P",
        ("record", "R"): "app.core/R",
    }


# --- the file's table ----------------------------------------------------------------


def _table(root: Path, files: dict[str, str], path: str = "app/core.clj"):
    result = analyze_clojure(_write(root, files))
    return result.import_scopes[path]


_LIBS = {
    "app/util.clj": "(ns app.util)\n(defn helper [] 1)\n",
    "app/text.clj": "(ns app.text)\n",
    "app/db/conn.clj": "(ns app.db.conn)\n",
    "app/db/pool.clj": "(ns app.db.pool)\n",
}


def test_the_table_binds_aliases_full_names_refers_and_wildcards(tmp_path: Path) -> None:
    scope = _table(tmp_path, {**_LIBS, "app/core.clj": (
        "(ns app.core\n"
        "  (:require [app.util :as u :refer [helper] :rename {helper h}]\n"
        "            [app.text :refer :all]\n"
        "            (app.db conn [pool :as p])\n"
        "            [app.db [conn :as c]]\n"
        "            [clojure.string :as str]\n"
        "            [\"react\" :as react]\n"
        "            :reload)\n"
        "  (:use [app.util :only [helper]]))\n"
    )})
    assert scope.module_kind == MODULES_ARE_FILES
    assert scope.namespace("u") == "app/util.clj"
    assert scope.namespace("app.util") == "app/util.clj"
    assert scope.namespace("app.db.conn") == "app/db/conn.clj"
    assert scope.namespace("c") == "app/db/conn.clj"
    assert scope.namespace("p") == "app/db/pool.clj"
    assert scope.namespace("str") is None and scope.namespace("react") is None
    h = scope.named("h")
    assert h is not None and (h.module, h.name) == ("app/util.clj", "helper")
    helper = scope.named("helper")
    assert helper is not None and helper.module == "app/util.clj"
    assert scope.wildcard_modules == ("app/text.clj",)


def test_a_use_refers_everything_and_a_top_level_require_is_read(tmp_path: Path) -> None:
    scope = _table(tmp_path, {**_LIBS, "app/core.clj": (
        "(ns app.core (:use app.util) (:refer-clojure :exclude [update]) (:import (java.util Date)))\n"
        "(require '[app.text :as t] 'app.db.conn :reload)\n"
        "(use '[app.db.pool])\n"
        "(defn f [] (require '[app.db.pool :as never]))\n"
    )})
    assert scope.wildcard_modules == ("app/util.clj", "app/db/pool.clj")
    assert scope.namespace("t") == "app/text.clj"
    assert scope.namespace("app.db.conn") == "app/db/conn.clj"
    assert scope.namespace("never") is None


def test_reader_conditional_branches_are_read_and_a_conflict_binds_nothing(tmp_path: Path) -> None:
    scope = _table(tmp_path, {**_LIBS, "app/core.cljc": (
        "(ns app.core (:require #?(:clj [app.util :as impl] :cljs [app.text :as impl])\n"
        "  [app.util :refer [helper #?(:clj other)]]\n"
        "  #?@(:clj [[app.db.conn :as c :refer [x]]] :cljs [[app.db.pool :refer [x]]])))\n"
    )}, path="app/core.cljc")
    assert scope.namespace("impl") is None
    assert scope.namespace("app.util") == "app/util.clj"
    assert scope.namespace("c") == "app/db/conn.clj"
    assert scope.named("x") is None
    other = scope.named("other")
    assert other is not None and (other.module, other.name) == ("app/util.clj", "other")


def test_which_file_a_namespace_loads(tmp_path: Path) -> None:
    scope = _table(tmp_path, {
        "src/app/util.clj": "(ns app.util)\n",
        "src/app/util.cljc": "(ns app.util)\n",
        "src/app/shared.cljs": "(ns app.shared)\n",
        "src/app/shared.clj": "(ns app.shared)\n",
        "src/app/twice.clj": "(ns app.twice)\n",
        "test/app/twice.clj": "(ns app.twice)\n",
        "src/app/elsewhere.clj": "(ns app.misnamed)\n",
        "src/app/core.clj": (
            "(ns app.core (:require [app.util :as u] [app.shared :as s] [app.twice :as t]\n"
            "  [app.misnamed :as m]))\n"
        ),
        "src/app/view.cljs": "(ns app.view (:require [app.util :as u] [app.shared :as s]))\n",
        "src/app/both.cljc": "(ns app.both (:require [app.util :as u] [app.shared :as s]))\n",
        "src/app/script.bb": "#!/usr/bin/env bb\n(ns app.script (:require [app.util :as u]))\n",
    }, path="src/app/core.clj")
    # A .clj file loads .clj before .cljc; two files of one namespace on two
    # source roots tie; a file at a path that is not its namespace's is not it.
    assert scope.namespace("u") == "src/app/util.clj"
    assert scope.namespace("s") == "src/app/shared.clj"
    assert scope.namespace("t") is None and scope.namespace("m") is None
    result = analyze_clojure(tmp_path)
    view, both, script = (result.import_scopes[p] for p in (
        "src/app/view.cljs", "src/app/both.cljc", "src/app/script.bb"))
    assert view.namespace("u") == "src/app/util.cljc"
    assert view.namespace("s") == "src/app/shared.cljs"
    # A .cljc file is compiled for both platforms. Its own table holds what the
    # two builds agree on (one file for both, or no file) ...
    assert both.namespace("u") is None and both.namespace("s") is None
    # ... and each build has its table: the JVM first, then ClojureScript.
    jvm, js = both.build_variants
    assert (jvm.namespace("u"), jvm.namespace("s")) == ("src/app/util.clj", "src/app/shared.clj")
    assert (js.namespace("u"), js.namespace("s")) == ("src/app/util.cljc", "src/app/shared.cljs")
    assert jvm.module_kind == js.module_kind == MODULES_ARE_FILES
    assert jvm.build_variants == js.build_variants == ()
    # A file of one platform has one build.
    assert scope.build_variants == view.build_variants == script.build_variants == ()
    assert script.namespace("u") == "src/app/util.clj"


def test_builds_that_load_the_same_files_share_the_one_table(tmp_path: Path) -> None:
    scope = _table(tmp_path, {
        "app/shared.cljc": "(ns app.shared)\n",
        "app/core.cljc": "(ns app.core (:require [app.shared :as s :refer [f]]))\n",
    }, path="app/core.cljc")
    assert scope.namespace("s") == "app/shared.cljc"
    assert scope.build_variants == ()


def test_each_build_reads_its_own_branch_of_a_reader_conditional(tmp_path: Path) -> None:
    scope = _table(tmp_path, {
        "app/jvm.clj": "(ns app.jvm)\n",
        "app/js.cljs": "(ns app.js)\n",
        "app/any.cljc": "(ns app.any)\n",
        "app/core.cljc": (
            "(ns app.core (:require #?(:clj [app.jvm :as impl] :cljs [app.js :as impl])\n"
            "  #?(:cljs [app.js :as pick] :default [app.any :as pick] :clj [app.jvm :as pick])\n"
            "  #?(:bb [app.jvm :as never])\n"
            "  [app.any :refer [shared #?(:clj jvm-only)]]\n"
            "  #?@(:clj [[app.jvm :refer [x]]] :cljs [[app.js :refer [x]]])\n"
            "  (app #?(:clj [jvm :as nested] :cljs [js :as nested]))))\n"
            "(require '[app.any :refer [#?(:cljs top-js)]])\n"
        ),
    }, path="app/core.cljc")
    # The file's own table: every branch read, a name two branches bind apart left out.
    assert scope.namespace("impl") is None and scope.named("x") is None
    jvm, js = scope.build_variants
    assert (jvm.namespace("impl"), js.namespace("impl")) == ("app/jvm.clj", "app/js.cljs")
    # The first branch a build reads wins, and ``:default`` is read by every build.
    assert (jvm.namespace("pick"), js.namespace("pick")) == ("app/any.cljc", "app/js.cljs")
    assert jvm.namespace("never") is None and js.namespace("never") is None
    assert jvm.named("shared") is not None and js.named("shared") is not None
    assert jvm.named("jvm-only") is not None and js.named("jvm-only") is None
    x_jvm, x_js = jvm.named("x"), js.named("x")
    assert x_jvm is not None and x_js is not None
    assert (x_jvm.module, x_js.module) == ("app/jvm.clj", "app/js.cljs")
    # A prefix list and a top-level ``require`` are read by the build too.
    assert (jvm.namespace("nested"), js.namespace("nested")) == ("app/jvm.clj", "app/js.cljs")
    assert jvm.named("top-js") is None and js.named("top-js") is not None


def test_a_file_with_no_require_hands_over_an_empty_table(tmp_path: Path) -> None:
    scope = _table(tmp_path, {"app/core.clj": "(ns app.core)\n(defn f [] 1)\n"})
    assert scope.module_kind == MODULES_ARE_FILES and scope.wildcard_modules == ()
    assert scope.namespace("app.core") is None


# --- the whole pipeline, the namesake sorting first and last ------------------------


def _map(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    repo = _write(tmp_path / "repo", files)
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _calls_of(
    data: dict[str, Any], caller: str, path: str = "app/core.clj",
) -> tuple[list[tuple[str, str, str]], list[str]]:
    """(target path, target name, mark) of each resolved call from ``caller``
    of ``path``, and the callee names of its open stubs."""
    nodes = {n["id"]: n for n in data["nodes"]}
    src = next(n["id"] for n in data["nodes"] if n["name"] == caller and n["path"] == path)
    resolved, open_ = [], []
    answered = {d for e in data["edges"] for d in (e.get("derived_from") or [])}
    for e in data["edges"]:
        if e["src"] != src or e["type"] not in ("calls", "instantiates"):
            continue
        meta = e.get("meta") or {}
        if e.get("is_resolved") and e["dst"] in nodes:
            target = nodes[e["dst"]]
            resolved.append((target["path"], target["name"], meta.get("resolved_by")))
        elif not e.get("is_resolved") and e["id"] not in answered and not meta.get("superseded_by"):
            open_.append(meta.get("callee_name"))
    return sorted(resolved), sorted(open_)


@pytest.mark.parametrize("decoy", ["aaa", "zzz"])
def test_end_to_end_each_call_reaches_what_clojure_resolves(tmp_path: Path, decoy: str) -> None:
    data = _map(tmp_path, {
        "app/util.clj": "(ns app.util)\n(defn helper [x] x)\n(defn fmt [x] x)\n",
        "app/text.clj": "(ns app.text)\n(defn style [x] x)\n(defn fmt [x] x)\n",
        "app/wild.clj": "(ns app.wild)\n(defn every [x] x)\n",
        f"app/{decoy}.clj": (
            f"(ns app.{decoy})\n(defn own [x] x)\n(defn helper [x] x)\n(defn fmt [x] x)\n(defn style [x] x)\n"
            "(defn join [s xs] s)\n(defn every [x] x)\n(defn shout [x] x)\n(defn trim [x] x)\n"
            "(defn f [x] x)\n"
        ),
        "app/core.clj": (
            "(ns app.core\n"
            "  (:require [app.util :as u :refer [helper]]\n"
            "            [app.text :as text]\n"
            "            [app.wild :refer :all]\n"
            "            [clojure.string :as str]))\n"
            "(defn own [x] x)\n"
            "(defn run [x f]\n"
            "  (own x) (helper x) (u/fmt x) (text/style x) (every x)\n"
            "  (str/join \",\" [x]) (shout x) (.trim x) (f x)\n"
            "  (u/fmt 1)\n  (text/fmt 2))\n"
        ),
    })
    resolved, open_ = _calls_of(data, "run")
    assert resolved == [
        ("app/core.clj", "own", "same_module"),
        ("app/text.clj", "fmt", "import"),
        ("app/text.clj", "style", "import"),
        ("app/util.clj", "fmt", "import"),
        ("app/util.clj", "helper", "import"),
        ("app/wild.clj", "every", "import"),
    ]
    # A library's name, a name of a namespace not required and a Java method:
    # open, whatever the namesake file declares. ``f`` is the parameter.
    assert open_ == ["join", "shout", "trim"]


@pytest.mark.parametrize("decoy", ["aaa", "zzz"])
def test_end_to_end_a_macro_and_a_multimethod_of_a_required_namespace_are_bound(
    tmp_path: Path, decoy: str,
) -> None:
    """A macro and a multimethod are called like functions: the require says
    which file's, whatever a namesake in another namespace declares. (The
    imported-function step asked for kind ``function`` alone until batch 5e
    reported it.) A ``def``'d var stays an open stub: the shared pass does
    not bind a call to a variable, which would hide what the variable holds
    from the passes that read call targets."""
    data = _map(tmp_path, {
        "app/util.clj": "(ns app.util)\n(defmacro mac [x] x)\n(def pred 1)\n(defmulti mm identity)\n",
        f"app/{decoy}.clj": f"(ns app.{decoy})\n(defmacro mac [x] x)\n(def pred 1)\n",
        "app/core.clj": (
            "(ns app.core (:require [app.util :as u]))\n"
            "(defn run [x] (u/mac x) (u/pred x) (u/mm x))\n"
        ),
    })
    assert _calls_of(data, "run") == (
        [("app/util.clj", "mac", "import"), ("app/util.clj", "mm", "import")],
        ["pred"],
    )


@pytest.mark.parametrize("first", ["u", "text"])
def test_end_to_end_two_qualifiers_of_one_name_in_one_caller_are_one_stub(
    tmp_path: Path, first: str,
) -> None:
    """A defect of the shared layer, reported by batch 5e and pinned here so
    that its fix shows: two stubs of one name from one caller ON ONE LINE
    have one edge id, and one of them reaches the linkers, carrying the
    FIRST site's qualifier; the second site's namespace is never asked. (On
    two lines both are bound: the previous test.)"""
    second = "text" if first == "u" else "u"
    data = _map(tmp_path, {
        "app/util.clj": "(ns app.util)\n(defn fmt [x] x)\n",
        "app/text.clj": "(ns app.text)\n(defn fmt [x] x)\n",
        "app/core.clj": (
            "(ns app.core (:require [app.util :as u] [app.text :as text]))\n"
            f"(defn run [x]\n  ({first}/fmt x) ({second}/fmt x))\n"
        ),
    })
    bound = "app/util.clj" if first == "u" else "app/text.clj"
    assert _calls_of(data, "run") == ([(bound, "fmt", "import")], [])


@pytest.mark.parametrize("decoy", ["aaa", "zzz"])
def test_end_to_end_a_cljc_caller_reaches_the_callee_of_each_build(tmp_path: Path, decoy: str) -> None:
    """``app.log`` is ``log.clj`` on the JVM and ``log.cljs`` in ClojureScript,
    and ``core.cljc`` is compiled for both: ``(log/info)`` is a call of each
    (owner ruling 2026-11-29). ``warn`` is a macro of the JVM file alone, as
    ClojureScript takes its macros from Clojure files: one edge. A namesake in
    a namespace no build loads is never the callee."""
    data = _map(tmp_path, {
        "app/log.clj": "(ns app.log)\n(defn info [x] x)\n(defmacro warn [x] x)\n",
        "app/log.cljs": "(ns app.log)\n(defn info [x] x)\n",
        "app/shared.cljc": "(ns app.shared)\n(defn both [x] x)\n",
        f"app/{decoy}.clj": f"(ns app.{decoy})\n(defn info [x] x)\n(defn warn [x] x)\n(defn both [x] x)\n",
        "app/core.cljc": (
            "(ns app.core (:require [app.log :as log] [app.shared :as s]\n"
            "  #?(:clj [app.log :refer [warn]])))\n"
            "(defn run [x] (log/info x) (warn x) (s/both x) (log/missing x))\n"
        ),
        "app/jvm.clj": "(ns app.jvm (:require [app.log :as log]))\n(defn run [x] (log/info x))\n",
    })
    assert _calls_of(data, "run", "app/core.cljc") == (
        [
            ("app/log.clj", "info", "import"),
            ("app/log.clj", "warn", "import"),
            ("app/log.cljs", "info", "import"),
            ("app/shared.cljc", "both", "import"),
        ],
        ["missing"],
    )
    # A file of one platform is as before: its platform's file, once.
    assert _calls_of(data, "run", "app/jvm.clj") == ([("app/log.clj", "info", "import")], [])
