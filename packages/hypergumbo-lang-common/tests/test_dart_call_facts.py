# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/dart.py
"""What the Dart analyzer binds itself and what it reports (ADR-0064).

Dart reads a name at a call lexically (a local, a member the enclosing type
declares, a top-level declaration of the caller's library and its parts), then
through the library's imports; a name found nowhere inside an instance member
is ``this.name``. The analyzer binds what the caller's own library decides: a
local function (``lexical_scope``), the enclosing type's method
(``own_type``), the library's function (``same_module``), and a construction
whose class the library declares or an import names. Every other call is a
stub with the facts of its site. Each file hands over a table of FILES built
from its imports, exports and parts, which the shared linkers read.

The first part pins each route at the analyzer, with a NAMESAKE in another
file that a bind by name would pick; the second runs the whole pipeline
(``run_behavior_map``), with the namesake's file sorting first and last.
"""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.import_scope import MODULES_ARE_FILES
from hypergumbo_core.ir import Edge
from hypergumbo_lang_common.dart import analyze_dart


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _edges(root: Path, files: dict[str, str], caller: str, path: str = "lib/main.dart") -> list[Edge]:
    """The call-family edges of the symbol ``caller`` of ``path``."""
    result = analyze_dart(_write(root, files))
    src = next(s.id for s in result.symbols if s.name == caller and s.path == path)
    return [e for e in result.edges if e.edge_type in ("calls", "instantiates") and e.src == src]


def _bound(edges: list[Edge]) -> list[tuple[str, str, str, str]]:
    """(edge type, file, target name, mark) of each resolved edge, in line order."""
    return [
        (e.edge_type, e.dst.split(":")[1], e.dst.split(":")[-2], e.resolved_by)
        for e in sorted(edges, key=lambda e: (e.line, e.dst)) if e.is_resolved
    ]


_FACTS = ("call_construct", "argument_count", "receiver_type_hint", "qualifier",
          "enclosing_class", "super_receiver")


def _stubs(edges: list[Edge]) -> list[tuple[str, str, dict[str, Any]]]:
    """(edge type, callee name, facts) of each unresolved edge, in line order."""
    return [
        (e.edge_type, e.meta["callee_name"], {k: e.meta[k] for k in _FACTS if k in e.meta})
        for e in sorted(edges, key=lambda e: (e.line, e.dst)) if not e.is_resolved
    ]


_DECOY = (
    "int helper() => 2;\nint shared() => 2;\nint partFn() => 2;\nvoid print(Object o) {}\n"
    "class Db {\n  int save() => 2;\n}\nclass Widget {\n  Widget();\n}\n"
)


# --- bare calls: locals, own members, the library, and everything else ----------


def test_a_bare_call_binds_a_local_function_and_no_value(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {
        "lib/decoy.dart": _DECOY + "int inner() => 2;\nint cb() => 2;\nint v() => 2;\n",
        "lib/main.dart": (
            "void run(Function cb, [Function? opt]) {\n"
            "  int inner() => 1;\n"
            "  var v = () => 1;\n"
            "  inner();\n"
            "  cb();\n"
            "  v();\n"
            "  opt!();\n"
            "  for (var e in [1]) { e(); }\n"
            "  try {} catch (err) { err(); }\n"
            "  try {} on FormatException catch (e, st) { st(); } on StateError { inner(); }\n"
            "  [1].map((x) { x(); return inner(); });\n"
            "}\n"
        ),
    }, "run")
    assert _bound(edges) == [
        ("calls", "lib/main.dart", "inner", "lexical_scope"),
        ("calls", "lib/main.dart", "inner", "lexical_scope"),
        ("calls", "lib/main.dart", "inner", "lexical_scope"),
    ]
    # ``map`` on a list literal: a receiver nobody types here.
    assert _stubs(edges) == [("calls", "map", {"call_construct": "method", "argument_count": 1})]


