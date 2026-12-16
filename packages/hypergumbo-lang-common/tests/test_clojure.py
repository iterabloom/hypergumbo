# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Clojure language analyzer.

Clojure is a dynamic, functional Lisp dialect hosted on the JVM.
Key constructs: defn (functions), ns (namespaces), def (vars),
defmacro (macros), defprotocol/defrecord (protocols/types).

Test strategy:
- Basic function detection (defn)
- Namespace detection with require
- Function calls
- Macro detection
- Multimethod detection
"""

from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_core.symbol_kinds import find_symbol_kind
from hypergumbo_lang_common import clojure as clojure_module
from hypergumbo_lang_common.clojure import analyze_clojure


def make_clj_file(tmp: Path, name: str, content: str) -> Path:
    """Create a .clj file for testing."""
    f = tmp / name
    f.write_text(content, encoding="utf-8")
    return f


class TestClojureAnalyzer:
    """Test Clojure symbol and edge detection."""

    def test_detects_defn(self, tmp_path: Path) -> None:
        """Detect function definitions with defn."""
        make_clj_file(
            tmp_path,
            "core.clj",
            """
(ns myapp.core)

(defn hello
  "Greets a user."
  [name]
  (str "Hello, " name))

(defn add
  [a b]
  (+ a b))
""",
        )
        result = analyze_clojure(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "hello" in names
        assert "add" in names

        hello = next(s for s in result.symbols if s.name == "hello")
        assert hello.kind == "function"
        assert hello.language == "clojure"

    def test_detects_ns(self, tmp_path: Path) -> None:
        """Detect namespace declarations."""
        make_clj_file(
            tmp_path,
            "core.clj",
            """
(ns myapp.core
  (:require [clojure.string :as str]
            [myapp.utils :refer [parse-int]]))

(defn process [s]
  (str/trim s))
""",
        )
        result = analyze_clojure(tmp_path)
        assert not result.skipped

        # Namespace should be detected
        names = [s.name for s in result.symbols]
        assert "myapp.core" in names

        ns_sym = next(s for s in result.symbols if s.name == "myapp.core")
        assert ns_sym.kind == "module"

    def test_detects_def(self, tmp_path: Path) -> None:
        """Detect constant/var definitions with def."""
        make_clj_file(
            tmp_path,
            "config.clj",
            """
(ns myapp.config)

(def config-file "config.edn")

(def default-port 8080)
""",
        )
        result = analyze_clojure(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "config-file" in names
        assert "default-port" in names

        cfg = next(s for s in result.symbols if s.name == "config-file")
        assert cfg.kind == "variable"

    def test_detects_defmacro(self, tmp_path: Path) -> None:
        """Detect macro definitions."""
        make_clj_file(
            tmp_path,
            "macros.clj",
            """
(ns myapp.macros)

