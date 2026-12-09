# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where a Java receiver the analyzer could not type came from (ADR-0064 step 1).

The analyzer types a call's result only from what its own file and the
return-type registry say. Where it cannot, the stub says where the receiver
CAME FROM (``meta["receiver_origin"]``, :mod:`hypergumbo_core.receiver_origin`)
and the shared pass resolves that producing call and reads its declared
return type. Three receivers state one:

* a call written inline (``create().open()``): the producing call stated as
  its own stub states it, chained through an untyped receiver of its own, at
  most four calls deep, and not at all when a link of the chain cannot be
  stated;
* a ``var`` local bound to a call (``var x = create(); x.open()``): the
  origin is kept per name in a map scoped like the variable types, each map
  hiding the name in the other when it binds a local. A local is not an
  inherited field: its stub carries neither ``inherited_field_receiver`` nor
  ``enclosing_class``;
* a literal (``"x".trim()``, ``A.class.getName()``) or a ``var`` bound to
  one: ``{"kind": "builtin_value"}``.

The first half pins what the analyzer states; the second runs the whole
pipeline and reads where the call binds.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.ir import Edge
from hypergumbo_core.receiver_origin import DEPTH_CAP
from hypergumbo_lang_mainstream.java import analyze_java

_LIB = {
    "lib/Conn.java": (
        "package lib;\n"
        "public class Conn {\n"
        "    public Conn open() { return this; }\n"
        "    public Stmt prepare(String q) { return new Stmt(); }\n"
        "}\n"
    ),
    "lib/Stmt.java": (
        "package lib;\n"
        "public class Stmt {\n"
        "    public void close() {}\n"
        "}\n"
    ),
    "app/Base.java": (
        "package app;\n"
        "import lib.Conn;\n"
        "import java.sql.Connection;\n"
        "public class Base {\n"
        "    protected Conn conn;\n"
        "    protected Connection db;\n"
        "    protected Conn create() { return new Conn(); }\n"
        "}\n"
    ),
}

_CREATE = {"kind": "call", "callee": "create", "argument_count": 0, "enclosing_class": "Svc"}


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _svc(body: str, members: str = "") -> dict[str, str]:
    """The library files and ``app/Svc.java``, ``body`` in ``run(Conn c)``."""
    return {**_LIB, "app/Svc.java": (
        "package app;\n"
        "import lib.*;\n"
        "import java.net.Socket;\n"
        "public class Svc extends Base {\n"
        f"{members}"
        "    void run(Conn c, Socket sock, Object o) throws Exception {\n"
        f"{body}"
        "    }\n"
        "}\n"
    )}


def _stubs(tmp_path: Path, files: dict[str, str]) -> dict[tuple[str, int], Edge]:
    """Every unresolved call stub of ``app/Svc.java``, by (callee, line)."""
    result = analyze_java(_write(tmp_path, files))
    svc = {s.id for s in result.symbols if s.path.endswith("Svc.java")}
    stubs: dict[tuple[str, int], Edge] = {}
    for e in result.edges:
        if e.edge_type == "calls" and not e.is_resolved and e.src in svc:
            stubs[((e.meta or {}).get("callee_name", ""), e.line)] = e
    return stubs


def _receiver(edge: Edge) -> dict[str, Any]:
    """What the stub says about its receiver."""
    meta = edge.meta or {}
    return {k: meta[k] for k in ("receiver_origin", "receiver_type_hint", "qualifier",
                                 "enclosing_class", "inherited_field_receiver",
                                 "super_receiver") if k in meta}


# ------------------------------------------------------------ inline calls


def test_an_inline_call_the_analyzer_does_not_type_is_the_origin(tmp_path: Path) -> None:
    """``create()`` is inherited, so the analyzer's own member lookup and the
    registry do not type it: the stub of ``open`` states it as the stub of
    ``create`` states it (a bare call in ``Svc``). The control: a chain the
    library rows type (``sock.getOutputStream()``) states the type and no
    origin."""
    stubs = _stubs(tmp_path, _svc(
        "        create().open();\n"
        "        sock.getOutputStream().write(1);\n"
    ))
    assert _receiver(stubs[("create", 6)]) == {"enclosing_class": "Svc"}
    assert _receiver(stubs[("open", 6)]) == {"receiver_origin": _CREATE}
    assert _receiver(stubs[("write", 7)]) == {"receiver_type_hint": "java.io.OutputStream"}