def test_a_bare_call_binds_the_enclosing_type_s_method_and_reports_the_rest(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {
        "lib/decoy.dart": _DECOY + "int tick() => 2;\nint go() => 2;\n",
        "lib/main.dart": (
            "class Runner {\n"
            "  Function? field;\n"
            "  int get g => 1;\n"
            "  int tick() => 1;\n"
            "  static int st() => 1;\n"
            "  void go() {\n"
            "    tick();\n"
            "    st();\n"
            "    field();\n"
            "    g();\n"
            "    inherited(1, a: 2);\n"
            "    helperLocal();\n"
            "  }\n"
            "  void withLocal() {\n"
            "    int helperLocal() => 1;\n"
            "    helperLocal();\n"
            "  }\n"
            "}\n"
        ),
    }, "Runner.go")
    assert _bound(edges) == [
        ("calls", "lib/main.dart", "Runner.tick", "own_type"),
        ("calls", "lib/main.dart", "Runner.st", "own_type"),
    ]
    # A local function of another method is no member of the type.
    assert _stubs(edges) == [
        ("calls", "inherited", {"call_construct": "function", "argument_count": 2, "enclosing_class": "Runner"}),
        ("calls", "helperLocal", {"call_construct": "function", "argument_count": 0, "enclosing_class": "Runner"}),
    ]


def test_a_bare_call_binds_the_library_s_function_its_parts_included(tmp_path: Path) -> None:
    files = {
        "lib/decoy.dart": _DECOY,
        "lib/main.dart": (
            "library app.main;\n"
            "import 'decoy.dart' show print;\n"
            "part 'main_part.dart';\n"
            "part 'named_part.dart';\n"
            "int helper() => 1;\n"
            "final value = 1;\n"
            "void run() {\n"
            "  helper();\n"
            "  partFn();\n"
            "  named();\n"
            "  value();\n"
            "  print('x');\n"
            "  unknown();\n"
            "}\n"
        ),
        "lib/main_part.dart": "part of 'main.dart';\n\nint partFn() => 1;\nvoid inPart() { helper(); }\n",
        "lib/named_part.dart": "part of app.main;\n\nint named() => 1;\n",
    }
    edges = _edges(tmp_path, files, "run")
    assert _bound(edges) == [
        ("calls", "lib/main.dart", "helper", "same_module"),
        ("calls", "lib/main_part.dart", "partFn", "same_module"),
        ("calls", "lib/named_part.dart", "named", "same_module"),
    ]
    # ``print`` is shown from an import: the stub names its uri.
    assert _stubs(edges) == [
        ("calls", "print", {"call_construct": "function", "argument_count": 1}),
        ("calls", "unknown", {"call_construct": "function", "argument_count": 0}),
    ]
    assert next(e for e in edges if "print" in e.dst).dst.startswith("dart:decoy.dart:")
    in_part = _edges(tmp_path, {}, "inPart", path="lib/main_part.dart")
    assert _bound(in_part) == [("calls", "lib/main.dart", "helper", "same_module")]


def test_a_call_in_every_position_is_read(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"lib/main.dart": (
        "int f(int x) => x;\n"
        "Future<int> g() async => 1;\n"
        "int run()\n"
        "{\n"
        "  var a = f(1);\n"
        "  a = f(2);\n"
        "  print('${f(3)}');\n"
        "  [f(4)];\n"
        "  if (f(5) > 0) {}\n"
        "  g().then((v) => f(v));\n"
        "  return f(f(6));\n"
        "}\n"
        "Future<void> later() async { await g(); }\n"
        "int short() => f(7);\n"
    )}, "run")
    assert [b[2] for b in _bound(edges)].count("f") == 8
    assert ("calls", "lib/main.dart", "g", "same_module") in _bound(edges)


def test_calls_outside_a_function_are_the_type_s_or_the_file_s(tmp_path: Path) -> None:
    result = analyze_dart(_write(tmp_path, {"lib/main.dart": (
        "int f() => 1;\n"
        "final top = f();\n"
        "class Box {\n"
        "  final int v = f();\n"
        "  int get got => f();\n"
        "  set put(int x) { f(); }\n"
        "  Box() { f(); new Box.other(1); }\n"
        "  Box.named() : this.other(f());\n"
        "  Box.other(int x);\n"
        "  Box.bodied() : v = f() { f(); }\n"
        "}\n"
        "@Deprecated(f())\n"
        "@Box.other(Box.s())\n"
        "@Wrap(const Box.other(1))\n"
        "void annotated() {}\n"
    )}))
    calls = [e for e in result.edges if e.edge_type == "calls"]
    by_id = {s.id: s for s in result.symbols}
    callers = sorted(by_id[e.src].name if e.src in by_id else e.src.split(":")[1] for e in calls)
    # A constructor's body, its initializer list and its redirection are the
    # constructor's (WI-sujon); an annotation's arguments are read by no one.
    assert callers == ["Box", "Box.Box", "Box.Box.bodied", "Box.Box.bodied", "Box.Box.named",
                       "Box.got", "Box.put", "lib/main.dart"]