(defmacro unless
  [pred & body]
  `(if (not ~pred)
     (do ~@body)))
""",
        )
        result = analyze_clojure(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "unless" in names

        mac = next(s for s in result.symbols if s.name == "unless")
        assert mac.kind == "macro"

    def test_detects_function_calls(self, tmp_path: Path) -> None:
        """Detect function call edges."""
        make_clj_file(
            tmp_path,
            "app.clj",
            """
(ns myapp.app)

(defn helper [x]
  (* x 2))

(defn main []
  (println (helper 21)))
""",
        )
        result = analyze_clojure(tmp_path)
        assert not result.skipped

        # main should call helper
        edges = result.edges
        call_edges = [e for e in edges if e.edge_type == "calls"]
        assert len(call_edges) >= 1

        # Find edge from main to helper
        edge_pairs = [(e.src, e.dst) for e in call_edges]
        main_sym = next(s for s in result.symbols if s.name == "main")
        helper_sym = next(s for s in result.symbols if s.name == "helper")
        assert (main_sym.id, helper_sym.id) in edge_pairs

    def test_detects_require_imports(self, tmp_path: Path) -> None:
        """Detect require statements as import edges."""
        make_clj_file(
            tmp_path,
            "core.clj",
            """
(ns myapp.core
  (:require [clojure.string :as str]
            [clojure.java.io :as io]))

(defn read-file [path]
  (slurp (io/file path)))
""",
        )
        result = analyze_clojure(tmp_path)
        assert not result.skipped

        imports = [e for e in result.edges if e.edge_type == "imports"]
        imported_names = [e.dst for e in imports]

        # Should import clojure.string and clojure.java.io
        assert any("clojure.string" in dst for dst in imported_names)
        assert any("clojure.java.io" in dst for dst in imported_names)

    def test_detects_defprotocol(self, tmp_path: Path) -> None:
        """Detect protocol definitions."""
        make_clj_file(
            tmp_path,
            "protocols.clj",
            """
(ns myapp.protocols)

(defprotocol Greetable
  (greet [this] "Returns a greeting"))
""",
        )
        result = analyze_clojure(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "Greetable" in names

        proto = next(s for s in result.symbols if s.name == "Greetable")
        assert proto.kind == "protocol"

    def test_detects_defrecord(self, tmp_path: Path) -> None:
        """Detect record type definitions."""
        make_clj_file(
            tmp_path,
            "types.clj",
            """
(ns myapp.types)

(defrecord User [name email])
""",
        )
        result = analyze_clojure(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "User" in names

        rec = next(s for s in result.symbols if s.name == "User")
        assert rec.kind == "record"

    def test_detects_defmulti(self, tmp_path: Path) -> None:
        """Detect multimethod definitions."""
        make_clj_file(
            tmp_path,
            "multi.clj",
            """
(ns myapp.multi)

(defmulti area :shape)

(defmethod area :circle [{:keys [radius]}]
  (* Math/PI radius radius))

(defmethod area :rectangle [{:keys [width height]}]
  (* width height))
""",
        )
        result = analyze_clojure(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "area" in names  # The multimethod

        multi = next(s for s in result.symbols if s.name == "area")
        assert multi.kind == "multimethod"
        # WI-lijaz: the value is registered (it surfaced once value_flow read
        # the tuple _is_def_form returns).
        assert find_symbol_kind(multi.kind) is not None

    def test_handles_empty_file(self, tmp_path: Path) -> None:
        """Handle empty Clojure file gracefully."""
        make_clj_file(tmp_path, "empty.clj", "")
        result = analyze_clojure(tmp_path)
        assert not result.skipped
        # Empty file should produce no symbols

    def test_handles_syntax_error(self, tmp_path: Path) -> None:
        """Handle files with syntax errors gracefully."""
        make_clj_file(tmp_path, "bad.clj", "(defn foo [x")  # Unclosed
        result = analyze_clojure(tmp_path)
        # Should not crash, may skip or produce partial results
        assert result is not None

    def test_cross_file_calls(self, tmp_path: Path) -> None:
        """Detect calls across files via two-pass resolution."""
        make_clj_file(
            tmp_path,
            "utils.clj",
            """
(ns myapp.utils)

(defn double [x]
  (* x 2))
""",
        )
        make_clj_file(
            tmp_path,
            "core.clj",
            """
(ns myapp.core
  (:require [myapp.utils :refer [double]]))

(defn quadruple [x]
  (double (double x)))
""",
        )
        result = analyze_clojure(tmp_path)
        assert not result.skipped

        edges = result.edges
        call_edges = [e for e in edges if e.edge_type == "calls"]

        # quadruple calls double, a var core.clj refers from myapp.utils: the
        # analyzer reports the call and its file's table binds the name to
        # utils.clj (ADR-0064); the shared linker makes the edge
        # (test_clojure_call_facts.py runs the whole pipeline).
        quad = next(s for s in result.symbols if s.name == "quadruple")
        stubs = [e for e in call_edges if e.src == quad.id and not e.is_resolved]
        assert {e.meta["callee_name"] for e in stubs} == {"double"}
        referred = result.import_scopes["core.clj"].named("double")
        assert referred is not None and (referred.module, referred.name) == ("utils.clj", "double")

    def test_simple_require_syntax(self, tmp_path: Path) -> None:
        """Handle simple require syntax without vector brackets."""
        make_clj_file(
            tmp_path,
            "simple.clj",
            """
(ns myapp.simple
  (:require clojure.string
            clojure.set))

(defn foo [] nil)
""",
        )
        result = analyze_clojure(tmp_path)
        assert not result.skipped

        imports = [e for e in result.edges if e.edge_type == "imports"]
        imported_names = [e.dst for e in imports]

        assert any("clojure.string" in dst for dst in imported_names)
        assert any("clojure.set" in dst for dst in imported_names)

    def test_skips_edn_files(self, tmp_path: Path) -> None:
        """EDN data files are skipped (not source code)."""
        # Create an EDN file (data file)
        edn_file = tmp_path / "config.edn"
        edn_file.write_text('{:port 8080 :host "localhost"}')

        # Create a real Clojure file
        make_clj_file(tmp_path, "core.clj", "(ns app.core)\n(defn start [] nil)")

        result = analyze_clojure(tmp_path)
        assert not result.skipped

        # Should have symbols from core.clj but not config.edn
        paths = [s.path for s in result.symbols]
        assert any("core.clj" in p for p in paths)
        # EDN files don't generate symbols (they're data files)

    def test_call_to_unresolved_function(self, tmp_path: Path) -> None:
        """Handle calls to functions we can't resolve (e.g., core library)."""
        make_clj_file(
            tmp_path,
            "app.clj",
            """
(ns myapp.app)

(defn process [x]
  (println x)
  (str x))
""",
        )
        result = analyze_clojure(tmp_path)
        assert not result.skipped

        # Should have the process function
        names = [s.name for s in result.symbols]
        assert "process" in names

        # println and str are unresolved (stdlib) - no call edges to them
        # This tests the branch where callee lookup returns None

    def test_skipped_when_unavailable(self, tmp_path: Path) -> None:
        """Analysis skips gracefully when tree-sitter unavailable."""
        make_clj_file(tmp_path, "core.clj", "(ns app.core)")

        with patch.object(
            clojure_module._analyzer,
            "_check_grammar_available",
            return_value=False,
        ):
            with pytest.warns(UserWarning, match="clojure analysis skipped"):
                result = clojure_module.analyze_clojure(tmp_path)

        assert result.skipped is True
        assert "not available" in result.skip_reason


class TestClojureTreeSitterAvailability:
    """Tests for tree-sitter-clojure availability checking."""

    def test_is_clojure_tree_sitter_available(self) -> None:
        """Returns True when grammar is available."""
        from hypergumbo_lang_common.clojure import is_clojure_tree_sitter_available

        # In a properly configured dev environment, this should be True
        assert is_clojure_tree_sitter_available() is True


class TestClojureSignatureExtraction:
    """Tests for Clojure function signature extraction."""

    def test_simple_params(self, tmp_path: Path) -> None:
        """Extract signature from simple defn with params."""
        make_clj_file(
            tmp_path,
            "core.clj",
            "(defn add [x y] (+ x y))",
        )
        result = analyze_clojure(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "add"]
        assert len(funcs) == 1
        assert funcs[0].signature == "[x, y]"

    def test_no_params(self, tmp_path: Path) -> None:
        """Extract signature from defn with no params."""
        make_clj_file(
            tmp_path,
            "core.clj",
            "(defn no-args [] 42)",
        )
        result = analyze_clojure(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "no-args"]
        assert len(funcs) == 1
        assert funcs[0].signature == "[]"

    def test_rest_params(self, tmp_path: Path) -> None:
        """Extract signature from defn with rest params (& rest)."""
        make_clj_file(
            tmp_path,
            "core.clj",
            "(defn variadic [first & rest] (cons first rest))",
        )
        result = analyze_clojure(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "variadic"]
        assert len(funcs) == 1
        assert funcs[0].signature == "[first, &, rest]"

    def test_docstring_before_params(self, tmp_path: Path) -> None:
        """Extract signature with docstring before params."""
        make_clj_file(
            tmp_path,
            "core.clj",
            '''
(defn documented
  "A documented function."
  [x]
  x)
''',
        )
        result = analyze_clojure(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "documented"]
        assert len(funcs) == 1
        assert funcs[0].signature == "[x]"


class TestClojureUsageContexts:
    """Tests for Clojure usage context generation.

    Usage contexts enable YAML-driven framework pattern matching for
    Ring/Compojure route detection.  The Clojure analyzer should emit
    UsageContext records for function calls (list_lit starting with sym_lit).
    """

    def test_compojure_get_route_usage_context(self, tmp_path: Path) -> None:
        """Compojure GET macro generates usage context with URL metadata."""
        make_clj_file(
            tmp_path,
            "routes.clj",
            '''
(ns myapp.routes
  (:require [compojure.core :refer [GET POST defroutes]]))

(defroutes app-routes
  (GET "/users" [] (list-users))
  (POST "/users" [name] (create-user name)))
''',
        )
        result = analyze_clojure(tmp_path)
        ucs = result.usage_contexts

        # Should have usage contexts for GET, POST, and defroutes
        get_ucs = [uc for uc in ucs if uc.context_name == "GET"]
        assert len(get_ucs) == 1, f"Expected 1 GET usage context, got {len(get_ucs)}"
        assert get_ucs[0].kind == "call"
        assert get_ucs[0].position == "args[0]"
        assert get_ucs[0].metadata.get("url") == "/users"

    def test_usage_context_for_regular_call(self, tmp_path: Path) -> None:
        """Regular function calls also generate usage contexts."""
        make_clj_file(
            tmp_path,
            "core.clj",
            '''
(ns myapp.core)

(defn handler [req]
  (wrap-json-response (process req)))
''',
        )
        result = analyze_clojure(tmp_path)
        ucs = result.usage_contexts

        # Should have usage contexts for wrap-json-response and process
        wrap_ucs = [uc for uc in ucs if uc.context_name == "wrap-json-response"]
        assert len(wrap_ucs) == 1
        assert wrap_ucs[0].kind == "call"

    def test_usage_context_string_arg_in_metadata(self, tmp_path: Path) -> None:
        """String literal first argument captured as url in metadata."""
        make_clj_file(
            tmp_path,
            "routes.clj",
            '''
(ns myapp.routes)

(defn setup []
  (context "/api" []
    (GET "/items" [] (list-items))))
''',
        )
        result = analyze_clojure(tmp_path)
        ucs = result.usage_contexts

        context_ucs = [uc for uc in ucs if uc.context_name == "context"]
        assert len(context_ucs) == 1
        assert context_ucs[0].metadata.get("url") == "/api"

        get_ucs = [uc for uc in ucs if uc.context_name == "GET"]
        assert len(get_ucs) == 1
        assert get_ucs[0].metadata.get("url") == "/items"

    def test_no_usage_contexts_for_def_forms(self, tmp_path: Path) -> None:
        """def/defn/defmacro forms should NOT produce usage contexts."""
        make_clj_file(
            tmp_path,
            "core.clj",
            '''
(ns myapp.core)

(def my-var 42)
(defn my-fn [x] x)
(defmacro my-macro [x] x)
''',
        )
        result = analyze_clojure(tmp_path)
        ucs = result.usage_contexts

        # No usage contexts for def forms
        def_ucs = [uc for uc in ucs if uc.context_name in ("def", "defn", "defmacro")]
        assert len(def_ucs) == 0, f"def forms should not produce usage contexts: {[uc.context_name for uc in def_ucs]}"


class TestClojureShapeId:
    """A callable's ``shape_id`` is hashed from its whole def form, the body
    forms included, by the shared shape step (spec §6 ``shape_id``, WI-gifak)."""

    def test_clones_share_a_shape_and_another_body_does_not(self, tmp_path: Path) -> None:
        make_clj_file(tmp_path, "shapes.clj", (
            "(ns shapes)\n"
            "(defn alpha [x] (if (> x 10) 1 2))\n"
            "(defn beta [y] (if (> y 20) 3 4))\n"
            "(defn gamma [z] (loop [n z] (when (pos? n) (recur (dec n)))))\n"
            "(defmulti area :shape)\n"
            "(defmethod area :circle [c] (* 3 (:r c)))\n"
            "(defmethod area :square [s] (* (:w s) (:w s)))\n"
            "(defmacro unless [c & body] `(if ~c nil (do ~@body)))\n"
            "(def limit 10)\n"
        ))
        result = analyze_clojure(tmp_path)
        by_name = {s.name: s for s in result.symbols if s.kind == "function"}
        assert {"alpha", "beta", "gamma"} <= set(by_name)  # reach
        assert by_name["alpha"].shape_id is not None
        assert by_name["alpha"].shape_id == by_name["beta"].shape_id
        assert by_name["gamma"].shape_id != by_name["alpha"].shape_id
        # A defmethod (one implementation of a multimethod) has a body: two
        # bodies of different skeletons hash apart.
        methods = [s for s in result.symbols if s.kind == "method"]
        assert len(methods) == 2
        assert all(m.shape_id for m in methods)
        assert methods[0].shape_id != methods[1].shape_id
        macro = next(s for s in result.symbols if s.kind == "macro")
        assert macro.shape_id is not None
        # Not callables: no shape.
        for kind in ("module", "variable", "multimethod"):
            sym = next(s for s in result.symbols if s.kind == kind)
            assert sym.shape_id is None, kind


