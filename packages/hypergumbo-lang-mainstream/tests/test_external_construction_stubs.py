# SPDX-License-Identifier: AGPL-3.0-or-later
"""A construction of a type the run does not declare is still a construction.

``new Map()``, ``new Client()`` of an imported package, C# ``new List<int>()``
and Ruby ``Pathname.new(p)`` used to leave no ``instantiates`` edge (JS / TS,
C#) or a plain ``calls`` edge (Ruby). Each is now the unresolved
``instantiates`` stub that Java, PHP, Scala and Python already report, with
the module the import names where one does. A construction of a class the
run declares lands where it did.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hypergumbo_lang_mainstream.csharp import analyze_csharp
from hypergumbo_lang_mainstream.js_ts import analyze_javascript
from hypergumbo_lang_mainstream.ruby import analyze_ruby


def _constructions(result: Any) -> dict[int, tuple[str, bool, Any]]:
    """line -> (target as ``module:name`` for a stub or the symbol's name,
    resolved?, argument count) of every ``instantiates`` edge."""
    names = {s.id: s.name for s in result.symbols}
    found: dict[int, tuple[str, bool, Any]] = {}
    for edge in result.edges:
        if edge.edge_type != "instantiates":
            continue
        target = names.get(edge.dst) or ":".join(
            (edge.dst.split(":")[1], edge.dst.split(":")[-2]),
        )
        found[edge.line] = (target, edge.is_resolved, (edge.meta or {}).get("argument_count"))
    return found


JS = """\
const { Client } = require("pg");
const net = require("net");
import { Pool as P } from "pg";
import * as ws from "ws";
class Local { constructor() {} }
function run() {
    const m = new Map();
    const l = new Local();
    const c = new Client();
    const s = new net.Socket();
    const p = new P();
    const w = new ws.WebSocketServer({ port: 1 });
    const d = new (pick())();
}
"""


@pytest.mark.parametrize("name", ["main.js", "main.ts"])
def test_js_ts_new_of_a_library_class_is_a_stub_under_its_module(
    tmp_path: Path, name: str,
) -> None:
    (tmp_path / name).write_text(JS)
    sites = _constructions(analyze_javascript(tmp_path))
    # A stub states how many arguments the construction writes; a resolved
    # construction (``Local``) states none.
    assert sites[7] == ("external:Map", False, 0)  # a global: no module is known
    assert sites[8] == ("Local", True, None)
    assert sites[9] == ("pg:Client", False, 0)  # a destructured require
    assert sites[10] == ("net:Socket", False, 0)  # through a namespace binding
    assert sites[11] == ("pg:Pool", False, 0)  # the exported name, not the alias
    assert sites[12] == ("ws:WebSocketServer", False, 1)
    assert 13 not in sites  # ``new (pick())()`` names no class
    stub = next(
        e for e in analyze_javascript(tmp_path).edges
        if e.edge_type == "instantiates" and e.line == 9
    )
    assert stub.evidence_type == "ast_new"
    assert stub.dst_ref is not None and (stub.dst_ref.module_path, stub.dst_ref.name) == ("pg", "Client")
    # Marked as the construction it is: the catalogue gate reads this to keep
    # ``new URL(s)`` from matching the attribute row ``document.URL``.
    assert (stub.meta or {})["call_construct"] == "constructor"


def test_js_new_of_an_imported_function_is_a_stub_under_its_file(tmp_path: Path) -> None:
    """A constructor FUNCTION of another file is no class symbol: the
    construction is reported under the module the import names."""
    (tmp_path / "foo.js").write_text("export function Foo() { this.x = 1; }\n")
    (tmp_path / "main.js").write_text(
        'import { Foo } from "./foo";\nfunction run() {\n    return new Foo();\n}\n',
    )
    assert _constructions(analyze_javascript(tmp_path))[3] == ("foo:Foo", False, 0)


CSHARP = """\
using System.Collections.Generic;
namespace App {
    public class Local { public Local() {} }
    public class Box<T> { public Box() {} public Box(T v) {} }
    public class Plain { }
    public class Main {
        public static void Run() {
            var xs = new List<int>();
            var l = new Local();
            var sb = new System.Text.StringBuilder(16);
            var b = new Box<int>(3);
            var p = new App.Plain();
            var q = new Plain { };
            var g = new global::System.Uri("x");
            var arr = new int[3];
            var m = new Dictionary<string, List<int>> { };
            var o = new object();
            var n = new int?(5);
        }
    }
}
"""


def test_csharp_new_of_a_library_type_is_a_stub_with_its_argument_count(
    tmp_path: Path,
) -> None:
    (tmp_path / "Main.cs").write_text(CSHARP)
    sites = _constructions(analyze_csharp(tmp_path))
    assert sites[8] == ("external:List", False, 0)  # type arguments dropped
    # A class the run declares: the type (its constructor is a ``calls``).
    assert sites[9] == ("Local", True, None)
    # Written through its namespace: reported as written.
    assert sites[10] == ("external:System.Text.StringBuilder", False, 1)
    # A generic class the run declares: bound as a plain name is.
    assert sites[11] == ("Box", True, None)
    # A declared class written through its namespace goes to the linkers.
    assert sites[12] == ("external:App.Plain", False, 0)
    assert sites[13] == ("Plain", True, None)
    assert sites[14] == ("external:System.Uri", False, 1)  # ``global::`` removed
    assert 15 not in sites  # an array is no object creation
    assert sites[16] == ("external:Dictionary", False, 0)  # ``new T { }`` passes none
    assert sites[17] == ("external:object", False, 0)  # a keyword type
    assert 18 not in sites  # ``new int?(5)``: a nullable names no type to report
    stubs = [
        e for e in analyze_csharp(tmp_path).edges
        if e.edge_type == "instantiates" and not e.is_resolved
    ]
    assert {(e.meta or {}).get("call_construct") for e in stubs} == {"constructor"}
    assert {e.evidence_type for e in stubs} == {"ast_new"}


RUBY = """\
require "pathname"
class Local
  def initialize; end
end
def run
  p = Pathname.new("x")
  l = Local.new
  s = Set.new
  j = JSON.parse("{}")
end
"""


def test_ruby_new_on_a_constant_the_project_does_not_declare_is_a_construction(
    tmp_path: Path,
) -> None:
    (tmp_path / "main.rb").write_text(RUBY)
    result = analyze_ruby(tmp_path)
    sites = _constructions(result)
    # The target is still the constant's ``new``, which the catalogue rows key.
    assert sites[6] == ("Pathname:new", False, None)
    assert sites[7] == ("Local", True, None)  # the class; its ``initialize`` is a call
    assert sites[8] == ("Set:new", False, None)
    assert 9 not in sites
    by_line = {e.line: e for e in result.edges if e.edge_type in ("calls", "instantiates")}
    assert by_line[6].evidence_type == "ast_new"
    assert (by_line[6].meta or {})["call_construct"] == "constructor"
    # Any other call on such a constant is the call it was.
    assert by_line[9].edge_type == "calls"
    assert by_line[9].evidence_type == "ast_call_direct"
    assert (by_line[9].meta or {})["call_construct"] == "method"