# --- calls on a receiver ------------------------------------------------------------


def test_a_method_call_reports_the_receiver_s_written_type(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {
        "lib/decoy.dart": _DECOY,
        "lib/db.dart": "class Db {\n  int save() => 1;\n  Db make() => this;\n}\n",
        "lib/main.dart": (
            "import 'db.dart' as p;\n"
            "import 'db.dart';\n"
            "Db top = Db();\n"
            "var untypedTop = 1;\n"
            "Db factory() => Db();\n"
            "class Holder {\n"
            "  Db field = Db();\n"
            "  void run(Db param, p.Db prefixed, {Db? named}) {\n"
            "    param.save();\n"
            "    prefixed.save();\n"
            "    named?.save();\n"
            "    Db local = param;\n"
            "    local.save();\n"
            "    var built = new Db();\n"
            "    built.save();\n"
            "    var made = factory();\n"
            "    made.save();\n"
            "    Db localFactory() => Db();\n"
            "    var byLocal = localFactory();\n"
            "    byLocal.save();\n"
            "    var nav = param.make();\n"
            "    nav.save();\n"
            "    field.save();\n"
            "    this.field.save();\n"
            "    top.save();\n"
            "    untypedTop.save();\n"
            "    for (Db each in [param]) { each.save(); }\n"
            "    param..save()..make();\n"
            "    new Db().save();\n"
            "    var x;\n"
            "    var fromUntyped = x.make();\n"
            "    fromUntyped.save();\n"
            "    x.save();\n"
            "    param.make().save();\n"
            "  }\n"
            "}\n"
        ),
    }, "Holder.run")
    hints = [s[2].get("receiver_type_hint") for s in _stubs(edges) if s[1] == "save"]
    assert hints == ["Db", "p.Db", "Db", "Db", "Db", "Db", "Db", "Db", "Db", "Db", "Db", None,
                     "Db", "Db", "Db", None, None, None]
    assert all(s[2]["call_construct"] == "method" for s in _stubs(edges))


def test_this_and_super(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"lib/main.dart": (
        "class Base {\n  void up() {}\n}\n"
        "class Kid extends Base {\n"
        "  int f = 1;\n"
        "  void own() {}\n"
        "  void run() {\n"
        "    this.own();\n"
        "    this.up();\n"
        "    this.f();\n"
        "    super.up();\n"
        "  }\n"
        "}\n"
    )}, "Kid.run")
    assert _bound(edges) == [("calls", "lib/main.dart", "Kid.own", "own_type")]
    assert _stubs(edges) == [
        ("calls", "up", {"call_construct": "method", "argument_count": 0, "enclosing_class": "Kid"}),
        ("calls", "up", {"call_construct": "method", "argument_count": 0, "enclosing_class": "Kid",
                         "super_receiver": True}),
    ]


def test_a_call_named_by_its_owner_reports_the_qualifier(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {
        "lib/decoy.dart": _DECOY,
        "lib/util.dart": "int shared() => 1;\nclass Svc {\n  static int make() => 1;\n}\n",
        "lib/main.dart": (
            "import 'util.dart' as u;\n"
            "import 'util.dart' show Svc;\n"
            "class Own {\n  static int s() => 1;\n}\n"
            "void run() {\n"
            "  u.shared();\n"
            "  u.Svc.make();\n"
            "  Svc.make();\n"
            "  Own.s();\n"
            "  Ghost.s();\n"
            "  u.nothing.x();\n"
            "}\n"
        ),
    }, "run")
    assert [(s[1], s[2].get("qualifier"), s[2]["call_construct"]) for s in _stubs(edges)] == [
        ("shared", "u", "function"), ("make", "u.Svc", "function"), ("make", "Svc", "function"),
        ("s", "Own", "function"), ("s", None, "method"), ("x", None, "method"),
    ]
    assert next(e for e in edges if "shared" in e.dst).dst.startswith("dart:util.dart:")


