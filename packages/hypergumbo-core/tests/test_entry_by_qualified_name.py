# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/slice.py
"""``explain NAME`` and ``slice --entry NAME`` take a symbol's qualified name.

A node's ``name`` leaves out the namespaces around it (``Shelf::Put``), and
its ``qualified_name`` holds them (``shop::stock::Shelf::Put``). A user who
types the whole name, or the end of it from any ``::`` or ``.`` on, means
that symbol; a partial word (``helf::Put``) is left to the older rules.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import cmd_explain
from hypergumbo_core.ir import Symbol
from hypergumbo_core.schema import SCHEMA_VERSION
from hypergumbo_core.slice import find_entry_nodes, find_named_nodes


def _node(name: str, qualified: str | None, path: str, language: str = "cpp") -> dict[str, Any]:
    return {
        "id": f"{language}:{path}:1-2:{name}:method", "name": name, "kind": "method",
        "language": language, "path": path, "qualified_name": qualified,
        "span": {"start_line": 1, "end_line": 2, "start_col": 0, "end_col": 0},
    }


NODES = [
    _node("Shelf::Put", "shop::stock::Shelf::Put", "a.cpp"),
    _node("Shelf::Put", "other::Shelf::Put", "b.cpp"),
    _node("Till.open", "shop.money.Till.open", "till.py", "python"),
    _node("bare", None, "c.cpp"),
]


@pytest.mark.parametrize(("spec", "paths"), [
    ("shop::stock::Shelf::Put", ["a.cpp"]),
    ("stock::Shelf::Put", ["a.cpp"]),
    ("other::Shelf::Put", ["b.cpp"]),
    ("shop.money.Till.open", ["till.py"]),
    ("money.Till.open", ["till.py"]),
    ("Shelf::Put", ["a.cpp", "b.cpp"]),
    ("tock::Shelf::Put", []),
    ("gone::Shelf::Put", []),
])
def test_an_entry_is_found_by_its_qualified_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], spec: str, paths: list[str],
) -> None:
    found = find_entry_nodes([Symbol.from_dict(n) for n in NODES], spec)
    assert sorted(n.path for n in found) == paths

    (tmp_path / "hypergumbo.results.json").write_text(json.dumps({
        "schema_version": SCHEMA_VERSION, "nodes": NODES, "edges": [],
    }))
    args: Any = type("_Args", (), {"symbol": spec, "path": str(tmp_path), "input": None})()
    assert cmd_explain(args) == (0 if len(paths) == 1 else 1)
    if len(paths) == 1:
        assert f"Location: {paths[0]}" in capsys.readouterr().out


def test_part_of_a_name_is_found_as_an_entry_and_not_as_a_name() -> None:
    """``find_named_nodes`` stops before the partial match; ``find_entry_nodes``
    returns its answer when it has one, and the partial matches when not."""
    nodes = [Symbol.from_dict(n) for n in NODES]

    def names(found: list[Symbol]) -> list[tuple[str, str]]:
        return [(n.name, n.path) for n in found]

    assert find_named_nodes(nodes, "bar") == []
    assert names(find_entry_nodes(nodes, "bar")) == [("bare", "c.cpp")]
    assert find_named_nodes(nodes, "helf::Put") == []
    assert names(find_entry_nodes(nodes, "helf::Put")) == [
        ("Shelf::Put", "a.cpp"), ("Shelf::Put", "b.cpp"),
    ]
    # The partial match keeps to the language asked for.
    assert find_entry_nodes(nodes, "bar", language="python") == []
    assert names(find_entry_nodes(nodes, "open", language="python")) == [
        ("Till.open", "till.py"),
    ]
    for spec in ("bare", "c.cpp", "Till.open", "till:bare", nodes[0].id, "shop.money.Till.open"):
        named = find_named_nodes(nodes, spec)
        assert find_entry_nodes(nodes, spec) == (named or [n for n in nodes if spec in n.name])
    assert names(find_named_nodes(nodes, "bare")) == [("bare", "c.cpp")]
    # A path names the nodes of a file, unless the caller asks for names alone.
    in_folder = [Symbol.from_dict({**NODES[0], "path": "src/a.cpp"})]
    for path in ("src/a.cpp", "/src/a.cpp"):
        assert find_named_nodes(in_folder, path) == in_folder
        assert find_named_nodes(in_folder, path, paths=False) == []