def test_a_chain_states_each_untyped_link(tmp_path: Path) -> None:
    """``create().open().prepare(q)``: the origin of ``prepare``'s receiver is
    ``open``, on a receiver that is ``create``'s result."""
    stubs = _stubs(tmp_path, _svc("        create().open().prepare(\"q\");\n"))
    assert _receiver(stubs[("prepare", 6)]) == {"receiver_origin": {
        "kind": "call", "callee": "open", "argument_count": 0, "call_construct": "method",
        "receiver": _CREATE,
    }}


def test_a_link_on_a_typed_receiver_states_that_type(tmp_path: Path) -> None:
    """``sock.getChannel().close()`` with ``sock: Socket``: no library row
    types ``getChannel``, so the producing call is stated with the type of
    its own receiver, as its stub states it."""
    stubs = _stubs(tmp_path, _svc("        sock.getChannel().close();\n"))
    assert _receiver(stubs[("getChannel", 6)]) == {"receiver_type_hint": "Socket"}
    assert _receiver(stubs[("close", 6)]) == {"receiver_origin": {
        "kind": "call", "callee": "getChannel", "argument_count": 0,
        "receiver_type_hint": "Socket", "call_construct": "method",
    }}


def test_a_chain_deeper_than_the_cap_states_no_origin(tmp_path: Path) -> None:
    """``DEPTH_CAP`` links are stated; one more and the chain states nothing
    at all (a chain cut short would type the wrong call)."""
    names = [f"m{n}" for n in range(1, DEPTH_CAP + 2)]
    chain = "create()" + "".join(f".{name}()" for name in names)
    stubs = _stubs(tmp_path, _svc(f"        {chain};\n"))
    stated = _receiver(stubs[(names[-2], 6)])["receiver_origin"]
    links = []
    while stated is not None:
        links.append(stated["callee"])
        stated = stated.get("receiver")
    assert links == [*reversed(names[:-2]), "create"] and len(links) == DEPTH_CAP
    assert _receiver(stubs[(names[-1], 6)]) == {}


def test_a_long_builder_chain_is_stated_within_the_cap(tmp_path: Path) -> None:
    """A chain of 600 calls: each stub looks at most ``DEPTH_CAP`` calls back,
    so the walk neither recurses down the whole chain nor states an origin
    past the cap. The control: the first links do state one."""
    result = analyze_java(_write(tmp_path, _svc("        create()" + ".a()" * 600 + ";\n")))
    origins = [
        (e.meta or {}).get("receiver_origin") for e in result.edges
        if e.edge_type == "calls" and (e.meta or {}).get("callee_name") == "a"
    ]
    assert len(origins) == 600
    depths = []
    for origin in origins:
        depth = 0
        while origin is not None:
            depth, origin = depth + 1, origin.get("receiver")
        depths.append(depth)
    # The innermost ``a`` calls state 1 to DEPTH_CAP links; every other states none.
    assert sorted(depths) == [0] * (600 - DEPTH_CAP) + list(range(1, DEPTH_CAP + 1))


def test_a_link_whose_receiver_cannot_be_stated_states_no_origin(tmp_path: Path) -> None:
    """``((Conn) o).open().prepare(q)``: ``open``'s receiver is a cast, which
    states nothing, so the chain on it states nothing either. The control:
    the same chain rooted at ``create()``."""
    stubs = _stubs(tmp_path, _svc(
        "        ((Conn) o).open().prepare(\"q\");\n"
        "        create().open().prepare(\"r\");\n"
    ))
    assert _receiver(stubs[("open", 6)]) == {}
    assert _receiver(stubs[("prepare", 6)]) == {}
    assert "receiver_origin" in _receiver(stubs[("prepare", 7)])