def test_unread_callees_make_nothing(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"lib/main.dart": (
        "Function f() => () {};\n"
        "void run(List<Function> fs) {\n"
        "  f()();\n"
        "  fs[0]();\n"
        "  (f)();\n"
        "  fs..[0]..clear();\n"
        "}\n"
    )}, "run")
    assert _bound(edges) == [("calls", "lib/main.dart", "f", "same_module")]
    assert [s[1] for s in _stubs(edges)] == ["clear"]


# --- constructions --------------------------------------------------------------------


def test_a_construction_binds_the_class_the_library_or_an_import_names(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {
        "lib/decoy.dart": _DECOY + "class Own {}\nclass Thing {}\n",
        "lib/a.dart": "class Thing {\n  Thing.named();\n}\nclass Tie {}\n",
        "lib/b.dart": "class Tie {}\n",
        "lib/barrel.dart": "export 'deep.dart';\n",
        "lib/deep.dart": "class Deep {}\n",
        "lib/main.dart": (
            "import 'a.dart' as p;\n"
            "import 'a.dart';\n"
            "import 'b.dart';\n"
            "import 'barrel.dart';\n"
            "class Own {\n  const Own();\n}\n"
            "void run() {\n"
            "  new Own();\n"
            "  const Own();\n"
            "  new Thing.named();\n"
            "  new p.Thing();\n"
            "  new p.Thing.named();\n"
            "  new Deep();\n"
            "  new Tie();\n"
            "  new Ghost(1);\n"
            "  new p.Ghost();\n"
            "}\n"
        ),
    }, "run")
    assert _bound(edges) == [
        ("instantiates", "lib/main.dart", "Own", "same_module"),
        ("instantiates", "lib/main.dart", "Own", "same_module"),
        ("instantiates", "lib/a.dart", "Thing", "import"),
        ("instantiates", "lib/a.dart", "Thing", "import"),
        ("instantiates", "lib/a.dart", "Thing", "import"),
        ("instantiates", "lib/deep.dart", "Deep", "import"),
    ]
    assert _stubs(edges) == [
        ("instantiates", "Tie", {"call_construct": "constructor", "argument_count": 0}),
        ("instantiates", "Ghost", {"call_construct": "constructor", "argument_count": 1}),
        ("instantiates", "Ghost", {"call_construct": "constructor", "argument_count": 0,
                                   "qualifier": "p"}),
    ]


def test_a_package_uri_names_the_package_s_lib_file(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {
        "pkg/pubspec.yaml": "name: app\n",
        "other/pubspec.yaml": "name: 'twice'\n",
        "again/pubspec.yaml": "name: twice\n",
        "noname/pubspec.yaml": "description: x\n",
        "pkg/lib/src/model.dart": "class Model {}\n",
        "pkg/lib/decoy.dart": "class Model {}\n",
        "pkg/lib/main.dart": "import 'package:app/src/model.dart';\nvoid run() { new Model(); }\n",
    }, "run", path="pkg/lib/main.dart")
    assert _bound(edges) == [("instantiates", "pkg/lib/src/model.dart", "Model", "import")]


# --- stubs of one callee from one caller -----------------------------------------------


def test_stubs_of_one_callee_and_caller_state_a_count_only_when_all_sites_agree(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"lib/main.dart": (
        "void run() {\n  a(1);\n  a(1, 2);\n  b(1);\n  b(2);\n}\n"
    )}, "run")
    assert [(s[1], s[2].get("argument_count")) for s in _stubs(edges)] == [
        ("a", None), ("a", None), ("b", 1), ("b", 1)]


# --- the table ---------------------------------------------------------------------------


