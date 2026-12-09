# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""A class the analyzed files only forward-declare keeps ONE class node
(WI-rosog, the regression of its forward-declaration fix).

A forward declaration ``class DB;`` mints no class beside a definition of
``DB`` (WI-rosog). But a tree may hold no definition at all: rocksdb's
``db/`` directory forward-declares ``class DB;`` (the class is defined in
``include/rocksdb/db.h``, outside it) and defines its members out of class,
``Status DB::Put(...) {..}``. Without a class node, the qualified call
``DB::Open(..)``, the call on a ``DB*`` receiver and the dispatch from the
base member ``DB::Put`` to ``DBImpl::Put`` all lost their target (rocksdb
``db``: calls into such members 272 -> 56). So, once every file is read, a
class with no definition in the analyzed files keeps the first of its
forward declarations, by path then position (never the read order), and a
class with a definition keeps none. Each test maps the fixture whole.
"""
from __future__ import annotations

import json
from pathlib import Path

from hypergumbo_core.cli import run_behavior_map

_DECL = (
    "namespace ns {\n"
    "class DB;\n"
    "class WriteCallback {\n"
    " public:\n"
    "  virtual bool Check(DB* db) = 0;\n"
    "};\n"
    "}\n"
)
_IMPL_H = (
    '#include "cb.h"\n'
    "namespace ns {\n"
    "class DBImpl : public DB {\n"
    " public:\n"
    "  int Put(int k) override;\n"
    "  int Get(int k);\n"
    "};\n"
    "}\n"
)
_IMPL_CC = (
    '#include "db_impl.h"\n'
    "namespace ns {\n"
    "int DB::Put(int k) { return k; }\n"
    "int DB::Open(int k) { return k; }\n"
    "int DBImpl::Put(int k) { return k + 1; }\n"
    "int DBImpl::Get(int k) { return k; }\n"
    "int use(DB* db) { return db->Put(3); }\n"
    "int use2() { return DB::Open(1); }\n"
    "}\n"
)
_DEF_H = (
    "namespace ns {\n"
    "class DB {\n"
    " public:\n"
    "  virtual int Put(int k);\n"
    "  static int Open(int k);\n"
    "};\n"
    "}\n"
)


def _map(repo: Path, files: dict[str, str]) -> dict:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    out = repo.parent / f"{repo.name}.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _classes(behavior_map: dict, name: str) -> list[str]:
    return sorted(
        n["id"] for n in behavior_map["nodes"]
        if n["kind"] == "class" and n["name"] == name and n["language"] == "cpp"
    )


def _edges(behavior_map: dict, edge_type: str) -> set[tuple[str, str]]:
    names = {n["id"]: n["name"] for n in behavior_map["nodes"]}
    return {
        (names.get(e["src"], e["src"]), names[e["dst"]])
        for e in behavior_map["edges"]
        if e["type"] == edge_type and e.get("is_resolved") and e["dst"] in names
    }


def test_a_class_only_forward_declared_anchors_its_members(tmp_path: Path) -> None:
    m = _map(tmp_path / "a", {"cb.h": _DECL, "db_impl.h": _IMPL_H, "db_impl.cc": _IMPL_CC})
    assert _classes(m, "DB") == ["cpp:cb.h:2-2:DB:class"]
    calls = _edges(m, "calls")
    assert ("use2", "DB::Open") in calls
    assert ("use", "DB::Put") in calls
    assert ("DB::Put", "DBImpl::Put") in _edges(m, "dispatches_to")
    assert ("DBImpl", "DB") in _edges(m, "extends")


def test_a_definition_in_another_file_leaves_no_forward_node(tmp_path: Path) -> None:
    m = _map(tmp_path / "b", {
        "cb.h": _DECL, "db.h": _DEF_H, "db_impl.h": _IMPL_H, "db_impl.cc": _IMPL_CC,
    })
    assert _classes(m, "DB") == ["cpp:db.h:2-6:DB:class"]
    assert ("use2", "DB::Open") in _edges(m, "calls")


def test_two_forward_declarations_keep_the_first_by_path(tmp_path: Path) -> None:
    m = _map(tmp_path / "c", {
        "z/cb.h": _DECL, "a/cb2.h": "namespace ns {\nclass DB;\n}\n",
        "db_impl.h": _IMPL_H.replace('"cb.h"', '"z/cb.h"'), "db_impl.cc": _IMPL_CC,
    })
    assert _classes(m, "DB") == ["cpp:a/cb2.h:2-2:DB:class"]
    assert ("use2", "DB::Open") in _edges(m, "calls")


def test_a_nested_forward_declaration_is_kept_under_its_class(tmp_path: Path) -> None:
    m = _map(tmp_path / "d", {
        "o.h": "class Outer {\n  class Impl;\n  Impl* p;\n};\n",
        "o.cc": '#include "o.h"\nvoid Outer::Impl::go() {}\nvoid run(Outer::Impl* i) { i->go(); }\n',
    })
    kept = [n for n in m["nodes"] if n["kind"] == "class" and n["name"] == "Impl"]
    assert [(n["id"], n["qualified_name"]) for n in kept] == [
        ("cpp:o.h:2-2:Impl:class", "Outer::Impl"),
    ]


def test_an_elaborated_or_friend_mention_alone_mints_nothing(tmp_path: Path) -> None:
    """Neither is a declaration in the scope its position spells: ``class X
    *p`` inside ``struct N`` names a namespace-scope ``X``, not ``N::X``."""
    m = _map(tmp_path / "e", {
        "a.cc": (
            "struct N { class X *node; };\n"
            "class H { friend class Y; };\n"
            "void f(class X *p) {}\n"
        ),
    })
    assert _classes(m, "X") == []
    assert _classes(m, "Y") == []
    assert _classes(m, "H") == ["cpp:a.cc:2-2:H:class"]


def test_a_namespace_lost_to_parse_recovery_still_meets_the_definition(tmp_path: Path) -> None:
    """libzmq's req.hpp parses as an ERROR around ``namespace zmq { class
    socket_base_t; ..``, so that forward declaration reads ``socket_base_t``
    beside the definition ``zmq::socket_base_t``: one name is a ``::``-suffix
    of the other, so it is defined, and no node is kept for it. A class the
    broken file declares and nothing defines keeps its node."""
    m = _map(tmp_path / "f", {
        "req.hpp": "namespace zmq {\nclass socket_base_t;\nclass lonely_t;\nint x = {\n}\n",
        "sb.hpp": "namespace zmq {\nclass socket_base_t { public: int f(); };\n}\n",
        "def.hpp": "namespace zmq {\nclass pipe_t { int v; };\nint y = {\n}\n",
        "fw.hpp": "namespace zmq {\nclass pipe_t;\n}\n",
        "t.hpp": (
            "template <typename T> class dbuffer_t;\n"
            "template <> class dbuffer_t<int> { int v; };\n"
            "namespace other { class socket_base_t; }\n"
        ),
    })
    assert _classes(m, "socket_base_t") == [
        "cpp:sb.hpp:2-2:socket_base_t:class", "cpp:t.hpp:3-3:socket_base_t:class",
    ]
    assert _classes(m, "lonely_t") == ["cpp:req.hpp:3-3:lonely_t:class"]
    # ... and the other way round: the definition lost its namespace.
    assert _classes(m, "pipe_t") == ["cpp:def.hpp:2-2:pipe_t:class"]
    assert not [n for n in m["nodes"] if n["kind"] == "class" and n["name"] == "dbuffer_t"]
