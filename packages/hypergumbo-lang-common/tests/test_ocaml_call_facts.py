# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/ocaml.py
"""What the OCaml analyzer binds itself and what it reports (ADR-0064, batch 5e).

The analyzer binds a call only where OCaml's scoping makes a declaration of
the caller's OWN file the callee (``_OcamlScopes``): a bare name to the
binding in scope at the call (``lexical_scope``: a ``let ... in`` around it,
an item written earlier in an enclosing structure, ``let rec`` / ``and``),
and ``M.f`` with ``M`` a structure of the file in scope there, followed
through aliases, functor applications and ``include``s of the file's own
structures (``qualified``). A name a parameter, a pattern, a local value or
an ``external`` binds is no call of a declaration: no edge, no stub. Every
other call is a stub: the callee, the qualifier as written (also the stub's
module slot, so that ``A.f`` and ``B.f`` of one caller stay two stubs), and,
for a bare name met by an ``open`` the analyzer cannot list, that open's
module as the qualifier. The file's table (``ImportScope`` of FILES: a
compilation unit is a file, ``foo.ml`` is ``Foo``) says which file each
module name it writes stands for, and its top-level opens; the shared
linkers decide through it.

The first part pins each route at the analyzer, each with a NAMESAKE in
another file or module that a bind by name would pick; the second runs the
whole pipeline (``run_behavior_map``) in both orders of the files (the
namesakes' directories swapped: a module is named by its file, not its
directory).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.import_scope import MODULES_ARE_FILES
from hypergumbo_core.ir import Edge
from hypergumbo_lang_common.ocaml import analyze_ocaml, ocaml_module_name


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _calls(root: Path, files: dict[str, str], caller: str, path: str = "main.ml") -> list[Edge]:
    """The ``calls`` edges of the symbol named ``caller`` in ``path``."""
    result = analyze_ocaml(_write(root, files))
    src = next(s.id for s in result.symbols if s.name == caller and s.path == path)
    return [e for e in result.edges if e.edge_type == "calls" and e.src == src]


def _bound(edges: list[Edge]) -> list[tuple[str, str, str]]:
    """(file, target name, mark) of each resolved edge, in line order."""
    return [
        (e.dst.split(":")[1], e.dst.split(":")[-2], e.meta["resolved_by"])
        for e in sorted(edges, key=lambda e: e.line) if e.is_resolved
    ]


def _stubs(edges: list[Edge]) -> list[tuple[str, Any]]:
    """(callee name, qualifier) of each unresolved edge, in line order."""
    return [
        (e.meta["callee_name"], e.meta.get("qualifier"))
        for e in sorted(edges, key=lambda e: e.line) if not e.is_resolved
    ]


_OTHER = "let helper x = x\nlet later x = x\nlet own x = x\nmodule A = struct let run x = x end\n"


# --- bare calls: OCaml's lexical scoping ---------------------------------------------


def test_a_bare_call_binds_the_definition_in_scope_and_nothing_else(tmp_path: Path) -> None:
    """The file's own ``own`` (written before the call) is the callee, not
    the namesake of ``other.ml``; ``later`` is defined after the call, so it
    is not in scope there: a bare stub, with no fact."""
    edges = _calls(tmp_path, {
        "other.ml": _OTHER,
        "main.ml": "let own x = x\nlet go y = own y; later y\nlet later x = x\n",
    }, "go")
    assert _bound(edges) == [("main.ml", "own", "lexical_scope")]
    assert _stubs(edges) == [("later", None)]
    (stub,) = [e for e in edges if not e.is_resolved]
    assert stub.dst == "ocaml:external:0-0:later:unresolved"
    assert stub.meta == {"callee_name": "later", "call_construct": "application"}


def test_shadowing_rec_and_and_follow_the_language(tmp_path: Path) -> None:
    """The LAST earlier binding of a name answers; a ``let`` that is not
    ``rec`` does not see itself (its ``f`` is the earlier one); ``let rec``
    and its ``and`` bindings do."""
    files = {
        "main.ml": (
            "let f x = x\n"
            "let f x = f x\n"
            "let rec g x = h x\nand h x = g x\n"
        ),
    }
    result = analyze_ocaml(_write(tmp_path, files))
    lines = {s.id: s.span.start_line for s in result.symbols}
    pairs = sorted(
        (lines[e.src], lines[e.dst], e.meta["resolved_by"])
        for e in result.edges if e.edge_type == "calls" and e.is_resolved
    )
    # f (line 2) calls the f of line 1; g (line 3) calls h (line 4), h g.
    assert pairs == [(2, 1, "lexical_scope"), (3, 4, "lexical_scope"), (4, 3, "lexical_scope")]


def test_a_local_function_binds_and_a_local_value_makes_no_edge(tmp_path: Path) -> None:
    edges = _calls(tmp_path, {
        "other.ml": "let g x = x\nlet f x = x\nlet v x = x\nlet p x = x\nlet s x = x\nlet i x = x\nlet c x = x\n",
        "main.ml": (
            "external c : int -> int = \"c_stub\"\n"
            "let (p, _) = ((fun x -> x), 1)\n"
            "let go f =\n"
            "  let g z = z in\n"
            "  let v = fun x -> x in\n"
            "  g 1; f 2; v 3; p 4; c 5;\n"
            "  (fun s -> s 6) (fun x -> x);\n"
            "  (match Some g with Some m -> m 7 | None -> 0);\n"
            "  for i = 0 to 1 do ignore (i 8) done\n"
        ),
    }, "go")
    # ``g`` is the local function; ``v`` is emitted as a function too (its
    # body is a ``fun``). ``f`` a parameter, ``p`` a pattern, ``c`` an
    # external, ``s`` a ``fun`` parameter, ``m`` a match pattern, ``i`` a
    # ``for`` index: values, not declarations.
    assert _bound(edges) == [("main.ml", "g", "lexical_scope"), ("main.ml", "v", "lexical_scope")]
    assert _stubs(edges) == [("ignore", None)]


def test_a_call_in_no_binding_has_the_file_for_its_caller(tmp_path: Path) -> None:
    """``let () = ...`` declares nothing: the file is the caller (the calls
    made neither an edge nor a stub before)."""
    result = analyze_ocaml(_write(tmp_path, {"main.ml": "let f x = x\nlet () = f 1; g 2\n"}))
    calls = {
        (e.src, e.dst, e.meta.get("resolved_by")) for e in result.edges if e.edge_type == "calls"
    }
    f = next(s for s in result.symbols if s.name == "f")
    assert calls == {
        ("ocaml:main.ml:1-1:file:file", "ocaml:external:0-0:g:unresolved", None),
        ("ocaml:main.ml:1-1:file:file", f.id, "lexical_scope"),
    }


def test_the_stdlib_printers_stay_unreported_unless_the_file_defines_them(tmp_path: Path) -> None:
    edges = _calls(tmp_path, {
        "main.ml": "let print_int x = x\nlet go y = print_int y; print_string \"s\"; Printf.printf \"x\"\n",
    }, "go")
    assert _bound(edges) == [("main.ml", "print_int", "lexical_scope")]
    assert _stubs(edges) == [("printf", "Printf")]


# --- opens --------------------------------------------------------------------------


def test_an_open_the_analyzer_cannot_list_withholds_the_file_local_bind(tmp_path: Path) -> None:
    """``let open M in`` / ``M.(e)`` / a mid-file ``open M`` may supply the
    name: the call is reported with ``M`` as the module it is looked up in
    first, though the file defines the name further out. Nothing in the
    file: a top-level open leaves the stub bare (the table's wildcards
    decide); a local open still qualifies it."""
    edges = _calls(tmp_path, {
        "util.ml": "let helper x = x\n",
        "main.ml": (
            "let helper x = x\n"
            "let a y = let open Lwt.Infix in helper y\n"
            "let b y = Util.(helper y)\n"
            "let c y = let open Util in nowhere y\n"
            "open Util\n"
            "let d y = helper y; nowhere y\n"
        ),
    }, "a")
    assert _stubs(edges) == [("helper", "Lwt.Infix")]
    result = analyze_ocaml(tmp_path)
    by_caller: dict[str, list[tuple[str, Any]]] = {}
    names = {s.id: s.name for s in result.symbols}
    for e in sorted(result.edges, key=lambda e: e.line):
        if e.edge_type == "calls" and not e.is_resolved and names.get(e.src) in ("b", "c", "d"):
            by_caller.setdefault(names[e.src], []).append((e.meta["callee_name"], e.meta.get("qualifier")))
    assert by_caller == {
        "b": [("helper", "Util")], "c": [("nowhere", "Util")],
        "d": [("helper", "Util"), ("nowhere", None)],
    }


def test_an_open_or_include_of_a_structure_of_the_file_is_read(tmp_path: Path) -> None:
    edges = _calls(tmp_path, {
        "other.ml": "let x v = v\nlet y v = v\n",
        "main.ml": (
            "module M = struct let x v = v end\n"
            "module N = struct include M let y v = v end\n"
            "open N\n"
            "let go v = x v; y v; z v\n"
        ),
    }, "go")
    assert _bound(edges) == [("main.ml", "M.x", "lexical_scope"), ("main.ml", "N.y", "lexical_scope")]
    assert _stubs(edges) == [("z", None)]


# --- qualified calls ------------------------------------------------------------------


def test_a_qualified_call_binds_a_structure_of_the_file_in_scope(tmp_path: Path) -> None:
    """``A.run``, ``A.B.deep``, an alias (``module P = A``), a functor
    application (``module N = Make (A)`` has ``Make``'s items) and a ``let
    module``; ``other.ml``'s ``A.run`` is a namesake a run-wide name lookup
    found by the same key."""
    edges = _calls(tmp_path, {
        "other.ml": _OTHER,
        "main.ml": (
            "module A = struct let run x = x module B = struct let deep x = x end end\n"
            "module P = A\n"
            "module Make (X : sig end) = struct let made x = x end\n"
            "module N = Make (A)\n"
            "module S = struct include Make (A) end\n"
            "let go y =\n"
            "  A.run y; A.B.deep y; P.run y; N.made y; S.made y;\n"
            "  let module L = A in L.run y\n"
        ),
    }, "go")
    assert _bound(edges) == [
        ("main.ml", "A.run", "qualified"), ("main.ml", "A.B.deep", "qualified"),
        ("main.ml", "A.run", "qualified"), ("main.ml", "Make.made", "qualified"),
        ("main.ml", "Make.made", "qualified"), ("main.ml", "A.run", "qualified"),
    ]
    assert _stubs(edges) == []


def test_a_qualifier_the_file_does_not_declare_there_is_reported_as_written(tmp_path: Path) -> None:
    """A module defined after the call, a functor parameter, a member the
    structure does not bind, one an ``include`` of a library may supply, and
    a library: stubs with the qualifier as written, which is also the stub's
    module slot (two callees of one name in one caller stay two stubs)."""
    edges = _calls(tmp_path, {
        "other.ml": _OTHER,
        "main.ml": (
            "module W = struct include Set.Make (Int) let own x = x end\n"
            "module F (X : sig val run : int -> int end) = struct\n"
            "  let go y = X.run y; A.run y; W.mem y; W.own y; W.missing y; List.length y; Lwt.run y\n"
            "end\n"
            "module A = struct let run x = x end\n"
        ),
    }, "F.go")
    assert _bound(edges) == [("main.ml", "W.own", "qualified")]
    assert _stubs(edges) == [
        ("run", "X"), ("run", "A"), ("mem", "W"), ("missing", "W"), ("length", "List"), ("run", "Lwt"),
    ]
    stub = next(e for e in edges if not e.is_resolved and e.meta["qualifier"] == "List")
    assert stub.dst == "ocaml:List:0-0:length:unresolved"
    assert "argument_count" not in stub.meta


def test_every_site_keeps_its_own_qualifier(tmp_path: Path) -> None:
    """``A.f``, ``B.f`` and a bare ``f`` in one caller: three stubs, so that
    merging the sites of one stub never hands one site's qualifier to
    another (``call_lines``)."""
    edges = _calls(tmp_path, {"main.ml": "let go y = A.f y; B.f y; f y; A.f y\n"}, "go")
    assert sorted({e.dst for e in edges}) == [
        "ocaml:A:0-0:f:unresolved", "ocaml:B:0-0:f:unresolved", "ocaml:external:0-0:f:unresolved",
    ]


# --- the table and the declared names ----------------------------------------------------


def test_the_import_table_names_files_by_module(tmp_path: Path) -> None:
    result = analyze_ocaml(_write(tmp_path, {
        "lib/util.ml": "let helper x = x\n",
        "lib/path.ml": "let rcons x = x\n",
        "a/frame.ml": "let f x = x\n",
        "b/frame.ml": "let f x = x\n",
        "lib/cI_ACL.ml": "let any x = x\n",
        "app/main.ml": (
            "open Util\nopen Lwt\n"
            "module Path = Path\n"
            "module Q = Util\n"
            "module M = struct let x = 1 end\n"
            "let go y = Util.helper y; Frame.f y; CI_ACL.any y; Main.go y; M.x; Lwt.return y\n"
        ),
        "empty.ml": "",
    }))
    scope = result.import_scopes["app/main.ml"]
    assert scope.module_kind == MODULES_ARE_FILES and not scope.library_names_screened
    assert scope.namespace("Util") == "lib/util.ml"
    assert scope.wildcard_modules == ("lib/util.ml",)
    assert scope.namespace("Path") == "lib/path.ml"      # the file re-exports path.ml
    assert scope.namespace("Q") == "lib/util.ml"         # a top-level alias
    assert scope.namespace("CI_ACL") == "lib/cI_ACL.ml"  # the basename, capitalised
    assert scope.namespace("Frame") is None              # two files: a tie
    assert scope.namespace("Main") is None               # the file itself
    assert scope.namespace("M") is None                  # a structure of the file
    assert scope.namespace("Lwt") is None                # a library
    assert set(result.import_scopes) == {
        "lib/util.ml", "lib/path.ml", "a/frame.ml", "b/frame.ml", "lib/cI_ACL.ml",
        "app/main.ml", "empty.ml",
    }
    assert result.import_scopes["empty.ml"].namespace("Util") is None


def test_a_module_the_file_binds_is_no_entry_of_its_table(tmp_path: Path) -> None:
    """A functor parameter (or any ``module M = ..``) of that name anywhere
    in the file: a table per file has no scopes, so the name is left out."""
    result = analyze_ocaml(_write(tmp_path, {
        "time.ml": "let sleep x = x\n",
        "main.ml": "module F (Time : sig end) = struct end\nlet go y = Time.sleep y\n",
    }))
    assert result.import_scopes["main.ml"].namespace("Time") is None


def test_declarations_carry_their_module_qualified_name(tmp_path: Path) -> None:
    result = analyze_ocaml(_write(tmp_path, {
        "lib/foo_bar.ml": (
            "let f x = let g y = y in g x\n"
            "type t = int\n"
            "module A = struct let run x = x type u = int module B = struct end end\n"
        ),
        "lib/not-a-module.ml": "let h x = x\n",
    }))
    names = {(s.path, s.name): s.qualified_name for s in result.symbols if s.kind != "file"}
    assert names == {
        ("lib/foo_bar.ml", "f"): "Foo_bar.f",
        ("lib/foo_bar.ml", "g"): None,
        ("lib/foo_bar.ml", "t"): "Foo_bar.t",
        ("lib/foo_bar.ml", "A"): "Foo_bar.A",
        ("lib/foo_bar.ml", "A.run"): "Foo_bar.A.run",
        ("lib/foo_bar.ml", "A.u"): "Foo_bar.A.u",
        ("lib/foo_bar.ml", "A.B"): "Foo_bar.A.B",
        ("lib/not-a-module.ml", "h"): None,
    }
    assert ocaml_module_name("x/cI_ACL.ml") == "CI_ACL"
    assert ocaml_module_name("x/RR.ml") == "RR"


# --- through the shared pass -------------------------------------------------------------


def _map(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    repo = _write(tmp_path / "repo", files)
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _cells(data: dict[str, Any], path: str) -> dict[str, list[tuple[str, str, Any]]]:
    """Per caller of ``path``: (target path, target name, mark) of each
    resolved call, or ("unresolved", callee, qualifier) for an open stub."""
    nodes = {n["id"]: n for n in data["nodes"]}
    cells: dict[str, list[tuple[str, str, Any]]] = {}
    for e in data["edges"]:
        src = nodes.get(e["src"], {})
        meta = e.get("meta") or {}
        if e["type"] != "calls" or src.get("path") != path or meta.get("superseded_by"):
            continue
        if e.get("is_resolved"):
            cell = (nodes[e["dst"]]["path"], nodes[e["dst"]]["name"], meta.get("resolved_by"))
        else:
            cell = ("unresolved", meta.get("callee_name"), meta.get("qualifier"))
        cells.setdefault(src["name"], []).append(cell)
    return {k: sorted(v) for k, v in cells.items()}


def _layouts(files: dict[str, str]) -> list[dict[str, str]]:
    """The files, and the same files with the directories ``a/`` and ``z/``
    swapped: the namesakes are read in the other order, under the same
    module names."""
    swap = {"a/": "z/", "z/": "a/"}
    return [files, {swap.get(k[:2], k[:2]) + k[2:]: v for k, v in files.items()}]


_UTIL = "let helper x = x + 1\nlet shared x = x\nlet length x = x\nlet own x = x\nmodule Inner = struct let deep x = x end\n"
_NAMESAKE = "let helper x = x - 1\nlet shared x = x\nlet own x = x\nlet ignore x = x\n"


def test_end_to_end_the_fixture_in_both_orders(tmp_path: Path) -> None:
    """The namesake fixture of design E5: the caller's own definition (a
    namesake in the opened file and in another), a name through ``open``
    (a namesake not opened), a qualified call (a namesake under another
    qualifier), library names the tree also declares, a module nested in
    another file (the shared lookup goes on into the bound file), and a
    method call on an untyped object (no edge: method calls are not read)."""
    for i, files in enumerate(_layouts({
        "a/util.ml": _UTIL,
        "z/other.ml": _NAMESAKE,
        "app/main.ml": (
            "open Util\n"
            "let own x = x * 2\n"
            "let c_own y = own y\n"
            "let c_import y = helper y\n"
            "let c_qual y = Other.shared y\n"
            "let c_lib y = List.length y; ignore y\n"
            "let c_nested y = Util.Inner.deep y\n"
            "let c_recv o = o#helper 1\n"
        ),
    })):
        util = "a/util.ml" if i == 0 else "z/util.ml"
        other = "z/other.ml" if i == 0 else "a/other.ml"
        cells = _cells(_map(tmp_path / str(i), files), "app/main.ml")
        assert cells == {
            "c_own": [("app/main.ml", "own", "lexical_scope")],
            "c_import": [(util, "helper", "import")],
            "c_qual": [(other, "shared", "import")],
            "c_lib": [("unresolved", "ignore", None), ("unresolved", "length", "List")],
            "c_nested": [(util, "Inner.deep", "import")],
        }


def test_end_to_end_each_file_reaches_its_own_namesake(tmp_path: Path) -> None:
    """Two files each define ``helper`` and call it, and a third calls
    ``helper`` through no import: each of the two binds its own, the third
    nothing, in both orders."""
    for i, files in enumerate(_layouts({
        "a/one.ml": "let helper x = x\nlet go y = helper y\n",
        "z/two.ml": "let helper x = x\nlet go y = helper y\n",
        "app/three.ml": "let go y = helper y\n",
    })):
        data = _map(tmp_path / str(i), files)
        one, two = ("a/one.ml", "z/two.ml") if i == 0 else ("z/one.ml", "a/two.ml")
        assert _cells(data, one) == {"go": [(one, "helper", "lexical_scope")]}
        assert _cells(data, two) == {"go": [(two, "helper", "lexical_scope")]}
        assert _cells(data, "app/three.ml") == {"go": [("unresolved", "helper", None)]}


def test_end_to_end_a_module_two_files_share_is_not_bound(tmp_path: Path) -> None:
    """``Frame.f`` with ``frame.ml`` in two directories (two dune libraries):
    which one a build sees is not written in the file. A top-level alias of
    one file of the tree is followed (``module Q = Util``)."""
    for i, files in enumerate(_layouts({
        "a/frame.ml": "let f x = x\n",
        "z/frame.ml": "let f x = x\n",
        "a/util.ml": "let helper x = x\n",
        "z/other.ml": "let helper x = x\n",
        "app/main.ml": "module Q = Util\nlet go y = Frame.f y; Q.helper y\n",
    })):
        util = "a/util.ml" if i == 0 else "z/util.ml"
        cells = _cells(_map(tmp_path / str(i), files), "app/main.ml")
        assert cells == {"go": sorted([(util, "helper", "import"), ("unresolved", "f", "Frame")])}


# --- what the analyzer cannot see into ---------------------------------------------------


def test_a_module_the_analyzer_cannot_see_into_is_reported(tmp_path: Path) -> None:
    """A first-class module (``(val m : S)``), a binding with no body (a
    file the grammar reads as ``module M : S``), a submodule the structure
    does not declare, and a chain of aliases longer than the analyzer
    follows: stubs with the qualifier as written. An operator applied by
    its name (``( + ) 1 2``) is no named call."""
    aliases = "".join(f"module A{i + 1} = A{i}\n" for i in range(10))
    edges = _calls(tmp_path, {
        "main.ml": (
            "module A0 = struct let f x = x end\n" + aliases
            + "module V = (val m : S)\n"
            "module E : S\n"
            "let go y = V.f y; E.f y; A0.Missing.f y; A10.f y; A3.f y; ( + ) 1 2\n"
        ),
    }, "go")
    assert _bound(edges) == [("main.ml", "A0.f", "qualified")]
    assert _stubs(edges) == [("f", "V"), ("f", "E"), ("f", "A0.Missing"), ("f", "A10")]


def test_a_module_an_opened_file_declares_shadows_the_file_of_that_name(tmp_path: Path) -> None:
    """``open Client`` brings ``Client.Path`` into scope: ``Path.unwrap``
    after it is not ``path.ml``'s, whatever that file declares (it was bound
    there by name before). It is the ``unwrap`` of the module ``Path`` that
    the opened file declares, in both orders: the table leaves ``Path``
    unbound, and the shared lookup asks the files opened wholesale."""
    for i, files in enumerate(_layouts({
        "a/path.ml": "let unwrap x = x\n",
        "z/client.ml": "module Path = struct let unwrap x = x end\n",
        "app/main.ml": "open Client\nlet go y = Path.unwrap y\n",
    })):
        data = _map(tmp_path / str(i), files)
        client = "z/client.ml" if i == 0 else "a/client.ml"
        assert _cells(data, "app/main.ml") == {"go": [(client, "Path.unwrap", "import")]}


def test_a_module_name_two_files_share_is_the_callers_own_directorys(tmp_path: Path) -> None:
    """Two ``frame.ml`` in two dune libraries: a file beside one of them
    means that one (a library's own modules come before those of another
    library); a file beside neither cannot tell and the call stays open.
    Found by a blind judge: 4 of 10 lost edges whose old target the call's
    own module path names were this case (``Frame.sizeof`` in vpnkit's
    forwarder, ``Test_utils.update_pr`` in datakit's ci tests)."""
    for i, files in enumerate(_layouts({
        "a/frame.ml": "let parse x = x\n",
        "z/frame.ml": "let parse x = x + 1\n",
        "a/main.ml": "let near y = Frame.parse y\n",
        "app/main2.ml": "let far y = Frame.parse y\n",
    })):
        data = _map(tmp_path / str(i), files)
        beside = "a/" if i == 0 else "z/"
        assert _cells(data, beside + "main.ml") == {"near": [(beside + "frame.ml", "parse", "import")]}
        assert _cells(data, "app/main2.ml") == {"far": [("unresolved", "parse", "Frame")]}