def test_a_link_on_an_inherited_field_states_no_origin(tmp_path: Path) -> None:
    """``conn.open().prepare(q)``: ``open``'s stub says its receiver is an
    inherited field, which an origin cannot state, so ``prepare`` states
    nothing (the control is the field's own stub). The same where the
    ancestor's field has a library type, which the field's stub states
    beside the field: ``db.getMetaData().getURL()``."""
    stubs = _stubs(tmp_path, _svc(
        "        conn.open().prepare(\"q\");\n"
        "        db.getMetaData().getURL();\n"
    ))
    assert _receiver(stubs[("open", 6)]) == {
        "inherited_field_receiver": "conn", "enclosing_class": "Svc",
    }
    assert _receiver(stubs[("prepare", 6)]) == {}
    assert _receiver(stubs[("getMetaData", 7)]) == {
        "inherited_field_receiver": "db", "enclosing_class": "Svc",
        "receiver_type_hint": "java.sql.Connection",
    }
    assert _receiver(stubs[("getURL", 7)]) == {}


def test_a_call_of_the_types_own_member_is_stated_as_a_bare_call(tmp_path: Path) -> None:
    """``helper()`` is bound by the analyzer to ``Svc.helper`` (no stub); as
    an origin it is stated as its stub would state it, a bare call in
    ``Svc`` (``this.helper()``: with ``call_construct``). Its return type,
    ``Object``, is one the registry does not hold, so nothing types it here."""
    stubs = _stubs(tmp_path, _svc(
        "        helper().close();\n        this.helper().close();\n"
        "        super.create().open();\n",
        members="    Object helper() { return null; }\n",
    ))
    assert ("helper", 7) not in stubs
    helper = {"kind": "call", "callee": "helper", "argument_count": 0, "enclosing_class": "Svc"}
    assert _receiver(stubs[("close", 7)]) == {"receiver_origin": helper}
    assert _receiver(stubs[("close", 8)]) == {
        "receiver_origin": {**helper, "call_construct": "method"},
    }
    assert _receiver(stubs[("open", 9)]) == {"receiver_origin": {
        **_CREATE, "super_receiver": True, "call_construct": "method",
    }}


# ---------------------------------------------------------------- locals


def test_a_var_bound_to_a_call_states_the_call_and_is_no_field(tmp_path: Path) -> None:
    """``var x = create(); x.open()``: the origin, and neither
    ``inherited_field_receiver`` nor ``enclosing_class`` (the run declares a
    field, so the field route was open). The control: a real inherited
    field, ``conn.open()``."""
    stubs = _stubs(tmp_path, _svc(
        "        var x = create();\n"
        "        x.open();\n"
        "        conn.open();\n"
    ))
    assert _receiver(stubs[("open", 7)]) == {"receiver_origin": _CREATE}
    assert _receiver(stubs[("open", 8)]) == {
        "inherited_field_receiver": "conn", "enclosing_class": "Svc",
    }


def test_a_var_bound_to_anything_else_is_a_local_of_no_origin(tmp_path: Path) -> None:
    """``var y = o;`` binds a local the analyzer can say nothing about: no
    origin, and no field. A local whose declared type the analyzer does not
    bind (an array, ``Stmt[] arr = c.all()``) is not a ``var``: it states no
    origin."""
    stubs = _stubs(tmp_path, _svc(
        "        var y = o;\n        y.open();\n"
        "        Stmt[] arr = c.all();\n        arr.clone();\n"
    ))
    assert _receiver(stubs[("open", 7)]) == {}
    assert "receiver_origin" not in _receiver(stubs[("clone", 9)])


def test_a_chain_on_a_local_carries_the_locals_origin(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path, _svc("        var x = create();\n        x.open().prepare(\"q\");\n"))
    assert _receiver(stubs[("prepare", 7)]) == {"receiver_origin": {
        "kind": "call", "callee": "open", "argument_count": 0, "call_construct": "method",
        "receiver": _CREATE,
    }}


def test_the_origin_hides_a_field_of_the_same_name_for_the_method_only(tmp_path: Path) -> None:
    """A field ``x`` of the file types ``x`` everywhere; a method's own
    ``var x = create()`` hides it there (it is a local, not the field), and
    the field types ``x`` again in the next method."""
    stubs = _stubs(tmp_path, _svc(
        "        var x = create();\n"
        "        x.open();\n",
        members=(
            "    private Stmt x;\n"
            "    void before() { x.close(); }\n"
        ),
    ))
    assert _receiver(stubs[("close", 6)]) == {"receiver_type_hint": "Stmt"}
    assert _receiver(stubs[("open", 9)]) == {"receiver_origin": _CREATE}


