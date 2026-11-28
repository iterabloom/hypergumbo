# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""A call in a googletest fixture test body is asked of the fixture (ADR-0064).

``TEST_F(Fixture, Name) { Reopen(); }`` is a member function of a class
derived from ``Fixture``. The grammar reads the macro as a function named
``TEST_F``, so the call had no class to ask and stayed unresolved once the
same-file lookup by name was deleted: on rocksdb's ``db/`` 3,208 resolved
calls, found by the full pass at the end of the rollout (batch 5d's two C++
trees hold no fixture file). The analyzer now reports the fixture as the
call's ``enclosing_class`` and the shared hierarchy walk binds it.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_lang_mainstream.cpp import analyze_cpp

_BASE_H = "class DBTestBase {\n public:\n  void Reopen();\n  int Key(int i);\n};\n"
_BASE_CC = '#include "base.h"\nvoid DBTestBase::Reopen() {}\nint DBTestBase::Key(int i) { return i; }\n'
_TEST_CC = """#include "base.h"
namespace ns {
class CompactionTest : public DBTestBase {
 public:
  void Add(int x) {}
};
class OtherTest : public DBTestBase {
 public:
  void Add(int x) {}
};
TEST_F(CompactionTest, Basic) {
  Add(1);
  Reopen();
}
TEST_P(OtherTest, Param) {
  this->Add(3);
  Key(1);
}
TEST(Plain, Thing) {
  Reopen();
}
}
"""


def _repo(tmp_path: Path) -> Path:
    tmp_path.mkdir(exist_ok=True)
    for name, text in (("base.h", _BASE_H), ("base.cc", _BASE_CC), ("a_test.cc", _TEST_CC)):
        (tmp_path / name).write_text(text)
    return tmp_path


def test_the_fixture_is_the_class_a_test_body_call_is_asked_of(tmp_path: Path) -> None:
    result = analyze_cpp(_repo(tmp_path))
    by_id = {s.id: s for s in result.symbols}
    asked = {
        (by_id[e.src].name, e.line): (e.meta or {}).get("enclosing_class")
        for e in result.edges if e.edge_type == "calls" and e.src in by_id
    }
    assert asked == {
        ("TEST_F", 12): "CompactionTest", ("TEST_F", 13): "CompactionTest",
        ("TEST_P", 16): "OtherTest", ("TEST_P", 17): "OtherTest",
        # TEST's first argument names a suite, not a class.
        ("TEST", 20): None,
    }


def test_a_test_body_call_reaches_the_fixtures_own_and_inherited_methods(tmp_path: Path) -> None:
    """Two fixtures of one file each define ``Add``: a bind by name in the
    file would tie or take the wrong one."""
    out = tmp_path / "map.json"
    run_behavior_map(_repo(tmp_path / "repo"), out)
    data = json.loads(out.read_text())
    nodes = {n["id"]: n for n in data["nodes"]}
    bound = {
        (nodes[e["src"]]["name"], e["line"]): nodes[e["dst"]]["name"]
        for e in data["edges"]
        if e["type"] == "calls" and e["is_resolved"] and not (e.get("meta") or {}).get("superseded_by")
    }
    assert bound == {
        ("TEST_F", 12): "CompactionTest::Add", ("TEST_F", 13): "DBTestBase::Reopen",
        ("TEST_P", 16): "OtherTest::Add", ("TEST_P", 17): "DBTestBase::Key",
    }


@pytest.mark.parametrize("body", [
    "TEST_F() {\n  Reopen();\n}\n",       # no fixture written
    "TEST_F(...) {\n  Reopen();\n}\n",    # nothing that names a type
    "int *TEST_F(Fixture, Name) {\n  Reopen();\n}\n",   # a function, not the macro's shape
])
def test_a_shape_that_names_no_fixture_names_no_class(tmp_path: Path, body: str) -> None:
    (tmp_path / "t.cc").write_text(body)
    result = analyze_cpp(tmp_path)
    assert [(e.meta or {}).get("enclosing_class") for e in result.edges if e.edge_type == "calls"] == [None]