def test_clojure_shape_keeps_its_control_forms(tmp_path: Path) -> None:
    """An ``if`` form and a ``max`` call of the same arguments are two shapes:
    the control-flow special forms are kept by text
    (``_CLOJURE_SHAPE_KEYWORDS``), ordinary function names are not."""
    make_clj_file(tmp_path, "kw.clj", (
        "(ns kw)\n"
        "(defn a [x] (if (> x 10) 1 2))\n"
        "(defn b [y] (if (> y 20) 3 4))\n"
        "(defn c [x] (max (> x 10) 1 2))\n"
        "(defn d [x] (min (> x 10) 1 2))\n"
    ))
    by_name = {s.name: s.shape_id for s in analyze_clojure(tmp_path).symbols
               if s.kind == "function"}
    assert by_name["a"] is not None  # reach
    assert by_name["a"] == by_name["b"]
    assert by_name["c"] != by_name["a"]
    assert by_name["c"] == by_name["d"]


def test_clojure_shape_ignores_a_name_spelled_like_a_control_form(tmp_path: Path) -> None:
    """A control word counts only as a list's operator
    (``_CLOJURE_SHAPE_KEYWORD_HEADS``): a parameter named ``case`` is a name."""
    make_clj_file(tmp_path, "names.clj", (
        "(ns names)\n"
        "(defn p-case [case] (+ case 1))\n"
        "(defn p-x [x] (+ x 1))\n"
    ))
    by_name = {s.name: s.shape_id for s in analyze_clojure(tmp_path).symbols
               if s.kind == "function"}
    assert by_name["p-case"] is not None  # reach
    assert by_name["p-case"] == by_name["p-x"]