def test_a_declared_local_hides_an_outer_origin(tmp_path: Path) -> None:
    """An anonymous class's method declares its own ``Stmt x``: its type, no
    origin. Back in the enclosing method, ``x`` is the ``var`` again."""
    stubs = _stubs(tmp_path, _svc(
        "        var x = create();\n"
        "        new Runnable() { public void run() { Stmt x = null; x.close(); } };\n"
        "        x.open();\n"
    ))
    assert _receiver(stubs[("close", 7)]) == {"receiver_type_hint": "Stmt"}
    assert _receiver(stubs[("open", 8)]) == {"receiver_origin": _CREATE}


def test_a_local_is_not_read_as_a_type(tmp_path: Path) -> None:
    """A variable obscures a type of the same name (JLS 6.4.2): ``var Conn =
    create(); Conn.open()`` is a call on the local, not one with the project
    type ``Conn`` as its qualifier; ``var Socket = create(); Socket.open()``
    is a call on a receiver (``method``), whose module the import of
    ``java.net.Socket`` does not name."""
    stubs = _stubs(tmp_path, _svc(
        "        var Conn = create();\n        Conn.open();\n"
        "        var Socket = create();\n        Socket.open();\n"
    ))
    assert _receiver(stubs[("open", 7)]) == {"receiver_origin": _CREATE}
    on_socket = stubs[("open", 9)]
    assert _receiver(on_socket) == {"receiver_origin": _CREATE}
    assert (on_socket.meta or {}).get("call_construct") == "method"
    assert on_socket.dst == "java:external:0-0:open:unresolved"
    assert on_socket.dst_ref is None


def test_a_capitalised_local_is_not_sent_to_a_wildcard_package(tmp_path: Path) -> None:
    """``import java.util.*;`` sends a capitalised receiver no import names
    to that package (``Arrays.asList``); a ``var`` local named ``Widget`` is
    not a type, and its call keeps no module. The control: ``Widget`` that
    is no local."""
    result = analyze_java(_write(tmp_path, {**_LIB, "app/W.java": (
        "package app;\nimport java.util.*;\n"
        "public class W extends Base {\n"
        "    void run() { var Widget = create(); Widget.open(); }\n"
        "    void other() { Widget.open(); }\n"
        "}\n"
    )}))
    dsts = sorted(
        (next(s.name for s in result.symbols if s.id == e.src), e.dst)
        for e in result.edges
        if e.edge_type == "calls" and (e.meta or {}).get("callee_name") == "open"
    )
    assert dsts == [
        ("W.other", "java:java.util.Widget,java.lang.Widget:0-0:open:unresolved"),
        ("W.run", "java:external:0-0:open:unresolved"),
    ]


def test_a_var_outside_any_method_states_nothing(tmp_path: Path) -> None:
    """An initializer block opens no method scope: its ``var`` states no
    origin and hides nothing (a binding there would outlive the block). The
    control: the same lines in a method."""
    stubs = _stubs(tmp_path, _svc(
        "        var y = create();\n        y.open();\n",
        members="    { var x = create(); x.open(); }\n",
    ))
    assert "receiver_origin" not in _receiver(stubs[("open", 5)])
    assert _receiver(stubs[("open", 8)]) == {"receiver_origin": _CREATE}


# -------------------------------------------------------------- literals


def test_a_literal_receiver_is_a_builtin_value(tmp_path: Path) -> None:
    builtin = {"kind": "builtin_value"}
    stubs = _stubs(tmp_path, _svc(
        "        \"abc\".trim();\n"
        "        \"abc\".trim().length();\n"
        "        Svc.class.getName();\n"
        "        var s = \"q\";\n"
        "        s.strip();\n"
    ))
    assert _receiver(stubs[("trim", 6)]) == {"receiver_origin": builtin}
    assert _receiver(stubs[("length", 7)]) == {"receiver_origin": {
        "kind": "call", "callee": "trim", "argument_count": 0, "call_construct": "method",
        "receiver": builtin,
    }}
    assert _receiver(stubs[("getName", 8)]) == {"receiver_origin": builtin}
    assert _receiver(stubs[("strip", 10)]) == {"receiver_origin": builtin}


# -------------------------------------------------------- whole pipeline