def test_every_file_hands_over_a_table_and_a_part_has_its_library_s(tmp_path: Path) -> None:
    result = analyze_dart(_write(tmp_path, {
        "lib/util.dart": "int u() => 1;\n",
        "lib/main.dart": "import 'util.dart';\npart 'p.dart';\npart 'gone.dart';\n",
        "lib/p.dart": "part of 'main.dart';\n",
        "lib/lost.dart": "part of 'nowhere.dart';\n",
        "lib/anon.dart": "part of no.such.lib;\n",
    }))
    scopes = result.import_scopes
    assert set(scopes) == {"lib/util.dart", "lib/main.dart", "lib/p.dart", "lib/lost.dart", "lib/anon.dart"}
    assert all(s.module_kind == MODULES_ARE_FILES for s in scopes.values())
    assert scopes["lib/main.dart"].wildcard_modules == (
        "lib/util.dart", "lib/p.dart", "lib/gone.dart")
    assert scopes["lib/p.dart"].wildcard_modules == ("lib/util.dart", "lib/gone.dart", "lib/main.dart")
    assert scopes["lib/util.dart"].wildcard_modules == ()


# --- a variable's type closes with its function (WI-donoz) ------------------------------


@pytest.mark.parametrize("first", ["typed", "untyped"])
def test_a_local_s_or_a_parameter_s_type_is_its_function_s(tmp_path: Path, first: str) -> None:
    functions = {
        "typed": "void typed(Db db) {\n  var local = new Db();\n  db.save();\n  local.save();\n}\n",
        "untyped": "void untyped() {\n  var db = make();\n  var local = make();\n  db.save();\n  local.save();\n}\n",
    }
    order = [first, *(f for f in functions if f != first)]
    result = analyze_dart(_write(tmp_path, {"lib/main.dart": (
        "class Db {\n  int save() => 1;\n}\ndynamic make() => null;\n"
        "class Holder {\n  Db field = Db();\n  void m(Db held) {\n"
        "    void inner() { held.save(); }\n    [1].forEach((x) { held.save(); });\n  }\n}\n"
        + "".join(functions[f] for f in order)
    )}))
    hints: dict[str, list[Any]] = {}
    by_id = {s.id: s.name for s in result.symbols}
    for e in sorted(result.edges, key=lambda e: e.line):
        if e.edge_type == "calls" and not e.is_resolved and e.meta["callee_name"] == "save":
            hints.setdefault(by_id[e.src], []).append(e.meta.get("receiver_type_hint"))
    # A closure and a local function see the parameters of the function around them.
    assert hints == {"typed": ["Db", "Db"], "untyped": [None, None],
                     "Holder.inner": ["Db"], "Holder.m": ["Db"]}


# --- a construction written as a call (WI-sujon) ------------------------------------------


def test_a_call_of_a_class_is_a_construction(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {
        "lib/decoy.dart": _DECOY + "class Own {}\n",
        "lib/a.dart": "class Thing {\n  Thing();\n  Thing.named();\n  static int s() => 1;\n}\nclass Tie {}\n",
        "lib/b.dart": "class Tie {}\nint free() => 1;\n",
        "lib/main.dart": (
            "import 'a.dart' as p;\n"
            "import 'a.dart';\n"
            "import 'b.dart';\n"
            "class Own {\n  Own();\n  Own.named();\n  static int s() => 1;\n}\n"
            "void run() {\n"
            "  Own();\n"
            "  Own.named();\n"
            "  Own.s();\n"
            "  Thing(1);\n"
            "  p.Thing();\n"
            "  Thing.named();\n"
            "  p.Thing.named();\n"
            "  Thing.s();\n"
            "  Tie();\n"
            "  Tie.make();\n"
            "  free();\n"
            "}\n"
        ),
    }, "run")
    assert _bound(edges) == [
        ("instantiates", "lib/main.dart", "Own", "same_module"),
        ("instantiates", "lib/main.dart", "Own", "same_module"),
        ("instantiates", "lib/a.dart", "Thing", "import"),
        ("instantiates", "lib/a.dart", "Thing", "import"),
        ("instantiates", "lib/a.dart", "Thing", "import"),
        ("instantiates", "lib/a.dart", "Thing", "import"),
    ]
    assert _stubs(edges) == [
        ("calls", "s", {"call_construct": "function", "argument_count": 0, "qualifier": "Own"}),
        ("calls", "s", {"call_construct": "function", "argument_count": 0, "qualifier": "Thing"}),
        ("instantiates", "Tie", {"call_construct": "constructor", "argument_count": 0}),
        ("calls", "make", {"call_construct": "function", "argument_count": 0, "qualifier": "Tie"}),
        ("calls", "free", {"call_construct": "function", "argument_count": 0}),
    ]


