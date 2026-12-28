# SPDX-License-Identifier: AGPL-3.0-or-later
"""In the written map, a stub of several call sites states no one site's receiver.

Through ``run_behavior_map``: the analyzer, every linker, the fold and
finalize, as a survey runs them.

* Java: ``s.get()`` on a ``Store``, ``c.get("k")`` on a ``Cache`` and a bare
  ``get()`` in one method are one unresolved edge to ``get``. The type, the
  enclosing class with its id, and the argument count differ by site: each
  is a ``<key>_values`` list, with ``None`` for a site that did not say, and
  no singular key.
* Java, the control: two calls on two ``Store`` values with one argument
  each agree, and keep the singular keys.
* C++: ``new B()`` beside ``new B(1, 2)`` is one construction stub whose
  argument count is the list of both.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hypergumbo_core.cli import run_behavior_map

_JAVA = """\
package app;

class App extends Base {
    void run(Store s, Cache c) {
        s.get();
        c.get("k");
        get();
    }

    void twice(Store s, Store t) {
        s.put(1);
        t.put(2);
    }
}
"""

_CPP = """\
#include "thing.h"

void f() {
    auto p = new B();
    auto q = new B(1, 2);
}
"""


def _stub_meta(tmp_path: Path, files: dict[str, str], caller: str, callee: str) -> dict[str, Any]:
    repo = tmp_path / "repo"
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    out = tmp_path / "hg.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    data = json.loads(out.read_text())
    nodes = {n["id"]: n for n in data["nodes"]}
    (edge,) = [
        e for e in data["edges"]
        if e["type"] in ("calls", "instantiates") and not e.get("is_resolved")
        and nodes[e["src"]]["name"] == caller
        and (e.get("meta") or {}).get("callee_name") == callee
    ]
    meta: dict[str, Any] = edge["meta"]
    return meta


def test_java_three_sites_on_three_receivers(tmp_path: Path) -> None:
    meta = _stub_meta(tmp_path, {"src/App.java": _JAVA}, "App.run", "get")
    assert meta["call_lines"] == [5, 6, 7]
    assert meta["receiver_type_hint_values"] == [None, "Cache", "Store"]
    assert meta["enclosing_class_values"] == [None, "App"]
    assert [v and v.rsplit(":", 2)[-2] for v in meta["enclosing_class_id_values"]] == [None, "App"]
    assert meta["argument_count_values"] == [0, 1]
    for key in ("receiver_type_hint", "enclosing_class", "enclosing_class_id", "argument_count"):
        assert key not in meta


def test_java_sites_that_agree_keep_the_one_key(tmp_path: Path) -> None:
    meta = _stub_meta(tmp_path, {"src/App.java": _JAVA}, "App.twice", "put")
    assert meta["call_lines"] == [11, 12]
    assert meta["receiver_type_hint"] == "Store" and meta["argument_count"] == 1
    # The two sites agree on every fact but where the callee's name is written.
    assert [key for key in meta if key.endswith("_values")] == ["callee_token_values"]


def test_cpp_two_constructions_with_different_argument_counts(tmp_path: Path) -> None:
    meta = _stub_meta(tmp_path, {"src/m.cpp": _CPP}, "f", "B")
    assert meta["call_lines"] == [4, 5]
    assert meta["argument_count_values"] == [0, 2]
    assert "argument_count" not in meta