def _map(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    repo = _write(tmp_path / "repo", files)
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _bound(data: dict[str, Any], caller: str, line: int) -> list[tuple[str, str | None]]:
    """(target's qualified name, resolved_by) of each resolved call edge from
    ``caller`` drawn for ``line`` (its own line or one of its folded sites)."""
    nodes = {n["id"]: n for n in data["nodes"]}
    found = []
    for e in data["edges"]:
        meta = e.get("meta") or {}
        if (
            e["type"] == "calls" and e.get("is_resolved") and e["dst"] in nodes
            and nodes.get(e["src"], {}).get("name") == caller
            and line in (meta.get("call_lines") or [e.get("line")])
        ):
            found.append((nodes[e["dst"]].get("qualified_name") or "", meta.get("resolved_by")))
    return sorted(found)


def test_end_to_end_a_var_bound_to_an_inherited_call_binds_through_its_type(
    tmp_path: Path,
) -> None:
    """``var x = create(); x.open()``: the pass resolves ``create`` to
    ``Base.create``, reads ``Conn`` from ``Base``'s place, and binds
    ``lib.Conn.open``, not the namesake in ``other``. The control: a local of
    no origin (``var y = o``) binds nothing."""
    data = _map(tmp_path, _svc(
        "        var x = create();\n"
        "        x.open();\n"
        "        var y = o;\n"
        "        y.open();\n"
    ) | {"other/Conn.java": "package other;\npublic class Conn { public Conn open() { return this; } }\n"})
    assert _bound(data, "Svc.run", 7) == [("lib.Conn.open", "receiver_type")]
    assert _bound(data, "Svc.run", 9) == []


def test_end_to_end_an_inline_chain_binds_each_link(tmp_path: Path) -> None:
    data = _map(tmp_path, _svc("        create().open().prepare(\"q\");\n"))
    assert ("lib.Conn.open", "receiver_type") in _bound(data, "Svc.run", 6)
    assert ("lib.Conn.prepare", "receiver_type") in _bound(data, "Svc.run", 6)


# ------------------------------------------------------------ twin stubs


def test_of_same_line_twins_the_one_that_states_most_comes_first(tmp_path: Path) -> None:
    """Every link of a chain starts on the chain's line, so the five ``add``
    calls of ``args().add(1)...add(5)`` are twins: one stub id, of which the
    graph keeps the first. The walk meets the outermost link first, past the
    depth cap, stating nothing; the twin that states the most (here the
    innermost, one call deep) is put first. The control: on five lines the
    links are five stubs, each with its own facts."""
    files = {
        "p/Args.java": "package p;\nclass Args { Args add(int x) { return this; } }\n",
        "p/A.java": (
            "package p;\nclass A {\n  Args args() { return new Args(); }\n"
            "  void go() {\n    args().add(1).add(2).add(3).add(4).add(5);\n  }\n"
            "  void spread() {\n    args()\n      .add(1)\n      .add(2);\n  }\n"
            "  void typed(Args a) {\n    a.add(1).add(2);\n  }\n}\n"
        ),
    }
    result = analyze_java(_write(tmp_path / "a", files))
    adds = [e for e in result.edges
            if e.edge_type == "calls" and (e.meta or {}).get("callee_name") == "add"]
    on_one_line = [e for e in adds if e.line == 5]
    assert len(on_one_line) == 5 and len({e.id for e in on_one_line}) == 1
    assert (on_one_line[0].meta or {})["receiver_origin"] == {
        "kind": "call", "callee": "args", "argument_count": 0, "enclosing_class": "A",
    }
    assert sorted(e.line for e in adds if e.line not in (5, 13)) == [8, 8]  # the chain's line
    # A twin whose receiver is named outranks one that states an origin.
    typed = [e for e in adds if e.line == 13]
    assert len(typed) == 2
    assert (typed[0].meta or {}).get("receiver_type_hint") == "Args"
    data = _map(tmp_path / "b", files)
    nodes = {n["id"]: n["name"] for n in data["nodes"]}
    bound = sorted(
        nodes[e["src"]] for e in data["edges"]
        if e["type"] == "calls" and e.get("is_resolved") and nodes.get(e["dst"]) == "Args.add"
    )
    assert bound == ["A.go", "A.spread", "A.typed"]
