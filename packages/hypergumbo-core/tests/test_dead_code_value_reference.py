# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/cli.py, packages/hypergumbo-core/src/hypergumbo_core/commands/dead_code.py, packages/hypergumbo-core/src/hypergumbo_core/commands/dead_code_evidence.py, packages/hypergumbo-core/src/hypergumbo_core/commands/survey.py
"""A callable that reached code holds as a VALUE is not dead code.

THE GAP. ``dead-code-maybe`` walks call-family edges (``calls`` /
``instantiates``) plus ``dispatches_to`` / ``wraps`` and two walk-only hops.
A function handed to other code as a value -- passed as an argument, stored
in a dict or an object literal, given as a callback -- has no such edge: the
analyzers record it as a ``references`` edge from the code that holds it
(``function_reference``, ``ast_name_read``, ``object_field_reference``,
``callback_argument_reference`` ...). So the function, and everything only it
calls, read dead although deleting it breaks the code that holds it.

THE RULE (one, by edge type and dst kind, for every language): a
``references`` edge whose dst is a function or method is a walk-only hop from
its src. A REACHED holder reaches the value; an unreached holder reaches
nothing, and an ``imports`` of a function is not a value read.

The fixtures run the real Python and JavaScript analyzers.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import cmd_dead_code_maybe, run_behavior_map

PY_APP = '''import sys
from helpers import _imported_only


def _helper_a():
    return 1


def _helper_b():
    return 2


def _helper_c():
    return 3


def _handler_arg():
    return _helper_a()


def _handler_dict():
    return _helper_b()


def _orphan_value():
    return _helper_c()


def _never():
    return _register(_orphan_value)


def _register(fn):
    return fn


_TABLE = {"x": _handler_dict}


def main():
    _register(_handler_arg)
    return _TABLE["x"]()


if __name__ == "__main__":
    sys.exit(main())
'''

PY_HELPERS = '''def _imported_only():
    return 4


def _uses_imported():
    return _imported_only()
'''

JS_APP = '''function helperA() { return 1; }
function helperB() { return 2; }
function helperC() { return 3; }
function helperD() { return 4; }
function helperE() { return 5; }
function helperF() { return 6; }

const arrowCb = () => helperA();

function build() {
  [1, 2].forEach(arrowCb);
  [1, 2].map((x) => helperB());
  return {
    create: function () { return helperC(); },
    destroy: (y) => helperD(),
  };
}

function never() { return { k: () => helperE() }; }

const lib = { plain: helperF };

function main() {
  const o = build();
  return o.create() + lib.plain();
}

if (require.main === module) {
  main();
}
'''


def _analyze(tmp_path: Path, files: dict[str, str]) -> tuple[Path, dict[str, Any]]:
    repo = tmp_path / "repo"
    repo.mkdir()
    for name, text in files.items():
        (repo / name).write_text(text)
    out = tmp_path / "hg.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return out, json.loads(out.read_text())


def _dead(
    out: Path, capsys: pytest.CaptureFixture[str], seeds: str = "entrypoints",
) -> dict[str, Any]:
    capsys.readouterr()
    args = argparse.Namespace(
        path=str(out.parent / "repo"), input=str(out), format="json",
        seeds=seeds, min_confidence=0.0,
    )
    assert cmd_dead_code_maybe(args) == 0
    return json.loads(capsys.readouterr().out)


def _names(records: list[dict[str, Any]]) -> set[str]:
    return {r["name"].rsplit(".", 1)[-1] for r in records}


def _ref_pairs(bm: dict[str, Any]) -> set[tuple[str, str]]:
    name = {n["id"]: n["name"] for n in bm["nodes"]}
    return {
        (name.get(e["src"], e["src"]), name.get(e["dst"], e["dst"]))
        for e in bm["edges"] if e["type"] == "references"
    }


class TestPythonValues:
    def test_a_function_passed_or_stored_by_reached_code_is_not_a_candidate(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        out, bm = _analyze(tmp_path, {"app.py": PY_APP, "helpers.py": PY_HELPERS})
        refs = _ref_pairs(bm)
        # Reach: the analyzer records both value reads as ``references``.
        assert ("main", "_handler_arg") in refs
        assert ("app.py", "_handler_dict") in refs

        dead = _names(_dead(out, capsys)["dead_candidates"])

        assert "main" not in dead and "_register" not in dead
        # Passed as an argument, and what only it calls.
        assert "_handler_arg" not in dead and "_helper_a" not in dead
        # Stored in a module-level dict, and what only it calls.
        assert "_handler_dict" not in dead and "_helper_b" not in dead

    def test_controls_an_unreached_holder_or_an_import_reaches_nothing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        out, bm = _analyze(tmp_path, {"app.py": PY_APP, "helpers.py": PY_HELPERS})
        assert ("_never", "_orphan_value") in _ref_pairs(bm)
        assert any(
            e["type"] == "imports" and e["dst"].endswith(":_imported_only:function")
            for e in bm["edges"]
        )

        dead = _names(_dead(out, capsys)["dead_candidates"])

        # ``_never`` is reached by nothing, so the value it holds is not either.
        assert {"_never", "_orphan_value", "_helper_c"} <= dead
        # Importing a function is not reading it as a value.
        assert {"_imported_only", "_uses_imported"} <= dead


class TestJavaScriptValues:
    def test_key_functions_callbacks_and_stored_functions_of_reached_code(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        out, bm = _analyze(tmp_path, {"index.js": JS_APP})
        refs = _ref_pairs(bm)
        assert ("build", "create") in refs and ("build", "destroy") in refs
        assert ("build", "arrowCb") in refs
        assert ("index.js", "helperF") in refs
        assert any(src == "build" and dst.startswith("_cb_") for src, dst in refs)

        dead = _names(_dead(out, capsys)["dead_candidates"])

        assert {"main", "build"}.isdisjoint(dead)
        # object-literal key functions and what only they call
        assert {"create", "destroy", "helperC", "helperD"}.isdisjoint(dead)
        # a named callback and an anonymous one, and what only they call
        assert {"arrowCb", "helperA", "helperB"}.isdisjoint(dead)
        assert not any(name.startswith("_cb_") for name in dead)
        # a function stored in a module-level object
        assert "helperF" not in dead
        # control: the key function of an unreached holder stays a candidate
        assert {"never", "k", "helperE"} <= dead


class TestTheHopsThemselves:
    def test_only_references_onto_a_function_or_method_hop(self) -> None:
        from hypergumbo_core.cli import value_reference_hops

        nodes = [
            {"id": "f", "kind": "function"},
            {"id": "m", "kind": "method"},
            {"id": "c", "kind": "class"},
            {"id": "v", "kind": "variable"},
            {"id": "file", "kind": "file"},
        ]
        edges = [
            {"type": "references", "src": "file", "dst": "f"},
            {"type": "references", "src": "f", "dst": "m"},
            {"type": "references", "src": "f", "dst": "c"},
            {"type": "references", "src": "f", "dst": "v"},
            {"type": "references", "src": "f", "dst": "external_not_a_node"},
            {"type": "imports", "src": "file", "dst": "f"},
            {"type": "module_attr_ref", "src": "file", "dst": "m"},
        ]

        assert value_reference_hops(nodes, edges) == [("file", "f"), ("f", "m")]

    def test_a_value_read_only_from_a_test_is_test_only(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        # ``_y -> _x`` is the call evidence python functions need to be reported.
        lib = (
            "def _only_held_by_a_test():\n    return 1\n\n\n"
            "def _x():\n    return 1\n\n\n"
            "def _y():\n    return _x()\n"
        )
        test = (
            "from lib import _only_held_by_a_test\n\n\n"
            "def test_holds():\n"
            "    assert callable(_only_held_by_a_test)\n"
        )
        out, bm = _analyze(tmp_path, {"lib.py": lib, "test_lib.py": test})
        assert ("test_holds", "_only_held_by_a_test") in _ref_pairs(bm)

        result = _dead(out, capsys, seeds="production")

        by_name = {r["name"]: r for r in result["dead_candidates"]}
        assert by_name["_only_held_by_a_test"]["reachability"] == "test_only"