def test_a_construction_written_as_a_call_types_its_value(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {
        "lib/db.dart": "class Db {\n  Db();\n  Db.named();\n  int save() => 1;\n}\n",
        "lib/main.dart": (
            "import 'db.dart' as p;\n"
            "import 'db.dart';\n"
            "void run() {\n"
            "  var a = Db();\n"
            "  a.save();\n"
            "  var b = p.Db();\n"
            "  b.save();\n"
            "  var c = Db.named();\n"
            "  c.save();\n"
            "  Db().save();\n"
            "}\n"
        ),
    }, "run")
    hints = [s[2].get("receiver_type_hint") for s in _stubs(edges) if s[1] == "save"]
    assert hints == ["Db", "p.Db", "Db", "Db"]


# --- end to end: the shared linkers read the table --------------------------------------


def _survey(root: Path) -> dict[str, Any]:
    out = root.parent / f"{root.name}.json"
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        run_behavior_map(root, out_path=out, progress=False, enable_handler_slices=False,
                         no_sketch_fan_out=True, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _reached(data: dict[str, Any], caller: str) -> dict[str, tuple[str, str | None]]:
    """callee name -> (the file of the declaration reached, or "unresolved"; its mark)."""
    nodes = {n["id"]: n for n in data["nodes"]}
    src = {n["id"] for n in data["nodes"] if n.get("language") == "dart" and n["name"] == caller}
    out: dict[str, tuple[str, str | None]] = {}
    for e in data["edges"]:
        meta = e.get("meta") or {}
        if e["src"] not in src or e["type"] not in ("calls", "instantiates") or meta.get("superseded_by"):
            continue
        dst = nodes.get(e["dst"]) or {}
        if e.get("is_resolved") and dst.get("path"):
            out[dst["name"].split(".")[-1]] = (dst["path"], meta.get("resolved_by"))
        else:
            out.setdefault(meta.get("callee_name") or e["dst"].split(":")[-2], ("unresolved", None))
    return out


@pytest.mark.parametrize("decoy", ["a_other", "z_other"])
def test_end_to_end_each_call_reaches_what_dart_resolves(tmp_path: Path, decoy: str) -> None:
    root = _write(tmp_path / "t", {
        "lib/util.dart": "int imported() => 1;\nint shared() => 1;\nclass Db {\n  int save() => 1;\n}\n",
        f"lib/{decoy}.dart": _DECOY + "int imported() => 2;\nint own() => 2;\n",
        "lib/main.dart": (
            "import 'util.dart';\n"
            f"import '{decoy}.dart' as o;\n"
            "part 'main_part.dart';\n"
            "int own() => 1;\n"
            "dynamic make() => null;\n"
            "void run(Db db) {\n"
            "  own();\n"
            "  imported();\n"
            "  o.shared();\n"
            "  db.save();\n"
            "  partFn();\n"
            "  print('x');\n"
            "  var x = make();\n"
            "  x.untyped();\n"
            "  new o.Widget();\n"
            "}\n"
        ),
        "lib/main_part.dart": "part of 'main.dart';\nint partFn() => 1;\n",
    })
    reached = _reached(_survey(root), "run")
    assert reached == {
        "own": ("lib/main.dart", "same_module"),
        "imported": ("lib/util.dart", "import"),
        "shared": (f"lib/{decoy}.dart", "import"),
        "save": ("lib/util.dart", "receiver_type"),
        "partFn": ("lib/main_part.dart", "same_module"),
        "print": ("unresolved", None),
        "make": ("lib/main.dart", "same_module"),
        "untyped": ("unresolved", None),
        "Widget": (f"lib/{decoy}.dart", "import"),
    }


@pytest.mark.parametrize("decoy", ["a_other", "z_other"])
def test_end_to_end_an_inherited_member_follows_dart_s_lookup_order(tmp_path: Path, decoy: str) -> None:
    """WI-riroz: the class, its ``with`` mixins right to left, then the
    superclass; ``implements`` gives no body. A namesake in a file the caller
    does not import binds nothing."""
    root = _write(tmp_path / "t", {
        "lib/util.dart": (
            "class Base {\n  int baseM() => 1;\n  int both() => 1;\n}\n"
            "mixin M1 {\n  int both() => 1;\n  int mixed() => 1;\n}\n"
            "mixin M2 {\n  int mixed() => 1;\n}\n"
            "abstract class Face {\n  int faced();\n}\n"
        ),
        f"lib/{decoy}.dart": "int baseM() => 2;\nint mixed() => 2;\nint faced() => 2;\n",
        "lib/main.dart": (
            "import 'util.dart';\n"
            "class Kid extends Base with M1, M2 implements Face {\n"
            "  int faced() => 1;\n"
            "  void run() {\n"
            "    baseM();\n"
            "    both();\n"
            "    mixed();\n"
            "  }\n"
            "  void up() { super.both(); }\n"
            "}\n"
            "void typed(Kid k) { k.mixed(); }\n"
        ),
    })
    data = _survey(root)
    assert _reached(data, "Kid.run") == {
        "baseM": ("lib/util.dart", "own_type"),
        "both": ("lib/util.dart", "own_type"),
        "mixed": ("lib/util.dart", "own_type"),
    }
    nodes = {n["id"]: n for n in data["nodes"]}
    targets = {
        (nodes[e["src"]]["name"], nodes[e["dst"]]["name"]) for e in data["edges"]
        if e["type"] == "calls" and e.get("is_resolved") and e["dst"] in nodes and e["src"] in nodes
    }
    assert {("Kid.run", "M1.both"), ("Kid.run", "M2.mixed"), ("Kid.up", "M1.both"),
            ("typed", "M2.mixed")} <= targets


@pytest.mark.parametrize("decoy", ["a_other", "z_other"])
def test_end_to_end_two_imports_under_one_prefix_are_one_namespace(tmp_path: Path, decoy: str) -> None:
    """Dart Language Specification, "Imports" (step one for prefixed imports):
    the imports that share a prefix are conflict-merged into one namespace.
    A name one of them provides is bound; a name both provide as different
    declarations is a conflict (unresolved); one declaration reached through
    both (a re-export) is no conflict."""
    root = _write(tmp_path / "t", {
        "lib/a.dart": "export 'shared.dart';\nint onlyA() => 1;\nint both() => 1;\nclass OnlyA {}\n",
        "lib/b.dart": "export 'shared.dart';\nint onlyB() => 1;\nint both() => 2;\nclass Db {\n  int save() => 1;\n}\n",
        "lib/shared.dart": "int sameDecl() => 1;\n",
        f"lib/{decoy}.dart": "int onlyA() => 2;\nint onlyB() => 2;\nclass OnlyA {}\nclass Db {\n  int save() => 2;\n}\n",
        "lib/main.dart": (
            "import 'a.dart' as p;\n"
            "import 'b.dart' as p;\n"
            "void run(p.Db db) {\n"
            "  p.onlyA();\n"
            "  p.onlyB();\n"
            "  p.both();\n"
            "  p.sameDecl();\n"
            "  new p.OnlyA();\n"
            "  db.save();\n"
            "}\n"
        ),
    })
    data = _survey(root)
    assert _reached(data, "run") == {
        "onlyA": ("lib/a.dart", "import"),
        "onlyB": ("lib/b.dart", "import"),
        "both": ("unresolved", None),
        "sameDecl": ("lib/shared.dart", "import"),
        "OnlyA": ("lib/a.dart", "import"),
        "save": ("lib/b.dart", "receiver_type"),
    }


def test_a_shared_prefix_is_a_namespace_group_in_the_table(tmp_path: Path) -> None:
    result = analyze_dart(_write(tmp_path, {
        "lib/a.dart": "int a() => 1;\n", "lib/b.dart": "int b() => 1;\n",
        "lib/main.dart": "import 'a.dart' as p;\nimport 'b.dart' as p;\nimport 'a.dart' as q;\n",
    }))
    table = result.import_scopes["lib/main.dart"]
    assert table.namespaces("p") == ("lib/a.dart", "lib/b.dart")
    assert table.namespace("p") is None and table.namespace("q") == "lib/a.dart"
